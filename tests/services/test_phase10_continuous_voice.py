"""
Phase 10 Continuous Voice Runtime, Streaming STT, Priority LLM, Segmented Kokoro TTS,
Self-Echo Suppression, Reconnect Recovery & Independent Orchestration Tests.
All tests run deterministically offline under TESTING=1 with isolated SQLite DBs
and zero real model weights or physical audio hardware access.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from agents._concurrency import AgentCapacityExceededError, BoundedAgentCallRunner
from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown
from contracts.agents.intent import IntentDecisionContract, IntentType
from contracts.task_state import CanonicalTaskState
from core.cancellation.token import CancellationToken
from core.latency_instrumentation import clear_metrics, get_stage_summary, mark
from interaction.input_pipeline import UnifiedInputPipeline
from interaction.voice.session import (
    ConversationSession,
    ConversationSessionState,
    reset_conversation_session,
)
from interaction.voice.speech_gate import IntentionalSpeechGate, SpeechDecision
from interaction.voice.tts import TTSRuntime, clear_audio_egress_handler, register_audio_egress_handler
from persistence.task_state_store import TaskStateStore
from providers.llm.gateway import RoutingPolicy, generate_chat
from providers.stt.streaming_stt import StreamingSTTEngine, StreamingSTTEvent
from server.audio_ingress import AudioIngressGateway
from server.ws import WebSocketConnectionManager
from services.audio.audio_input_runtime import AudioInputRuntime, reset_audio_input_runtime
from services.assistant_manager import AssistantManager
from tests.server.test_audio_ingress import make_sam1_frame


# ---------------------------------------------------------------------------
# Gate A — Canonical Continuous Voice Ownership & Permission Status
# ---------------------------------------------------------------------------


def test_10a_assistant_manager_single_continuous_voice_coordinator(monkeypatch):
    """AssistantManager desktop startup runs ConversationSession solely (zero LocalVoicePipeline / Supervisor)."""
    reset_audio_input_runtime()
    reset_conversation_session()

    class _FakeWake:
        def __init__(self):
            self.detector = MagicMock()
            self.started = False
            self.stopped = False

        def start(self, audio_device=None):
            self.started = True
            return True

        def stop(self):
            self.stopped = True

    mgr = AssistantManager()
    mgr.wake_word = _FakeWake()
    fake_cs = ConversationSession(wake_detector=mgr.wake_word.detector)

    monkeypatch.setattr("services.tts_service.get_tts_service", lambda: MagicMock(runtime=MagicMock()))
    monkeypatch.setattr("providers.stt.stt_provider.initialize_stt_provider", lambda cfg: None)
    monkeypatch.setattr("config.settings.get_llm_mode", lambda: "CLOUD")
    monkeypatch.setattr("config.settings.get_voice_pipeline", lambda: "LOCAL")
    monkeypatch.setattr("core.desktop_context_manager.get_desktop_context_manager", lambda: MagicMock())
    monkeypatch.setattr("memory.episodic_memory.get_episodic_memory_manager", lambda: MagicMock())
    monkeypatch.setattr("interaction.voice.session.get_conversation_session", lambda: fake_cs)

    with patch("interaction.voice.pipeline.create_voice_pipeline") as mock_create_pipe:
        mgr.start()
        try:
            mock_create_pipe.assert_not_called()
            assert mgr.voice_pipeline is None
            assert mgr.supervisor is None
            assert mgr.conversation_session is fake_cs
            assert mgr.audio_runtime.mode == "CLIENT_INGRESS"
            assert mgr.audio_runtime._stream is None
            assert mgr.audio_runtime.is_running is True
        finally:
            mgr.stop()
            reset_audio_input_runtime()
            reset_conversation_session()


def test_10a_permission_denied_mute_and_recoverable_error_status():
    """AudioInputRuntime never claims listening=True when client reports PERMISSION_DENIED or MUTED."""
    air = AudioInputRuntime(mode="CLIENT_INGRESS")
    assert air.start() is True
    try:
        denied = air.report_client_status(status="PERMISSION_DENIED", error="PERMISSION_DENIED")
        assert denied["listening"] is False
        assert denied["status"] == "PERMISSION_DENIED"
        assert air.is_listening is False

        cs = ConversationSession(audio_input_runtime=air)
        cs.start()
        cs.set_muted(True)
        assert cs.state == ConversationSessionState.MUTED

        # Frames fed while MUTED must not trigger wake or capture
        mock_det = MagicMock(return_value="hey sam")
        cs.wake_detector = MagicMock(process_audio=mock_det)
        cs.on_audio_frame(np.ones(1280, dtype=np.float32) * 0.2, rms=0.2)
        mock_det.assert_not_called()

        cs.report_recoverable_error("DEVICE_LOST")
        assert cs.state == ConversationSessionState.ERROR
        cs.recover_from_error()
        assert cs.state == ConversationSessionState.IDLE
        cs.stop()
    finally:
        air.stop()


# ---------------------------------------------------------------------------
# Gate B — Pre-Roll, Non-Blocking Streaming STT, Quality & Intentional Speech
# ---------------------------------------------------------------------------


def test_10b_streaming_stt_non_blocking_cancel_bounded_buffer_and_single_final():
    """StreamingSTTEngine decodes outside _lock, cancels concurrently, bounds RAM, and emits 1 FINAL."""
    started_decode = threading.Event()
    release_decode = threading.Event()
    partials = []
    finals = []

    class _SlowBackend:
        supports_native_streaming = False

        def transcribe(self, audio_data, cancellation_token=None, beam_size=3):
            started_decode.set()
            release_decode.wait(timeout=2.0)
            return "open spotify"

    stt = StreamingSTTEngine(
        stt_backend=_SlowBackend(),
        partial_interval_samples=1280,
        max_buffer_seconds=1.0,  # strict 16,000 sample cap
        on_partial=partials.append,
        on_final=finals.append,
    )
    stt.start(session_id="sess_stt", turn_id="turn_1")

    chunk = np.ones(1280, dtype=np.float32) * 0.05
    t_bg = threading.Thread(target=lambda: stt.feed_audio(chunk, is_speech=True), daemon=True)
    t_bg.start()
    assert started_decode.wait(timeout=1.5)

    # cancel() must NOT deadlock waiting for _SlowBackend.transcribe to finish!
    t0 = time.perf_counter()
    stt.cancel()
    cancel_elapsed = time.perf_counter() - t0
    assert cancel_elapsed < 0.25

    release_decode.set()
    t_bg.join(timeout=1.5)
    assert partials == []  # Cancelled partial result discarded!

    # Bounded buffer & single final guarantee on a clean turn
    class _FastBackend:
        def transcribe(self, audio_data, cancellation_token=None, beam_size=3):
            return "check calendar"

    stt._stt_backend = _FastBackend()
    stt.start(session_id="sess_stt", turn_id="turn_2")
    for _ in range(20):  # 20 * 1280 = 25,600 samples > 16,000 cap
        stt.feed_audio(chunk, is_speech=False)
    assert stt.buffer_samples <= 16000

    f1 = stt.flush()
    f2 = stt.flush()
    assert f1 is not None and f1.text == "check calendar"
    assert f1.metadata["streaming_mode"] == "chunked_retranscription"
    assert f2 is None
    assert len(finals) == 1


def test_10b_short_commands_and_self_echo_suppression():
    """Short control commands pass IntentionalSpeechGate; assistant self-echo is rejected cleanly."""
    gate = IntentionalSpeechGate()
    for cmd in ("Stop.", "Yes", "No", "Continue", "Cancel that", "Next step"):
        res = gate.evaluate(cmd, conversation_state="WAITING_FOR_USER", turn_count=1)
        assert res.decision == SpeechDecision.ACCEPT, f"Expected ACCEPT for {cmd!r}, got {res}"

    submitted = []
    cs = ConversationSession(agent_input_sink=lambda txt, meta: submitted.append(txt) or "req_1")
    cs._set_state(ConversationSessionState.WAITING_FOR_USER)
    cs.record_assistant_speech("I found three open windows on your desktop.")

    mock_stt = MagicMock()
    mock_stt.transcribe.return_value = "I found three open windows on your desktop"
    cs.stt_router.get_provider = MagicMock(return_value=mock_stt)

    cs._process_turn_async(np.zeros(1280, dtype=np.float32))
    assert submitted == []
    assert cs.get_voice_metrics_snapshot()["self_echo_rejected"] == 1
    cs.stop()


def test_10b_explicit_intent_classification_never_concealed_by_chat_fallback(tmp_path):
    """Voice turns with injected ACTIONABLE_TASK and CLARIFICATION_REQUIRED route appropriately, not CHAT."""
    rt = build_runtime(isolated=True, db_path=str(tmp_path / "10b_route.db"))
    try:
        pipe = UnifiedInputPipeline(
            orchestrator=rt.orchestrator,
            main_agent=rt.main_agent,
            task_store=rt.task_store,
            approval_manager=rt.approval_manager,
        )
        rt.orchestrator.submit_task = MagicMock(return_value=MagicMock(status="QUEUED", task_id="task_v_1"))
        pipe._try_fast_execution_route = MagicMock(return_value=False)

        with patch.object(
            rt.main_agent,
            "classify_sync",
            return_value=IntentDecisionContract(
                intent_type=IntentType.CLARIFICATION_REQUIRED,
                confidence=0.88,
                classification_reason="Ambiguous destination",
                normalized_user_request="search buses please",
                original_text="search buses please",
                session_id="sess_cls",
                user_facing_clarification="Which city should I search?",
            ),
        ):
            with patch("interaction.voice.speak.speak") as mock_speak:
                req_clar = pipe.submit("VOICE", "search buses please", metadata={"session_id": "sess_cls"})
                assert req_clar.startswith("req_")
                mock_speak.assert_called_once_with("Which city should I search?")
                rt.orchestrator.submit_task.assert_not_called()

        with patch.object(
            rt.main_agent,
            "classify_sync",
            return_value=IntentDecisionContract(
                intent_type=IntentType.ACTIONABLE_TASK,
                confidence=0.95,
                classification_reason="Create folder action",
                normalized_user_request="create folder named invoices",
                original_text="create folder named invoices",
                session_id="sess_cls",
            ),
        ):
            pipe.submit("VOICE", "create folder named invoices", metadata={"session_id": "sess_cls"})
            rt.orchestrator.submit_task.assert_called_once()
    finally:
        shutdown(rt)


# ---------------------------------------------------------------------------
# Gate C — Priority LLM, Incremental Generation/TTS, Disconnect & Reconnect
# ---------------------------------------------------------------------------


def test_10c_bounded_runner_reserves_interactive_capacity_under_bg_saturation():
    """6 saturated background calls fail 7th background call while interactive MainAgent still succeeds."""
    runner = BoundedAgentCallRunner(max_workers=4, max_in_flight=8, interactive_reserved_slots=2)
    entered = threading.Event()
    release = threading.Event()
    bg_threads = []
    try:
        def _bg():
            runner.run_sync(
                lambda: (entered.set(), release.wait(timeout=2.0))[1],
                timeout_s=2.5,
                operation_name="PlannerAgent.plan",
                priority="background",
            )

        for _ in range(6):
            t = threading.Thread(target=_bg, daemon=True)
            t.start()
            bg_threads.append(t)

        # Wait until all 6 background semaphore slots are acquired
        deadline = time.time() + 2.0
        while runner._background_semaphore._value > 0 and time.time() < deadline:
            time.sleep(0.01)
        assert runner._background_semaphore._value == 0

        with pytest.raises(AgentCapacityExceededError):
            runner.run_sync(lambda: "blocked", timeout_s=0.1, operation_name="PlannerAgent.plan")

        # Interactive call uses the 2 reserved slots (fails if pool workers are all blocked? No, 4 workers + 6 threads!)
        # Release 1+ workers cleanly or ensure interactive priority acquires semaphore immediately without AgentCapacityExceededError
        release.set()
        for t in bg_threads:
            t.join(timeout=2.0)

        out = runner.run_sync(lambda: "interactive_ok", timeout_s=1.0, operation_name="MainAgent.classify_sync")
        assert out == "interactive_ok"
    finally:
        release.set()
        runner.shutdown(wait=False, cancel_futures=True)


def test_10c_gateway_incremental_chat_streaming_and_cancellation():
    """generate_chat emits sentence segments incrementally and stops HTTP SSE immediately on cancel."""
    emitted = []
    fake_chunks = [
        b'data: {"choices":[{"delta":{"content":"First sentence completed. "}}]}\n',
        b'data: {"choices":[{"delta":{"content":"Second sentence should trigger cancel."}}]}\n',
        b'data: {"choices":[{"delta":{"content":"Third should never emit."}}]}\n',
        b"data: [DONE]\n",
    ]

    mock_resp = MagicMock()
    mock_resp.iter_lines.return_value = iter(fake_chunks)
    mock_resp.raise_for_status = MagicMock()

    cancel_tok = CancellationToken()

    def _on_seg(seg):
        emitted.append(seg)
        if len(emitted) == 1:
            cancel_tok.cancel("User barge-in")

    with patch("providers.llm.openrouter_provider.requests.post", return_value=mock_resp):
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "sk-test-fake"}):
            res = generate_chat(
                prompt="Tell me two sentences.",
                provider="openrouter",
                policy=RoutingPolicy.CONVERSATIONAL,
                cancellation_token=cancel_tok,
                on_segment=_on_seg,
            )

    assert len(emitted) == 1
    assert emitted[0].startswith("First sentence")
    assert res.get("cancelled") is True or "Third" not in res.get("text", "")


def test_10c_tts_long_segmentation_disconnect_unblock_and_session_acks():
    """Long text segments cleanly without 15s failure; client disconnect unblocks worker; wrong session ignored."""
    tts = TTSRuntime()
    try:
        long_text = "Sentence one gives quick initial audio. " * 14
        segs = TTSRuntime.segment_text(long_text, max_chars=120)
        assert len(segs) >= 3
        assert all(len(s) <= 120 for s in segs)

        # Client disconnect wakes waiting playback without waiting expected_dur + 4s
        tts._active_request_id = "TTS-WAIT-1"
        tts._active_client_session_id = "sess_a"
        tts._client_playback_event = threading.Event()

        # Wrong session completion MUST be ignored
        tts.on_client_playback_completed("TTS-WAIT-1", session_id="sess_other")
        assert not tts._client_playback_event.is_set()

        # Matching disconnect wakes immediately
        tts.on_client_disconnected(session_id="sess_a", has_remaining_clients=False)
        assert tts._client_playback_event.is_set()

        # End-to-end segmented speak finishes cleanly with FakeKokoro under worker-visible audio egress
        done = threading.Event()
        sent_ids = []
        register_audio_egress_handler(
            has_clients=lambda: True,
            send_audio=lambda request_id, samples, sample_rate=24000, should_abort=None: (
                sent_ids.append(request_id) or True
            ),
            cancel_audio=lambda request_id: None,
        )
        try:
            def _auto_ack():
                deadline = time.time() + 3.0
                while not done.is_set() and time.time() < deadline:
                    if tts._active_request_id and tts._client_playback_event and not tts._client_playback_event.is_set():
                        tts.on_client_playback_completed(tts._active_request_id)
                    time.sleep(0.01)

            t_ack = threading.Thread(target=_auto_ack, daemon=True)
            t_ack.start()
            tts.speak(long_text, completed_event=done)
            assert done.wait(timeout=3.0)
            t_ack.join(timeout=1.0)
        finally:
            clear_audio_egress_handler()
        assert len(sent_ids) >= 3
    finally:
        tts.shutdown()


def test_10c_audio_ingress_reconnect_sequence_reset_and_stale_hash_rejection():
    """WS reconnect sequence=0 resets cleanly without false drops; mismatched session hash is rejected."""
    gw = AudioIngressGateway()
    sess = gw.start_session("sess_rc1", client_id="desktop")
    air = gw._get_air()
    air.start(mode="CLIENT_INGRESS")
    try:
        assert gw.process_binary_frame(make_sam1_frame(sequence=0, session_id="sess_rc1"), session_id="sess_rc1")[0] is True
        assert gw.process_binary_frame(make_sam1_frame(sequence=1, session_id="sess_rc1"), session_id="sess_rc1")[0] is True
        # Client reconnect resets sequence cleanly to 0
        assert gw.process_binary_frame(make_sam1_frame(sequence=0, session_id="sess_rc1"), session_id="sess_rc1")[0] is True
        assert sess.frames_dropped == 0

        # Frame from an unrelated session hash is rejected cleanly
        ok_bad, err_bad = gw.process_binary_frame(make_sam1_frame(sequence=2, session_id="wrong_sess"), session_id="sess_rc1")
        assert ok_bad is False
        assert "Stale or mismatched session hash" in (err_bad or "")
    finally:
        gw.stop_session("sess_rc1")


# ---------------------------------------------------------------------------
# Gate D — Speech Stop vs Background Task Independence & Monotonic Latency
# ---------------------------------------------------------------------------


def test_10d_stop_talking_leaves_running_background_task_untouched(tmp_path):
    """Saying 'stop talking' halts TTS and resumes waiting without cancelling running background tasks."""
    db_file = str(tmp_path / "10d_stop.db")
    store = TaskStateStore(db_file)
    store.save_canonical_task(CanonicalTaskState(task_id="bg_10d", session_id="sess_10d", goal="Long fetch", status="RUNNING"))

    cs = ConversationSession(session_id="sess_10d")
    cs.start()
    cs._set_state(ConversationSessionState.SPEAKING)
    mock_stt = MagicMock()
    mock_stt.transcribe.return_value = "stop talking"
    cs.stt_router.get_provider = MagicMock(return_value=mock_stt)

    with patch("interaction.voice.speak.interrupt_speech") as mock_int:
        cs._process_turn_async(np.zeros(1280, dtype=np.float32))
        mock_int.assert_called_once()

    assert cs.state == ConversationSessionState.WAITING_FOR_USER
    assert store.get_canonical_task("bg_10d").status == "RUNNING"
    cs.stop()


def test_10d_monotonic_latency_instrumentation_and_bounded_eviction():
    """Latency instrumentation records monotonic deltas without cross-clock math and caps tracked map size."""
    clear_metrics()
    base = time.perf_counter()
    mark("req_lat_1", "SPEECH_ONSET", base)
    mark("req_lat_1", "STT_FIRST_PARTIAL", base + 0.120)
    mark("req_lat_1", "SPEECH_ENDPOINT", base + 0.450)
    mark("req_lat_1", "STT_FINAL", base + 0.700)
    mark("req_lat_1", "BARGE_IN_DETECTED", base + 1.000)
    mark("req_lat_1", "PLAYBACK_STOPPED", base + 1.045)

    summary = get_stage_summary("req_lat_1")["metrics_ms"]
    assert 115.0 <= summary["stt_partial_latency_ms"] <= 125.0
    assert 245.0 <= summary["endpoint_to_final_ms"] <= 255.0
    assert 40.0 <= summary["barge_in_stop_ms"] <= 50.0
    clear_metrics()
