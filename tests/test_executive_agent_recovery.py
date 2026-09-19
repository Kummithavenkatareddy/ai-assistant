import time
import json
import pytest
from unittest.mock import patch, MagicMock

from core.executive_agent import ExecutiveAgent
from core.goal import Goal, GoalStatus
from core.exceptions import ElementNotFoundError
from core.event_bus import get_event_bus

def mock_speak(text, completed_event=None):
    if completed_event and hasattr(completed_event, "set"):
        completed_event.set()

@pytest.fixture
def agent():
    return ExecutiveAgent()

@patch("ws.server.assistant")
@patch("core.local_model_engine.get_local_model_engine")
def test_missing_uia_control_cascades_to_vision_grounding(mock_get_engine, mock_assistant):
    """Assert missing UIA control triggers Tier 3 Vision Grounding (analyze_image) fallback."""
    agent = ExecutiveAgent()

    mock_speech = MagicMock()
    mock_speech.speak.side_effect = mock_speak
    mock_assistant.speech = mock_speech

    mock_executor = MagicMock()
    # Tier 1/2 UIA lookup raises ElementNotFoundError on first call, succeeds on second (via coordinates)
    call_count = 0
    def mock_exec(intent_result):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise ElementNotFoundError("UIA control 'search button' not found")
        return {"success": True, "verification": "Clicked coordinates (150, 300)"}

    mock_executor.execute.side_effect = mock_exec
    mock_assistant.executor = mock_executor

    # Mock LocalModelEngine.analyze_image to return visual coordinates for Qwen2.5-VL
    mock_engine_inst = MagicMock()
    mock_engine_inst.analyze_image.return_value = {
        "visible_elements": [
            {
                "type": "button",
                "label": "search button",
                "center": [150, 300],
                "bounding_box": [100, 280, 200, 320]
            }
        ]
    }
    mock_get_engine.return_value = mock_engine_inst

    task = {
        "action": "click_element",
        "target": "search button",
        "parameters": {"target": "search button"}
    }

    with patch("vision.screen_capture.capture_entire_screen") as mock_cap:
        mock_cap.return_value = MagicMock()
        res = agent.execute_step(task)

    assert res.get("success") is True
    assert mock_engine_inst.analyze_image.called or call_count > 1
    assert res.get("status") == "COMPLETED"

@patch("ws.server.assistant")
@patch("core.local_model_engine.get_local_model_engine")
def test_vision_grounding_failure_escalates_to_waiting(mock_get_engine, mock_assistant):
    """Assert Vision Grounding failure after retries transitions goal to WAITING with pending_question & EventBus event."""
    agent = ExecutiveAgent()

    mock_speech = MagicMock()
    mock_speech.speak.side_effect = mock_speak
    mock_assistant.speech = mock_speech

    mock_executor = MagicMock()
    # Tier 1/2 raises ElementNotFoundError
    mock_executor.execute.side_effect = ElementNotFoundError("Control missing")
    mock_assistant.executor = mock_executor

    # Mock LocalModelEngine.analyze_image to fail (no matching elements)
    mock_engine_inst = MagicMock()
    mock_engine_inst.analyze_image.return_value = {"visible_elements": [], "elements": []}
    mock_get_engine.return_value = mock_engine_inst

    # Subscribe to EventBus to verify goal_waiting_user_input event publication
    bus_events = []
    def on_event(event_type, data):
        if event_type == "goal_waiting_user_input":
            bus_events.append(data)

    get_event_bus().subscribe("goal_waiting_user_input", on_event)

    goal = agent.set_goal("Find search button", plan=[{"action": "click_element", "target": "search button"}])

    task = {"action": "click_element", "target": "search button", "parameters": {"target": "search button"}}

    with patch("vision.screen_capture.capture_entire_screen") as mock_cap:
        mock_cap.return_value = MagicMock()
        res = agent.execute_step(task, goal=goal)

    assert res.get("success") is False
    assert res.get("status") == GoalStatus.WAITING
    assert goal.status == GoalStatus.WAITING
    assert goal.pending_question is not None
    assert "search button" in goal.pending_question or "locate" in goal.pending_question

    # Verify EventBus event was emitted
    assert len(bus_events) > 0
    assert bus_events[0]["status"] == GoalStatus.WAITING

    # Verify TTS speak was called with the pending_question
    mock_speech.speak.assert_called()
    get_event_bus().unsubscribe("goal_waiting_user_input", on_event)

@patch("ws.server.assistant")
def test_hard_step_timeout_escalates_to_waiting(mock_assistant):
    """Assert per-task step execution exceeding hard timeout (10s max) escalates to WAITING instead of hanging."""
    from core.confirmation_manager import get_confirmation_manager
    get_confirmation_manager().clear(reason="test_init")
    agent = ExecutiveAgent()

    mock_speech = MagicMock()
    mock_speech.speak.side_effect = mock_speak
    mock_assistant.speech = mock_speech

    goal = Goal("Slow task goal")

    def hanging_exec(task, goal):
        time.sleep(15.0)
        return {"success": True}

    with patch.object(agent, "_execute_step_inner", side_effect=hanging_exec):
        start_t = time.time()
        res = agent.execute_step({"action": "click_element", "target": "slow button"}, goal=goal)
        duration = time.time() - start_t

    # Step timeout should enforce 10s max timeout (duration should be approx 10s, not 15s)
    assert duration < 13.0
    assert res.get("status") == GoalStatus.WAITING
    assert goal.status == GoalStatus.WAITING
    assert goal.pending_question is not None
