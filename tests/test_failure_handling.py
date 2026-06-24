from unittest.mock import MagicMock
from services.action_executor import ActionExecutor
from core.intent_result import IntentResult


def test_execute_ai_unavailable():
    """Verify that when action is ai_unavailable, correct response is spoken and status is returned."""
    mock_speech = MagicMock()
    executor = ActionExecutor(mock_speech)
    result = IntentResult(action="ai_unavailable", parameters={})
    
    status = executor.execute(result)
    
    assert status == "ai_unavailable"
    mock_speech.speak.assert_called_once_with("I couldn't process that, please try again.")



def test_execute_unknown_command():
    """Verify that when action is unknown, correct response is spoken and status is returned."""
    mock_speech = MagicMock()
    executor = ActionExecutor(mock_speech)
    result = IntentResult(action="unknown", parameters={})
    
    status = executor.execute(result)
    
    assert status == "unknown"
    mock_speech.speak.assert_called_once_with("I couldn't understand that request.")


def test_execute_restricted_action():
    """Verify that when an action is blocked by the PermissionManager, correct response is spoken and status is returned."""
    mock_speech = MagicMock()
    executor = ActionExecutor(mock_speech)
    # A dangerous action that would be blocked: terminal_run with "rm -rf /"
    result = IntentResult(action="terminal_run", parameters={"command": "rm -rf /"})
    
    status = executor.execute(result)
    
    assert status == "blocked"
    mock_speech.speak.assert_called_once_with("That action is restricted.")
