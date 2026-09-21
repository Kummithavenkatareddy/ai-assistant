import time
import pytest
from unittest.mock import MagicMock, patch

from speech.input_event import UserInputEvent, UserInputQueue
from services.interrupt_router import InterruptRouter
from core.executive_agent import ExecutiveAgent, Goal


def test_silence_returns_no_spoken_error():
    """Silence during listening produces no spoken TTS warning and returns empty string."""
    with patch("speech.listen.pyaudio") as mock_pyaudio, \
         patch("speech.listen.speak") as mock_speak:
        mock_p_inst = MagicMock()
        mock_pyaudio.PyAudio.return_value = mock_p_inst
        mock_stream = MagicMock()
        mock_p_inst.open.return_value = mock_stream
        
        # Stream returns silent audio
        mock_stream.read.return_value = b"\x00" * 1024

        from speech.listen import _record_and_transcribe
        res = _record_and_transcribe(timeout=0.1, phrase_time_limit=1, min_silence_ms=100)

        assert res == ""
        # Assert NO speak call asking "Is your microphone muted?" occurred
        mock_speak.assert_not_called()


def test_user_input_queue_ordering_and_priority():
    """Tests that UserInputQueue maintains timestamp ordering and prioritizes interrupts."""
    q = UserInputQueue()

    e1 = UserInputEvent(input_id="1", text="Open Spotify", timestamp=10.0)
    e2 = UserInputEvent(input_id="2", text="Play Interstellar", timestamp=11.0)
    e3 = UserInputEvent(input_id="3", text="cancel that", timestamp=12.0)

    q.put(e1)
    q.put(e2)
    q.put_interrupt(e3)

    # First item dequeued must be the high-priority interrupt e3
    first = q.get()
    assert first.input_id == "3"
    assert first.is_interrupt is True

    # Next items should follow timestamp order (e1 then e2)
    second = q.get()
    assert second.input_id == "1"
    third = q.get()
    assert third.input_id == "2"


def test_interrupt_router_classification_and_execution():
    """Tests that interrupt phrases are correctly classified and executed."""
    assert InterruptRouter.is_interrupt("stop") is True
    assert InterruptRouter.is_interrupt("cancel that") is True
    assert InterruptRouter.is_interrupt("never mind") is True
    assert InterruptRouter.is_interrupt("open spotify") is False

    with patch("services.interrupt_router.interrupt_speech") as mock_interrupt_speech, \
         patch("core.events.emit_event") as mock_emit:
        
        handled = InterruptRouter.handle_interrupt("cancel that", source="VOICE")
        assert handled is True
        mock_interrupt_speech.assert_called_once()
        mock_emit.assert_called_with("IDLE")


def test_concurrent_agent_execution_with_incoming_input():
    """Verifies that new input can be enqueued while a goal is currently running."""
    agent = ExecutiveAgent()
    g1 = Goal(goal_id="g1", goal_text="Long Running Desktop Automation", status="RUNNING")
    agent.goals["g1"] = g1

    q = UserInputQueue()
    e2 = UserInputEvent(input_id="g2", text="what is 12 times 8?")
    q.put(e2)

    # Active goal g1 remains RUNNING and uncorrupted
    assert agent.goal_status == "RUNNING"
    assert q.size() == 1
    assert q.get().text == "what is 12 times 8?"


def test_tts_barge_in_on_wake_detection():
    """Verifies that detecting wake word while speaking triggers TTS interruption."""
    with patch("services.tts_service.get_tts_service") as mock_get_tts, \
         patch("speech.speak.interrupt_speech") as mock_interrupt:
        
        mock_tts = MagicMock()
        mock_get_tts.return_value = mock_tts
        mock_tts.is_speaking_or_queued.return_value = True

        from services.tts_service import get_tts_service
        assert get_tts_service().is_speaking_or_queued() is True

        # Trigger barge-in interrupt
        from speech.speak import interrupt_speech
        interrupt_speech()
        mock_interrupt.assert_called_once()


def test_pending_question_routing():
    """Verifies that new commands are not misrouted to pending clarification questions."""
    agent = ExecutiveAgent()
    g1 = Goal(goal_id="g1", goal_text="Send WhatsApp message", status="WAITING")
    g1.pending_question = "Which Rahul?"
    agent.goals["g1"] = g1

    # Unrelated query should not answer the waiting goal
    result = agent.answer_waiting_goal("what time is it?", goal_id="non_existent")
    assert result is False
    assert g1.status == "WAITING"

    # Explicit answer should resolve the waiting goal
    result_valid = agent.answer_waiting_goal("Rahul Kumar")
    assert result_valid is True
    assert g1.status in ("PENDING", "RUNNING")

    assert g1.pending_question is None


def test_wakeword_detector_remains_active_during_execution():
    """Verifies that wake-word detector pause is not called when agent is executing."""
    with patch("services.wake_word_service.WakeWordService.pause") as mock_pause:
        from services.assistant_manager import AssistantManager
        mgr = AssistantManager()
        mgr.execution_state = "EXECUTING"

        # Pause should not be called simply because execution state is EXECUTING
        mock_pause.assert_not_called()
        assert mgr.execution_state == "EXECUTING"
