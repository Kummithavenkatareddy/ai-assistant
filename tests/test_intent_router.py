import pytest
from unittest.mock import MagicMock, patch
from core.intent_router import route_intent
from services.action_executor import ActionExecutor
from core.intent_result import IntentResult

def test_intent_router_app_matching():
    # Exact match
    res = route_intent("open chrome")
    assert res == {"type": "OPEN_APP", "app": "chrome", "confidence": 1.0}

    # Case-insensitive
    res = route_intent("LAUNCH SPOTIFY")
    assert res == {"type": "OPEN_APP", "app": "spotify", "confidence": 1.0}

    # Substring / partial match
    res = route_intent("could you open calculator please")
    assert res == {"type": "OPEN_APP", "app": "calculator", "confidence": 1.0}

    res = route_intent("open vscode")
    assert res == {"type": "OPEN_APP", "app": "vscode", "confidence": 1.0}


def test_intent_router_system_matching():
    res = route_intent("volume up please")
    assert res == {"type": "SYSTEM_ACTION", "action": "volume_up"}

    res = route_intent("mute sound")
    assert res == {"type": "SYSTEM_ACTION", "action": "mute"}

    res = route_intent("lock windows now")
    assert res == {"type": "SYSTEM_ACTION", "action": "lock_screen"}

    res = route_intent("close window")
    assert res == {"type": "SYSTEM_ACTION", "action": "close_window"}


def test_intent_router_fallback():
    res = route_intent("how's the weather today?")
    assert res is None

@patch("actions.app_actions.open_app")
@patch("actions.app_actions.get_display_name")
def test_executor_direct_app_launch(mock_get_display, mock_open_app):
    mock_speech = MagicMock()
    executor = ActionExecutor(mock_speech)
    mock_get_display.return_value = "Google Chrome"
    mock_open_app.return_value = True

    intent = {"type": "OPEN_APP", "app": "chrome"}
    status = executor.execute(intent)

    assert status == "success"
    mock_speech.speak.assert_called_once_with("Opening Google Chrome")
    mock_open_app.assert_called_once_with("chrome")

@patch("pyautogui.press")
def test_executor_direct_mute(mock_press):
    mock_speech = MagicMock()
    executor = ActionExecutor(mock_speech)

    intent = {"type": "SYSTEM_ACTION", "action": "mute"}
    status = executor.execute(intent)

    assert status == "success"
    mock_speech.speak.assert_called_once_with("Muting sound")
    mock_press.assert_called_once_with("volumemute")

@patch("ctypes.windll.user32.LockWorkStation")
def test_executor_direct_lock(mock_lock):
    mock_speech = MagicMock()
    executor = ActionExecutor(mock_speech)

    intent = {"type": "SYSTEM_ACTION", "action": "lock_screen"}
    status = executor.execute(intent)

    assert status == "success"
    mock_speech.speak.assert_called_once_with("Locking screen")
    mock_lock.assert_called_once()

def test_executor_fallback_phrase():
    mock_speech = MagicMock()
    executor = ActionExecutor(mock_speech)
    
    # Evaluate permissions block for ai_unavailable
    result = IntentResult(action="ai_unavailable", parameters={})
    status = executor.execute(result)
    
    assert status == "ai_unavailable"
    mock_speech.speak.assert_called_once_with("I couldn't process that, please try again.")
