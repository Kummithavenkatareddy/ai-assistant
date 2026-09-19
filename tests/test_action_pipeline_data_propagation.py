import pytest
from unittest.mock import MagicMock, patch

from core.executive_agent import ExecutiveAgent
from services.action_executor import ActionExecutor, ActionExecutionResult
from security.permission_manager import RiskLevel, PermissionResult


def test_1_task_payload_reaches_confirmation_intact(caplog):
    """Test 1: Input whatsapp_send task reaches confirmation layer with exact contact and message intact."""
    speech_mock = MagicMock()
    executor = ActionExecutor(speech_service=speech_mock)
    task = {
        "action": "whatsapp_send",
        "contact": "harshith",
        "message": "this is a test message"
    }

    spoken_phrases = []
    def mock_speak(phrase, *args, **kwargs):
        spoken_phrases.append(phrase)

    executor.speech = MagicMock()
    executor.speech.speak.side_effect = mock_speak
    executor.speech.listen_quick.return_value = "yes"

    with patch.object(executor.permissions, "evaluate", return_value=PermissionResult(is_allowed=True, risk=RiskLevel.CONFIRMATION_REQUIRED, reason="Confirmation required")):
        with patch.object(executor, "_route_action", return_value="success"):
            with caplog.at_level("INFO"):
                res = executor.execute(task)

    assert res["success"] is True
    assert len(spoken_phrases) > 0
    confirmation_text = spoken_phrases[0]
    assert "harshith" in confirmation_text.lower()
    assert "this is a test message" in confirmation_text.lower()
    assert "[ActionPipeline] Input task: action=whatsapp_send contact=harshith message=this is a test message" in caplog.text
    assert "[ActionPipeline] Confirmation payload: contact=harshith message=this is a test message" in caplog.text


def test_2_task_payload_reaches_whatsapp_execution_layer_intact(caplog):
    """Test 2: Input whatsapp_send task reaches execution routing layer with exact contact and message intact."""
    speech_mock = MagicMock()
    executor = ActionExecutor(speech_service=speech_mock)
    task = {
        "action": "whatsapp_send",
        "contact": "harshith",
        "message": "this is a test message"
    }

    routed_params = []
    def mock_route_action(action, parameters):
        routed_params.append((action, dict(parameters)))
        return "success"

    executor.speech = MagicMock()
    executor.speech.listen_quick.return_value = "yes"

    with patch.object(executor.permissions, "evaluate", return_value=PermissionResult(is_allowed=True, risk=RiskLevel.CONFIRMATION_REQUIRED, reason="Confirmation required")):
        with patch.object(executor, "_route_action", side_effect=mock_route_action):
            res = executor.execute(task)

    assert res["success"] is True
    assert len(routed_params) == 1
    action_name, params = routed_params[0]
    assert action_name == "whatsapp_send"
    assert params.get("contact") == "harshith"
    assert params.get("message") == "this is a test message"


def test_3_missing_contact_validation_failure():
    """Test 3: Missing contact causes structured validation failure, no confirmation, no desktop automation."""
    agent = ExecutiveAgent()
    task = {
        "action": "whatsapp_send",
        "message": "hello"
    }

    res = agent._execute_step_inner(task)

    assert res["success"] is False
    assert res["status"] == "FAILED"
    assert "missing" in res["failure_reason"].lower() and "contact" in res["failure_reason"].lower()


def test_4_missing_message_validation_failure():
    """Test 4: Missing message causes structured validation failure, no desktop automation."""
    agent = ExecutiveAgent()
    task = {
        "action": "whatsapp_send",
        "contact": "harshith"
    }

    res = agent._execute_step_inner(task)

    assert res["success"] is False
    assert res["status"] == "FAILED"
    assert "missing" in res["failure_reason"].lower() and "message" in res["failure_reason"].lower()


def test_5_empty_speech_transcription_results_in_no_speech_not_cancelled():
    """Test 5: Empty speech transcription ('') yields NO_SPEECH / TIMEOUT status, NOT CANCELLED."""
    speech_mock = MagicMock()
    executor = ActionExecutor(speech_service=speech_mock)
    task = {
        "action": "whatsapp_send",
        "contact": "harshith",
        "message": "this is a test message"
    }

    executor.speech.listen_quick.return_value = ""  # Empty audio / silence

    with patch.object(executor.permissions, "evaluate", return_value=PermissionResult(is_allowed=True, risk=RiskLevel.CONFIRMATION_REQUIRED, reason="Confirmation required")):
        with patch.object(executor, "_route_action") as mock_route:
            res = executor.execute(task)

    assert res["success"] is False
    assert res.get("status_string") == "waiting_user"
    assert res.get("status_string") != "cancelled"
    assert "NO_SPEECH" in res.get("failure_reason", "") or "NO_SPEECH" in res.get("verification", "")
    assert not mock_route.called


def test_6_explicit_no_results_in_rejected():
    """Test 6: Explicit 'no' transcription yields REJECTED status ('cancelled')."""
    speech_mock = MagicMock()
    executor = ActionExecutor(speech_service=speech_mock)
    task = {
        "action": "whatsapp_send",
        "contact": "harshith",
        "message": "this is a test message"
    }

    executor.speech.listen_quick.return_value = "no, stop"

    with patch.object(executor.permissions, "evaluate", return_value=PermissionResult(is_allowed=True, risk=RiskLevel.CONFIRMATION_REQUIRED, reason="Confirmation required")):
        with patch.object(executor, "_route_action") as mock_route:
            res = executor.execute(task)

    assert res["success"] is False
    assert res.get("status_string") == "cancelled"
    assert "rejected" in res.get("failure_reason", "").lower() or "rejected" in res.get("verification", "").lower()
    assert not mock_route.called


def test_7_explicit_yes_results_in_confirmed_and_execution():
    """Test 7: Explicit 'yes' transcription yields CONFIRMED and proceeds to execution."""
    speech_mock = MagicMock()
    executor = ActionExecutor(speech_service=speech_mock)
    task = {
        "action": "whatsapp_send",
        "contact": "harshith",
        "message": "this is a test message"
    }

    executor.speech.listen_quick.return_value = "yes, send it"

    with patch.object(executor.permissions, "evaluate", return_value=PermissionResult(is_allowed=True, risk=RiskLevel.CONFIRMATION_REQUIRED, reason="Confirmation required")):
        with patch.object(executor, "_route_action", return_value="success") as mock_route:
            res = executor.execute(task)

    assert res["success"] is True
    assert mock_route.called
    action_name, params = mock_route.call_args[0]
    assert action_name == "whatsapp_send"
    assert params["contact"] == "harshith"
    assert params["message"] == "this is a test message"
