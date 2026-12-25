"""Phase 10R-C Persistent Active Listening, Voice-State Reconciliation & Task Independence Tests."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import requests

from agents.main_agent import MainAgent, MainAgentContext
from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown
from contracts.agents.intent import IntentDecisionContract, IntentType
from core.cancellation.token import CancellationToken
from events.state import emit_event
from interaction.input_pipeline import UnifiedInputPipeline
from interaction.voice.session import (
    ConversationSession,
    ConversationSessionState,
    reset_conversation_session,
)
from interaction.voice.speech_gate import IntentionalSpeechGate, SpeechCategory, SpeechDecision
from interaction.voice.tts import TTSRuntime
from providers.llm.local_conversation_provider import LocalConversationProvider
from providers.llm.openrouter_provider import OpenRouterProvider
from providers.llm.pydantic_ai_adapter import SamGatewayModel
from providers.voice.local_voice import LocalVoicePipeline
from server.ws import WebSocketConnectionManager
from services.assistant_manager import AssistantManager
from services.audio.audio_input_runtime import reset_audio_input_runtime


def test_10rc_wp1_assistant_manager_start_no_os_unbound_local_error(monkeypatch):
    """AssistantManager.start() does not fail with UnboundLocalError on 'os' before wake-cue warmup."""
    reset_audio_input_runtime()
    reset_conversation_session()

    class _FakeWake:
        def __init__(self):
            self.detector = MagicMock(_custom_model_loaded=True, _running=True)

        def start(self, audio_device=None):
            return True

        def stop(self):
            pass

    mgr = AssistantManager()
    mgr.wake_word = _FakeWake()
    fake_rt = MagicMock()
    fake_cs = ConversationSession(wake_detector=mgr.wake_word.detector)

    monkeypatch.setattr("services.tts_service.get_tts_service", lambda: MagicMock(runtime=fake_rt))
    monkeypatch.setattr("providers.stt.stt_provider.initialize_stt_provider", lambda cfg: None)
    monkeypatch.setattr("config.settings.get_llm_mode", lambda: "CLOUD")
    monkeypatch.setattr("config.settings.get_voice_pipeline", lambda: "LOCAL")
    monkeypatch.setattr("core.desktop_context_manager.get_desktop_context_manager", lambda: MagicMock())
    monkeypatch.setattr("memory.episodic_memory.get_episodic_memory_manager", lambda: MagicMock())
    monkeypatch.setattr("interaction.voice.session.get_conversation_session", lambda: fake_cs)

    warnings = []
    monkeypatch.setattr("logs.logger.logger.warning", lambda msg, *a, **kw: warnings.append(str(msg)))

    mgr.start()
    try:
        assert not any("cannot access local variable 'os'" in w for w in warnings)
    finally:
        mgr.stop()
        reset_audio_input_runtime()
        reset_conversation_session()


def test_10rc_wp2_ws_forwards_inner_session_state_and_diagnostics():
    """WebSocketConnectionManager forwards SESSION_STATE_CHANGED data.state instead of outer STATE name."""
    ws_mgr = WebSocketConnectionManager()
    sent_messages = []
    ws_mgr.schedule_broadcast = lambda msg: sent_messages.append(msg)

    class _Loop:
        def is_running(self):
            return True

    ws_mgr._loop = _Loop()
    ws_mgr._active_connections.add(object())

    ws_mgr._on_event_bus_event(
        "SESSION_STATE_CHANGED",
        {
            "event": "STATE",
            "state": "SESSION_STATE_CHANGED",
            "previous_state": "PROCESSING",
            "data": {
                "session_id": "sess_10rc",
                "turn_id": "turn_1",
                "request_id": "req_1",
                "state": "WAITING_FOR_USER",
                "previous_state": "PROCESSING",
            },
        },
    )

    assert len(sent_messages) == 1
    msg = sent_messages[0]
    assert msg["type"] == "SESSION_STATE_CHANGED"
    assert msg["state"] == "WAITING_FOR_USER"
    assert msg["previous_state"] == "PROCESSING"
    assert msg["session_id"] == "sess_10rc"

    # Passive OpenWakeWord diagnostics present in voice readiness
    vr = ws_mgr._build_voice_readiness(
        {
            "status": "ON",
            "listening": True,
            "signal": {"rms": 0.0123, "nonzero_ratio": 0.99},
        }
    )
    for key in (
        "voice_session_active",
        "wakeword_model_loaded",
        "wakeword_detector_active",
        "wakeword_frames_processed",
        "last_wakeword_inference",
        "last_wakeword_score",
        "microphone_signal_level",
    ):
        assert key in vr
    assert vr["microphone_signal_level"] == 0.0123


def test_10rc_wp1_recover_from_error_does_not_reset_active_listening_to_idle():
    """CLIENT_MIC_STATUS listening recovery must never clobber an active WAITING_FOR_USER session."""
    cs = ConversationSession(session_id="sess_persist_err")
    try:
        cs._set_state(ConversationSessionState.WAITING_FOR_USER, reason="test_ready")
        cs.recover_from_error()
        assert cs.state == ConversationSessionState.WAITING_FOR_USER

        cs.report_recoverable_error("DEVICE_LOST")
        assert cs.state == ConversationSessionState.ERROR
        cs.recover_from_error()
        assert cs.state == ConversationSessionState.IDLE
    finally:
        cs.stop()


def test_10rc_wp4_task_admission_returns_immediately_and_survives_task_finalization(tmp_path):
    """Task admission returns session to WAITING_FOR_USER immediately without 15s watchdog; task completion/failure stays continuous."""
    rt = build_runtime(isolated=True, db_path=str(tmp_path / "10rc_task.db"))
    try:
        cs = ConversationSession(
            session_id="sess_10rc_task",
            audio_input_runtime=MagicMock(),
            wake_detector=MagicMock(),
        )
        assert cs.start() is True
        cs.inactivity_timeout_seconds = 0.0
        pipe = UnifiedInputPipeline(
            orchestrator=rt.orchestrator,
            main_agent=rt.main_agent,
            task_store=rt.task_store,
            approval_manager=rt.approval_manager,
        )
        rt.orchestrator.submit_task = MagicMock(return_value=MagicMock(status="QUEUED", task_id="task_bg_1"))

        fake_stt = MagicMock()
        fake_stt.name = "openvino"
        fake_stt.transcribe.return_value = "open whatsapp"
        gate_res = SimpleNamespace(
            accepted=True,
            decision=SpeechDecision.ACCEPT,
            category=SpeechCategory.DIRECT_COMMAND,
            score=0.95,
            reasons=["command_like"],
            normalized_transcript="open whatsapp",
        )

        with patch.object(cs.stt_router, "get_provider", return_value=fake_stt), \
             patch("interaction.voice.session.get_intentional_speech_gate", return_value=SimpleNamespace(evaluate=lambda **kw: gate_res)), \
             patch("interaction.input_pipeline.get_unified_pipeline", return_value=pipe), \
             patch.object(rt.main_agent, "classify_sync", return_value=IntentDecisionContract(
                 intent_type=IntentType.ACTIONABLE_TASK,
                 confidence=0.98,
                 classification_reason="Direct launch",
                 normalized_user_request="open whatsapp",
                 original_text="open whatsapp",
                 session_id="sess_10rc_task",
             )):
            cs._set_state(ConversationSessionState.ACTIVE_LISTENING)
            t0 = time.perf_counter()
            cs._process_turn_async(np.ones(1600, dtype=np.float32) * 0.05)
            elapsed = time.perf_counter() - t0

        assert elapsed < 1.0
        assert cs.state == ConversationSessionState.WAITING_FOR_USER

        # Task completion, task failure, and global IDLE emission do NOT exit continuous listening
        emit_event("ORCHESTRATOR_TASK_FINALIZED", {
            "task_id": "task_bg_1",
            "session_id": "sess_10rc_task",
            "correlation_id": "req_other",
            "outcome": "COMPLETED",
        })
        emit_event("ORCHESTRATOR_TASK_FINALIZED", {
            "task_id": "task_bg_2",
            "session_id": "sess_10rc_task",
            "correlation_id": "req_other2",
            "outcome": "FAILED",
        })
        emit_event("IDLE")
        assert cs.state == ConversationSessionState.WAITING_FOR_USER
        cs.stop()
    finally:
        shutdown(rt)


def test_10rc_wp5_followup_natural_speech_accepted_and_processing_noise_ignored():
    """Active session accepts natural statements without 'Hey SAM'; PROCESSING ignores brief low-RMS pops and LocalVoicePipeline.interrupt works."""
    gate = IntentionalSpeechGate()

    # In active session, natural follow-up statements succeed
    r_stmt = gate.evaluate("I'm so happy to be here.", conversation_state="WAITING_FOR_USER", turn_count=1)
    assert r_stmt.decision == SpeechDecision.ACCEPT
    r_phrase = gate.evaluate("today's news in chrome", conversation_state="INPUT_READY", turn_count=2)
    assert r_phrase.decision == SpeechDecision.ACCEPT

    # In IDLE, casual/ambient speech still discarded/uncertain
    r_idle = gate.evaluate("yeah maybe I should grab coffee later", conversation_state="IDLE", turn_count=0)
    assert r_idle.decision in (SpeechDecision.DISCARD, SpeechDecision.UNCERTAIN)

    # Low-RMS 2-frame click during PROCESSING must NOT trigger false barge-in
    cs = ConversationSession(session_id="sess_10rc_barge")
    try:
        cs.start()
        cs._set_state(ConversationSessionState.PROCESSING)
        pop = np.full(1280, 0.015, dtype=np.float32)
        with patch.object(cs.turn_manager, "detect_speech_chunk", return_value=True), \
             patch("interaction.voice.speak.interrupt_speech") as mock_int:
            cs.on_audio_frame(pop, rms=0.015)
            cs.on_audio_frame(pop, rms=0.015)
            cs.on_audio_frame(pop, rms=0.015)
        assert cs.state == ConversationSessionState.PROCESSING
        mock_int.assert_not_called()
    finally:
        cs.stop()

    # LocalVoicePipeline.interrupt delegates directly to TTSService.interrupt without ImportError or recursion
    pipe = LocalVoicePipeline()
    with patch("services.tts_service.get_tts_service") as mock_get_tts:
        pipe.interrupt()
        mock_get_tts.return_value.interrupt.assert_called_once()


def test_10rc_wp6_kokoro_speed_aware_segmentation_and_adaptive_split():
    """Long speech at speed=0.8 uses tight segmentation and adaptively splits oversized chunks instead of AUDIO_DURATION_LIMIT."""
    tts = TTSRuntime()
    try:
        tts.speed = 0.8
        assert tts.effective_segment_char_limit() <= 140
        long_text = (
            "Retrieval Augmented Generation combines information retrieval with large language models "
            "to ground responses in fresh external documents and reduce hallucinations effectively."
        ) * 2
        segs = tts.segment_text(long_text, max_chars=tts.effective_segment_char_limit())
        assert len(segs) >= 3
        assert all(len(s) <= 140 for s in segs)

        # Verify adaptive split when initial synthesis exceeds 15.0s
        emitted_texts = []
        tts._ensure_kokoro = lambda: True

        def _fake_synth(txt):
            # Force >15s when len > 70 chars, <= 6s when split
            dur_s = 17.94 if len(txt) > 70 else 5.0
            return np.zeros(int(24000 * dur_s), dtype=np.float32), 24000

        tts.synthesize = _fake_synth
        tts._audio_runtime = SimpleNamespace(
            is_playing=lambda: False,
            play=lambda **kw: True,
            stop_playback=lambda req_id=None: None,
        )
        statuses = []
        tts._set_state = lambda st, req_id, extra=None: (
            statuses.append((st.value, req_id, extra)),
            emitted_texts.append(req_id),
        )
        tts._deliver_segment(
            "tts_long",
            "First detailed clause about retrieval pipelines, and second detailed clause about grounding answers cleanly.",
            "",
            1,
            "AUD_TEST",
            None,
        )
        assert not any(st == "FAILED" for st, _, _ in statuses)
        assert sum(1 for st, _, _ in statuses if st == "COMPLETED") == 2

        # LocalConversationProvider honours gateway's on_text_chunk callback
        mock_rt = MagicMock()
        mock_rt.model_name = "Qwen3-4B"
        mock_rt.active_device = "GPU"
        mock_rt.generate.return_value = "Done."
        cb = MagicMock()
        prov = LocalConversationProvider(runtime=mock_rt)
        prov.chat("hi", on_text_chunk=cb)
        assert mock_rt.generate.call_args.kwargs["streamer_callback"] is cb
    finally:
        tts.shutdown()


def test_10rc_wp7_timeout_exits_promptly_without_executor_hang_and_cancelled_turn_skips_qwen(tmp_path):
    """Timeout in MainAgent returns promptly without waiting for hung HTTP thread; cancelled turn never invokes Qwen."""
    slow_unblocked = threading.Event()

    def _hanging_gateway(**kwargs):
        cancel_tok = kwargs.get("cancellation_token")
        assert cancel_tok is not None
        # Simulate slow remote socket that only unblocks when cancelled or much later
        slow_unblocked.wait(timeout=4.0)
        return {"text": '{"intent_type": "CHAT"}'}

    model = SamGatewayModel()
    ma = MainAgent(model=model)
    ctx = MainAgentContext(user_text="What does retrieval augmented generation mean?", session_id="s_to", turn_id="t_to", timeout=0.15)

    t0 = time.perf_counter()
    with patch("providers.llm.gateway.generate_chat", side_effect=_hanging_gateway):
        dec = asyncio.run(ma._classify_with_model(ctx, timeout=0.15))
    elapsed = time.perf_counter() - t0
    slow_unblocked.set()

    assert elapsed < 1.0  # Must NOT block 4s waiting on hung thread shutdown!
    assert dec.intent_type == IntentType.CHAT
    assert "timed out" in dec.classification_reason.lower()

    # OpenRouterProvider must NOT retry non-streaming after ReadTimeout
    with patch("providers.llm.openrouter_provider.requests.post", side_effect=requests.exceptions.ReadTimeout("timed out")) as mock_post, \
         patch.dict("os.environ", {"OPENROUTER_API_KEY": "sk-test"}):
        or_prov = OpenRouterProvider()
        try:
            or_prov.chat("hello", model="openrouter/free")
        except requests.exceptions.ReadTimeout:
            pass
        assert mock_post.call_count == 1

    # Cancelled turn before/during MainAgent never calls generate_chat (Qwen)
    rt = build_runtime(isolated=True, db_path=str(tmp_path / "10rc_cancel.db"))
    try:
        pipe = UnifiedInputPipeline(
            orchestrator=rt.orchestrator,
            main_agent=rt.main_agent,
            task_store=rt.task_store,
            approval_manager=rt.approval_manager,
        )
        tok = CancellationToken(name="barge_cancel")
        tok.cancel("User barge-in")
        with patch("providers.llm.gateway.generate_chat", side_effect=AssertionError("Qwen must not run on cancelled turn")):
            req_id = pipe.submit(
                source="VOICE",
                text="today's news in chrome",
                metadata={"session_id": "s_cancel", "turn_id": "t_cancel", "turn_cancellation_token": tok},
            )
            assert req_id.startswith("req_")
    finally:
        shutdown(rt)
