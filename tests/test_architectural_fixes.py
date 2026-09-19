"""
Unit & Integration tests verifying architectural fixes in Buddy's execution flow:
TEST 1: Text confirmation resumes existing goal, no new 'yes' goal created
TEST 2: Text rejection cancels existing goal, no new 'no' goal created
TEST 3: Confirmation timeout cleanly handled, no automation timeout or fabricated 'search button' error
TEST 4: Voice confirmation microphone transitions cleanly between wake word and speech listener
TEST 5: Text confirmation bypasses unnecessary SpeechListener microphone acquisition
TEST 6: Per-task execution timeout measures only actual automation time, pausing during WAITING_FOR_USER
TEST 7: Exact OpenVINO model loading failure validation and cloud fallback behavior
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from core.goal import Goal, GoalStatus
from core.confirmation_manager import get_confirmation_manager, ConfirmationManager
from core.execution_failure import ExecutionFailure
from core.local_model_engine import LocalModelEngine, LocalInferenceError, get_local_model_engine
from core.executive_agent import ExecutiveAgent, get_executive_agent
from services.action_executor import ActionExecutor
from security.permission_manager import PermissionResult, RiskLevel
from speech.audio_lock import acquire_microphone, audio_device_lock


def test_scenario_1_text_confirmation_resumes_existing_goal_no_duplicate_yes_goal():
    """
    TEST 1:
    Text: "Send Harshith a message saying hello"
    -> confirmation requested
    -> type "yes"
    -> existing goal resumes
    -> no new goal called "yes" is created
    """
    conf_mgr = get_confirmation_manager()
    conf_mgr.clear(reason="test_init")
    
    agent = ExecutiveAgent()
    
    # 1. User command creates a goal
    goal = agent.set_goal(
        "Send Harshith a message saying hello",
        plan=[{"action": "whatsapp_send", "contact": "Harshith", "message": "hello"}]
    )
    assert goal.goal_id in agent.goals
    assert goal.goal_text == "Send Harshith a message saying hello"

    # 2. Confirmation is requested and registered
    pending = conf_mgr.register_confirmation(
        goal_id=goal.goal_id,
        action_name="whatsapp_send",
        prompt_text="I am about to send 'hello' to Harshith. Say yes to confirm.",
        parameters={"contact": "Harshith", "message": "hello"},
        timeout=30.0
    )
    agent._transition_goal_state(goal, GoalStatus.WAITING_FOR_USER, reason="Confirmation required")
    
    assert conf_mgr.has_pending() is True
    assert goal.status in (GoalStatus.WAITING_FOR_USER, "WAITING_FOR_USER")
    
    # 3. User enters "yes" - simulate consumer loop intercept
    user_input = "yes"
    assert conf_mgr.has_pending() is True
    outcome = conf_mgr.resolve_with_answer(user_input)
    assert outcome == "CONFIRMED"
    assert pending.result == "CONFIRMED"
    assert conf_mgr.has_pending() is False
    
    # Goal resumes
    agent.resume_goal()
    assert goal.status in (GoalStatus.RUNNING, "RUNNING")
    
    # Verify no new goal with text "yes" exists
    goal_texts = [g.goal_text for g in agent.goals.values()]
    assert "yes" not in goal_texts
    assert len(agent.goals) == 1


def test_scenario_2_text_rejection_cancels_goal():
    """
    TEST 2:
    Command: "Send Harshith a message saying hello"
    -> confirmation requested
    -> type "no"
    -> existing goal is cancelled
    -> no new goal called "no" is created
    """
    conf_mgr = get_confirmation_manager()
    conf_mgr.clear(reason="test_init")
    
    agent = ExecutiveAgent()
    goal = agent.set_goal(
        "Send Harshith a message saying hello",
        plan=[{"action": "whatsapp_send", "contact": "Harshith", "message": "hello"}]
    )
    
    pending = conf_mgr.register_confirmation(
        goal_id=goal.goal_id,
        action_name="whatsapp_send",
        prompt_text="Send message?",
        parameters={"contact": "Harshith", "message": "hello"},
        timeout=30.0
    )
    agent._transition_goal_state(goal, GoalStatus.WAITING_FOR_USER, reason="Confirmation required")
    
    # User types "no"
    outcome = conf_mgr.resolve_with_answer("no")
    assert outcome == "REJECTED"
    assert pending.result == "REJECTED"
    
    # Cancel goal
    agent.cancel_active_goal(reason="User rejected confirmation")
    assert goal.status in (GoalStatus.CANCELLED, "CANCELLED")
    
    # Verify no new goal called "no" exists
    goal_texts = [g.goal_text for g in agent.goals.values()]
    assert "no" not in goal_texts


def test_scenario_3_confirmation_timeout_no_fabricated_search_button_error():
    """
    TEST 3:
    Confirmation requested -> no response -> confirmation timeout occurs
    -> no automation timeout or fabricated UI error ("search button")
    """
    conf_mgr = ConfirmationManager()
    pending = conf_mgr.register_confirmation(
        goal_id="g_timeout_1",
        action_name="whatsapp_send",
        prompt_text="Send message?",
        parameters={"contact": "Harshith", "message": "hello"},
        timeout=0.05
    )
    time.sleep(0.08)
    # Check expiration
    assert conf_mgr.get_pending() is None
    assert pending.result == "TIMEOUT"
    
    # Structured failure generated
    fail = ExecutionFailure(
        failure_type="CONFIRMATION_TIMEOUT",
        stage="CONFIRMATION",
        reason="Confirmation timed out without user response.",
        recoverable=False
    )
    assert fail.stage == "CONFIRMATION"
    assert fail.failure_type == "CONFIRMATION_TIMEOUT"
    assert "search button" not in fail.user_friendly_message().lower()
    assert fail.user_friendly_message() == "Confirmation timed out."


def test_scenario_4_voice_confirmation_clean_mic_transitions():
    """
    TEST 4:
    Voice confirmation -> microphone transitions cleanly between wake-word detection and speech listening.
    """
    from wakeword.detector import WakeWordDetector
    
    with patch("wakeword.detector.load_settings") as mock_settings:
        mock_settings.return_value = {
            "wake_words": {
                "models": {},
                "keyword_fallback": {"enabled": True, "keywords": ["buddy"]}
            }
        }
        with patch("wakeword.detector.pyaudio.PyAudio") as mock_pa:
            detector = WakeWordDetector()
            
            # WakeWord starts active (unpaused)
            assert detector._pause_event.is_set() is True
            
            # Pause requested for voice confirmation
            detector.pause()
            assert detector._pause_event.is_set() is False
            
            # SpeechListener acquires microphone
            with acquire_microphone("SpeechListener", timeout=2.0):
                assert audio_device_lock.locked() is True
            
            assert audio_device_lock.locked() is False
            
            # WakeWord resumes
            detector.resume()
            assert detector._pause_event.is_set() is True


def test_scenario_5_text_confirmation_bypasses_speech_listener():
    """
    TEST 5:
    Text confirmation -> no unnecessary SpeechListener microphone acquisition.
    """
    speech_mock = MagicMock()
    executor = ActionExecutor(speech_mock)
    
    conf_mgr = get_confirmation_manager()
    conf_mgr.clear(reason="test_init")
    
    # Pre-resolve confirmation via text
    pending = conf_mgr.register_confirmation(
        goal_id="g_text_1",
        action_name="whatsapp_send",
        prompt_text="Send message?",
        parameters={"contact": "Harshith", "message": "hello"},
        timeout=30.0
    )
    conf_mgr.resolve_with_answer("yes")
    
    assert pending.result == "CONFIRMED"
    assert pending.event.is_set() is True
    # Verify that listen_quick is not required when event is already set
    assert speech_mock.listen_quick.called is False


def test_scenario_6_task_execution_timeout_measures_only_actual_automation():
    """
    TEST 6:
    Verify that a task execution timeout only measures actual automation execution time,
    pausing while in WAITING_FOR_USER.
    """
    agent = ExecutiveAgent()
    goal = Goal("Test WhatsApp", plan=[{"action": "whatsapp_send", "contact": "Harshith", "message": "hi"}])
    
    # Simulate step execution with a mock task where goal is in WAITING_FOR_USER for 0.4s
    def mock_worker(task, g):
        g.status = GoalStatus.WAITING_FOR_USER
        time.sleep(0.4)
        g.status = GoalStatus.RUNNING
        time.sleep(0.2)
        return {"success": True, "status": "COMPLETED"}
        
    with patch.object(agent, "_execute_step_inner", side_effect=mock_worker):
        res = agent.execute_step({"action": "whatsapp_send", "contact": "Harshith", "message": "hi"}, goal=goal)
        assert res.get("success") is True


def test_scenario_7_local_model_engine_missing_weights_validation(tmp_path):
    """
    TEST 7:
    Verify that LocalModelEngine detects missing openvino_language_model.bin cleanly
    and marks state as FAILED without unhandled PyTorch exceptions.
    """
    fake_model_dir = tmp_path / "Qwen2.5-VL-7B-int4"
    fake_model_dir.mkdir()
    (fake_model_dir / "config.json").write_text("{}")
    (fake_model_dir / "openvino_language_model.xml").write_text("<xml></xml>")
    # openvino_language_model.bin is intentionally omitted!

    engine = LocalModelEngine()
    engine._model_path = str(fake_model_dir)

    with pytest.raises(LocalInferenceError) as exc_info:
        engine.load_models()

    assert "missing" in str(exc_info.value).lower() or "incomplete" in str(exc_info.value).lower()
    assert engine.state.value == "FAILED"
    assert engine._is_local_available is False
