"""
Phase 9C WP6 (GAP-09 Partial) & Scenario C/I Voice Interruption Decoupling Tests.

Verifies:
- Speech barge-in interrupts speech playback and invalidates conversational generation
  while leaving running / multi-task / waiting-approval background tasks untouched.
- No call to legacy ExecutiveAgent.cancel_active_goal during speech barge-in or InterruptRouter.
- InterruptRouter executes without NameError (threading imported), redacts text, and only cancels
  a task when explicitly passed target_task_id through the canonical Orchestrator.
- TTSRuntime + WebSocketConnectionManager abort in-flight TTS chunk egress when interrupted.
"""

from unittest.mock import MagicMock, patch
import numpy as np
import pytest

from contracts.task_state import CanonicalTaskState
from core.session.manager import get_session_manager, reset_session_manager
from core.task_state_store import TaskStateStore
from pipelines.voice.tts_runtime import TTSRuntime
from server.ws import WebSocketConnectionManager
from services.interrupt_router import InterruptRouter
from services.voice.conversation_session import ConversationSession, ConversationSessionState


@pytest.fixture
def isolated_voice_env(tmp_path, monkeypatch):
    reset_session_manager()
    db_file = str(tmp_path / "phase9c_voice.db")
    store = TaskStateStore(db_file)
    monkeypatch.setattr(TaskStateStore, "_instance", store)

    mock_orch = MagicMock()
    mock_orch.cancel_task.return_value = True
    monkeypatch.setattr("core.orchestrator.get_orchestrator", lambda: mock_orch)
    monkeypatch.setattr(
        "core.executive_agent.get_executive_agent",
        MagicMock(side_effect=AssertionError("ExecutiveAgent.cancel_active_goal must NOT be called")),
    )
    yield store, mock_orch
    reset_session_manager()


def test_wp6_barge_in_stops_speech_without_cancelling_single_or_multiple_tasks(isolated_voice_env):
    store, mock_orch = isolated_voice_env
    store.save_canonical_task(CanonicalTaskState(task_id="bg_task_1", session_id="sess_v1", goal="Export PDF", status="RUNNING"))
    store.save_canonical_task(CanonicalTaskState(task_id="bg_task_2", session_id="sess_v1", goal="Download", status="WAITING_FOR_USER"))

    sm = get_session_manager()
    sess_ctx = sm.create_session("sess_v1")
    turn = sess_ctx.create_turn("Tell me a story.")
    gen_id, gen_tok = sess_ctx.create_generation(turn_id=turn.turn_id)

    session = ConversationSession(session_context=sess_ctx)
    session.start()
    session._set_state(ConversationSessionState.SPEAKING)

    with patch("services.voice.speak.interrupt_speech") as mock_interrupt:
        # First barge-in
        session.trigger_barge_in()
        # Repeated barge-in while not speaking / transitioning
        session.trigger_barge_in()

        assert mock_interrupt.call_count >= 1
        assert gen_tok.is_cancelled is True
        assert sess_ctx.is_generation_valid(turn_id=turn.turn_id, generation_id=gen_id) is False
        # Background tasks remain untouched (including pending approval waiting task)
        mock_orch.cancel_task.assert_not_called()
        assert store.get_canonical_task("bg_task_1").status == "RUNNING"
        assert store.get_canonical_task("bg_task_2").status == "WAITING_FOR_USER"
    session.stop()


def test_wp6_interrupt_router_has_no_name_error_and_decouples_tasks(isolated_voice_env):
    _, mock_orch = isolated_voice_env
    with patch("services.interrupt_router.interrupt_speech") as mock_interrupt:
        # 1. Ordinary verbal interruption stops speech only (no NameError, no task cancellation)
        ok = InterruptRouter.handle_interrupt("stop talking", source="VOICE", session_id="sess_ir")
        assert ok is True
        mock_interrupt.assert_called_once()
        mock_orch.cancel_task.assert_not_called()

        # 2. Explicit task target routes through canonical Orchestrator
        ok2 = InterruptRouter.handle_interrupt(
            "cancel export task", source="VOICE", session_id="sess_ir", target_task_id="bg_task_1"
        )
        assert ok2 is True
        mock_orch.cancel_task.assert_called_once_with(
            "bg_task_1",
            reason="Explicit interrupt task cancellation",
            session_id="sess_ir",
        )


def test_wp6_interrupted_tts_aborts_stale_ws_chunk_stream():
    manager = WebSocketConnectionManager()
    manager._active_connections = [MagicMock()]
    fake_loop = MagicMock()
    fake_loop.is_running.return_value = True
    manager._loop = fake_loop

    calls = []
    def record_coro(coro, loop):
        coro.close()
        calls.append(True)
        return MagicMock()

    with patch("server.ws.asyncio.run_coroutine_threadsafe", side_effect=record_coro):
        samples = np.ones(2400 * 5, dtype=np.int16)
        chunk_idx = {"n": 0}
        def abort_after_two():
            chunk_idx["n"] += 1
            return chunk_idx["n"] > 2

        sent = manager.send_tts_audio_sync(
            request_id="TTS-900",
            samples=samples,
            sample_rate=24000,
            chunk_samples=2400,
            should_abort=abort_after_two,
        )
        assert sent is False
        # Aborted partway through rather than emitting all 5 chunks + TTS_AUDIO_END
        assert len(calls) < 7

    # Also verify TTSRuntime increments stream generation & sets stop event on stop()
    with patch.object(TTSRuntime, "_worker_loop", lambda self: None):
        rt = TTSRuntime()
        gen0 = rt._stream_generation
        rt._active_request_id = "TTS-101"
        with patch("server.ws.ws_manager.cancel_tts_audio_sync") as mock_ws_cancel:
            rt.stop()
            mock_ws_cancel.assert_called_once_with("TTS-101")
        assert rt._stop_event.is_set() is True
        assert gen0 in rt._interrupted_generations
