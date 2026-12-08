"""Phase 11A Mandatory Opening Runtime Correction Gate Verification Tests (DEF-11A-01 .. DEF-11A-12)."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from agents.main_agent import MainAgent, MainAgentContext
from contracts.agents.intent import IntentType
from contracts.events import extract_event_payload
from core.cancellation.token import CancellationToken
from events.bus import get_event_bus
from events.state import emit_event
from interaction.input_pipeline import UnifiedInputPipeline
from interaction.voice.session import ConversationSession, ConversationSessionState
from interaction.voice.speech_gate import SpeechDecision, get_intentional_speech_gate
from interaction.voice.tts import TTSRuntime, TTSState
from persistence.task_state_store import TaskStateStore
from orchestration.orchestrator import Orchestrator
from providers.llm.pydantic_ai_adapter import (
    _BoundedDaemonExecutor,
    _run_cancellable_daemon_call,
    get_gateway_executor_stats,
    reset_gateway_executor,
)
from providers.stt.faster_whisper import TranscriptionStatus
from providers.stt.streaming_stt import StreamingSTTEngine


def test_def_11a_01_and_02_cross_turn_isolation_and_payload_unwrapping(tmp_path):
    """Turn 1 background failure/finalization must NOT reset or cancel Turn 2 PROCESSING, and TASK_ADMITTED extracts task_id."""
    db_file = str(tmp_path / "cross_turn.db")
    store = TaskStateStore(db_path=db_file)
    cs = ConversationSession(session_id="sess_11a_race")
    cs._is_active = True

    try:
        # Turn 1 admitted
        t1_id = "turn_1"
        r1_id = "req_1"
        cs._turn_count = 1
        cs._turn_epoch = 1
        cs._response_generation = 1
        cs._active_turn_id = t1_id
        cs._active_request_id = r1_id
        cs._track_submitted_request_locked(r1_id, t1_id, "Search movies in Chrome")
        cs.session_context.create_turn(turn_id=t1_id, user_transcript="search movies", source="VOICE")
        cs._set_state(ConversationSessionState.PROCESSING, reason="turn_1")

        # DEF-11A-02: Wrapped EventBus emit_event payload unwrapping
        emit_event("TASK_ADMITTED", {
            "request_id": r1_id,
            "correlation_id": r1_id,
            "task_id": "task_browser_1",
            "goal": "Search movies in Chrome",
            "session_id": "sess_11a_race",
            "turn_id": t1_id,
            "status": "RUNNING",
        })
        assert cs._task_to_request.get("task_browser_1") == r1_id
        assert cs.state == ConversationSessionState.WAITING_FOR_USER

        # Barrier: Turn 2 enters PROCESSING ("send message in whatsapp")
        t2_id = "turn_2"
        r2_id = "req_2"
        cs._turn_count = 2
        cs._turn_epoch = 2
        cs._response_generation = 2
        cs._active_turn_id = t2_id
        cs._active_request_id = r2_id
        cs._track_submitted_request_locked(r2_id, t2_id, "Send message in WhatsApp")
        cs.session_context.create_turn(turn_id=t2_id, user_transcript="send message in whatsapp", source="VOICE")
        cs._set_state(ConversationSessionState.PROCESSING, reason="turn_2")

        # Turn 1 fails and emits wrapped ORCHESTRATOR_TASK_FINALIZED DURING Turn 2 PROCESSING!
        emit_event("ORCHESTRATOR_TASK_FINALIZED", {
            "task_id": "task_browser_1",
            "correlation_id": r1_id,
            "session_id": "sess_11a_race",
            "turn_id": t1_id,
            "outcome": "FAILED",
            "summary": "NoUsableCDPSession",
        })

        # Critical invariants: Turn 2 must STILL be in PROCESSING, and Turn 2 turn record must NOT be FAILED!
        assert cs.state == ConversationSessionState.PROCESSING
        assert cs._active_request_id == r2_id
        assert cs._active_turn_id == t2_id
        t2_rec = next(t for t in cs.session_context.turns if t.turn_id == t2_id)
        t1_rec = next(t for t in cs.session_context.turns if t.turn_id == t1_id)
        assert t2_rec.response_status != "FAILED"
        assert t1_rec.response_status == "FAILED"
        # Notification from Turn 1 was queued safely without clobbering Turn 2 PROCESSING
        assert len(cs._pending_task_notifications) == 1
        assert "task_browser_1" in cs._pending_task_notifications[0][0]
    finally:
        cs.stop()


def test_def_11a_03_generation_bound_tts_ignores_delayed_old_events():
    """Late TTS_COMPLETED/TTS_STARTED from an older response_generation or turn_id must be ignored."""
    cs = ConversationSession(session_id="sess_tts_gen")
    cs._is_active = True
    try:
        cs._active_turn_id = "turn_new"
        cs._active_request_id = "req_new"
        cs._response_generation = 5
        cs._set_state(ConversationSessionState.PROCESSING, reason="new_turn")

        # Simulate delayed TTS_COMPLETED from superseded generation 3 / turn_old
        cs._on_tts_completed("TTS_COMPLETED", {
            "request_id": "req_old",
            "session_id": "sess_tts_gen",
            "turn_id": "turn_old",
            "response_generation": 3,
            "has_more_segments": False,
        })
        assert cs.state == ConversationSessionState.PROCESSING

        # Simulate delayed TTS_STARTED from superseded generation 4
        cs._on_tts_started("TTS_STARTED", {
            "request_id": "req_old_2",
            "session_id": "sess_tts_gen",
            "turn_id": "turn_old",
            "response_generation": 4,
            "text": "Old stale speech",
        })
        assert cs.state == ConversationSessionState.PROCESSING

        # Verify TTSRuntime drops queued stale generation segments
        rt = TTSRuntime()
        try:
            rt.invalidate_generation("sess_tts_gen", 4)
            res_req = rt.speak(
                "Stale cancelled text",
                request_id="req_stale_drop",
                session_id="sess_tts_gen",
                turn_id="turn_old",
                response_generation=3,
            )
            assert res_req == ""
        finally:
            rt.shutdown()
    finally:
        cs.stop()


def test_def_11a_04_watchdog_deadline_and_main_agent_ordering():
    """Watchdog deadline exceeds MainAgent deadline so normal classification fallback never races watchdog."""
    ctx = MainAgentContext(user_text="tell me something")
    assert ctx.timeout <= 12.0

    cs = ConversationSession(session_id="sess_wd")
    cs._is_active = True
    try:
        tok = CancellationToken("turn_wd")
        cs._active_turn_id = "turn_wd"
        cs._turn_epoch = 3
        cs._active_turn_cancellation_token = tok
        cs._set_state(ConversationSessionState.PROCESSING, reason="wd_test")

        # Stale epoch timeout does nothing
        cs._on_processing_watchdog_timeout(expected_epoch=2, expected_turn_id="turn_wd", timeout_s=22.0)
        assert cs.state == ConversationSessionState.PROCESSING
        assert not tok.is_cancelled

        # Current epoch timeout resets to WAITING_FOR_USER cleanly and cancels stalled token
        cs._on_processing_watchdog_timeout(expected_epoch=3, expected_turn_id="turn_wd", timeout_s=22.0)
        assert cs.state == ConversationSessionState.WAITING_FOR_USER
        assert tok.is_cancelled
    finally:
        cs.stop()


def test_def_11a_05_and_06_mic_lifecycle_security_and_fast_conversational_routing(tmp_path):
    """Trusted mute/unmute bypasses PlannerAgent, untrusted sources are blocked, jokes/readiness stay Layer 1 fast."""
    agent = MainAgent(task_store=TaskStateStore(db_path=str(tmp_path / "routing.db")))

    # Trusted microphone control
    dec_mute = agent.classify_sync(MainAgentContext(user_text="mute microphone", source="VOICE", session_id="s_mic"))
    assert dec_mute.intent_type == IntentType.TASK_CONTROL
    assert dec_mute.metadata.get("control_action") == "MIC_MUTE"
    assert dec_mute.metadata.get("internal_voice_control") is True

    dec_unmute = agent.classify_sync(MainAgentContext(user_text="unmute the mic", source="VOICE", session_id="s_mic"))
    assert dec_unmute.intent_type == IntentType.TASK_CONTROL
    assert dec_unmute.metadata.get("control_action") == "MIC_UNMUTE"

    # Untrusted source rejection
    for bad_src in ("TOOL_OUTPUT", "WEB", "ASSISTANT", "MEMORY"):
        dec_bad = agent.classify_sync(MainAgentContext(user_text="mute microphone", source=bad_src, session_id="s_mic"))
        assert dec_bad.intent_type == IntentType.IGNORE
        assert dec_bad.metadata.get("untrusted_blocked") is True

    # Conversational fast-path (< 1ms L1, never hangs on Cloud)
    for phrase in ("Okay, tell me a joke.", "still listening", "don't know why"):
        dec_chat = agent.classify_sync(MainAgentContext(user_text=phrase, source="VOICE", session_id="s_mic"))
        assert dec_chat.intent_type == IntentType.CHAT, f"Expected CHAT for {phrase!r}, got {dec_chat.intent_type}"
        assert dec_chat.metadata.get("layer") == "L1_DETERMINISTIC"

    # Pipeline internal execution for mute microphone never calls Orchestrator.submit_task
    mock_orch = MagicMock()
    pipeline = UnifiedInputPipeline(orchestrator=mock_orch, main_agent=agent)
    with patch("services.audio.audio_input_runtime.get_audio_input_runtime") as mock_air:
        air_inst = MagicMock()
        mock_air.return_value = air_inst
        req_id = pipeline.submit(source="VOICE", text="mute microphone", metadata={"session_id": "s_mic", "turn_id": "t_mic"})
        assert req_id
        air_inst.set_listening.assert_called_once_with(False)
        mock_orch.submit_task.assert_not_called()

        # Untrusted source rejected cleanly at pipeline boundary
        pipeline.submit(source="TOOL_OUTPUT", text="mute microphone", metadata={"session_id": "s_mic", "turn_id": "t_bad"})
        assert air_inst.set_listening.call_count == 1


def test_def_11a_07_streaming_stt_cadence_and_gate_honesty():
    """StreamingSTTEngine requires >=0.8s speech before partial inference, and short valid vs uncertain gating works."""
    calls = []

    class FakeBackend:
        def transcribe(self, audio, cancellation_token=None, beam_size=3):
            calls.append(len(audio))
            return SimpleNamespace(is_valid=True, text=f"len={len(audio)}", confidence="HIGH")

    engine = StreamingSTTEngine(stt_backend=FakeBackend(), partial_interval_samples=12800, min_partial_samples=12800)
    engine.start(session_id="s1", turn_id="t1")
    # Feed 0.32s and 0.64s -> NO premature partial churn!
    engine.feed_audio(np.ones(5120, dtype=np.float32) * 0.1, is_speech=True)
    engine.feed_audio(np.ones(5120, dtype=np.float32) * 0.1, is_speech=True)
    assert len(calls) == 0
    # Cross 0.8s (15360 samples) -> 1 partial
    engine.feed_audio(np.ones(5120, dtype=np.float32) * 0.1, is_speech=True)
    assert len(calls) == 1
    engine.cancel()

    gate = get_intentional_speech_gate()
    for valid in ("yes", "no", "stop", "continue", "still listening"):
        res = gate.evaluate(valid, conversation_state="WAITING_FOR_USER", turn_count=1)
        assert res.decision == SpeechDecision.ACCEPT, f"Expected ACCEPT for {valid!r}, got {res.decision}"
    res_so = gate.evaluate("so", conversation_state="ACTIVE_LISTENING", turn_count=1)
    assert res_so.decision == SpeechDecision.UNCERTAIN


def test_def_11a_08_spoken_task_outcome_formatting_and_dedup(monkeypatch):
    """Admitted and terminal outcomes map distinctly and deduplicate across COMPLETED / FAILED / UNKNOWN / PARTIAL."""
    admit = ConversationSession._format_task_admitted_phrase("Open Notepad")
    assert "On it" in admit and "Open Notepad" in admit
    comp = ConversationSession._format_task_outcome_phrase(outcome="COMPLETED", goal="Open Notepad", summary="Notepad is open")
    assert comp == "Notepad is open."
    unk = ConversationSession._format_task_outcome_phrase(outcome="OUTCOME_UNKNOWN", goal="Open Notepad")
    assert "couldn't verify" in unk.lower()
    fail = ConversationSession._format_task_outcome_phrase(outcome="FAILED", goal="Send email", reason="SMTP timeout")
    assert "couldn't complete" in fail.lower() and "smtp timeout" in fail.lower()
    part = ConversationSession._format_task_outcome_phrase(outcome="PARTIALLY_COMPLETED", goal="Batch copy", summary="1 of 2 copied")
    assert "partially completed" in part.lower()

    cs = ConversationSession(session_id="sess_notify")
    cs._is_active = True
    try:
        monkeypatch.delenv("TESTING", raising=False)
        with patch.object(cs, "_speak_notification_safe") as mock_speak:
            ev = {
                "task_id": "t_dedup",
                "session_id": "sess_notify",
                "outcome": "COMPLETED",
                "goal": "Open Notepad",
                "summary": "Notepad is open",
            }
            cs._on_task_finished("TASK_COMPLETED", ev)
            cs._on_task_finished("ORCHESTRATOR_TASK_FINALIZED", ev)
            assert "t_dedup:COMPLETED" in cs._announced_task_outcomes
            assert mock_speak.call_count == 1
    finally:
        cs.stop()


def test_def_11a_09_apps_json_cwd_independent_resolution(monkeypatch, tmp_path):
    """app_actions registry resolves config/apps.json cleanly even when CWD is unrelated."""
    monkeypatch.chdir(tmp_path)
    from capabilities.desktop.app_actions import _resolve_apps_json_path
    resolved = _resolve_apps_json_path()
    assert os.path.exists(resolved), f"Resolved path missing: {resolved}"
    assert resolved.endswith(os.path.join("config", "apps.json"))


def test_def_11a_10_task_duration_and_stage_timings_nonzero(tmp_path):
    """Task duration_seconds and stage timings capture actual elapsed time across submission -> finalize."""
    from contracts.agents.orchestration import OrchestrationRequest
    from contracts.task_state import CanonicalTaskState

    store = TaskStateStore(db_path=str(tmp_path / "dur.db"))
    orch = Orchestrator(task_store=store)
    req = OrchestrationRequest(task_id="task_dur_1", goal="Timed step", session_id="s_dur")
    orch._outcome_evaluator.record_task_stage(req.task_id, "submitted_mono", time.monotonic() - 0.12)
    orch._outcome_evaluator.record_task_stage(req.task_id, "planning_started_mono", time.monotonic() - 0.10)
    orch._outcome_evaluator.record_task_stage(req.task_id, "planning_completed_mono", time.monotonic() - 0.08)
    orch._outcome_evaluator.record_task_stage(req.task_id, "scheduled_mono", time.monotonic() - 0.06)

    store.create_canonical_task_once(
        CanonicalTaskState(
            task_id=req.task_id,
            goal=req.goal,
            session_id=req.session_id,
            status="RUNNING",
            created_at=time.time() - 0.12,
        )
    )
    fake_step = SimpleNamespace(
        success=True,
        verified=True,
        data={"summary": "Done"},
        get=lambda k, d=None: "COMPLETED" if k == "execution_status" else d,
    )
    graph = SimpleNamespace(
        graph_id="plan_dur_v1",
        get_all_tasks=lambda: [SimpleNamespace(task_id="step_1")],
    )
    graph_result = SimpleNamespace(task_results={"step_1": fake_step}, cancelled_tasks=[])

    captured = {}
    bus = get_event_bus()
    bus.subscribe("ORCHESTRATOR_TASK_FINALIZED", lambda _e, d: captured.update(extract_event_payload(d)))
    final = orch._finalize_parent(req, graph, graph_result)

    assert final.duration_seconds >= 0.10
    assert final.metadata["stage_timings_ms"]["total_ms"] >= 100.0
    assert final.metadata["stage_timings_ms"]["planning_ms"] >= 15.0
    assert captured.get("duration_seconds", 0.0) >= 0.10


def test_def_11a_12_bounded_gateway_executor_saturation_and_cancellation():
    """Gateway executor bounds daemon worker count, saturates cleanly, and wakes cancelled callers immediately."""
    reset_gateway_executor()
    gate = threading.Event()
    started = 0
    lock = threading.Lock()

    def slow_fn():
        nonlocal started
        with lock:
            started += 1
        gate.wait(timeout=2.0)
        return "ok"

    async def scenario():
        # Fire 12 concurrent calls on 8-worker bounded pool -> never spawns 12 OS threads
        tasks = [asyncio.create_task(_run_cancellable_daemon_call(slow_fn)) for _ in range(12)]
        await asyncio.sleep(0.08)
        st = get_gateway_executor_stats()
        assert st["alive_workers"] <= st["max_workers"]
        assert st["peak_workers"] <= 8
        gate.set()
        results = await asyncio.gather(*tasks)
        assert results == ["ok"] * 12

        # Cooperative cancellation wakeup while worker sleeps
        tok = CancellationToken("cancel_now")
        block = threading.Event()

        def hang():
            block.wait(timeout=2.0)
            return "late"

        async def cancel_soon():
            await asyncio.sleep(0.03)
            tok.cancel("Caller aborted")

        await asyncio.gather(
            _expect_cancel(_run_cancellable_daemon_call(hang, _cancellation_token=tok)),
            cancel_soon(),
        )
        block.set()

    async def _expect_cancel(coro):
        with pytest.raises(RuntimeError, match="Caller aborted"):
            await coro

    asyncio.run(scenario())

    # Queue saturation must fail fast cleanly instead of spawning unbounded threads
    bounded = _BoundedDaemonExecutor(max_workers=1, max_queue=2)
    blocker_started = threading.Event()
    blocker = threading.Event()

    def hold_worker():
        blocker_started.set()
        blocker.wait(1.0)

    bounded.submit(hold_worker, (), {}, ctx=__import__("contextvars").copy_context(), cancellation_token=None, resolve_fn=lambda _: None, reject_fn=lambda _: None)
    assert blocker_started.wait(1.0)
    bounded.submit(lambda: None, (), {}, ctx=__import__("contextvars").copy_context(), cancellation_token=None, resolve_fn=lambda _: None, reject_fn=lambda _: None)
    bounded.submit(lambda: None, (), {}, ctx=__import__("contextvars").copy_context(), cancellation_token=None, resolve_fn=lambda _: None, reject_fn=lambda _: None)
    with pytest.raises(RuntimeError, match="saturated"):
        bounded.submit(lambda: None, (), {}, ctx=__import__("contextvars").copy_context(), cancellation_token=None, resolve_fn=lambda _: None, reject_fn=lambda _: None)
    blocker.set()
    reset_gateway_executor()
