import time
import pytest
from unittest.mock import patch, MagicMock
import threading

from services.proactive_suggestion_engine import (
    should_skip_suggestion,
    is_fullscreen_active,
    is_gaming_or_presentation_active,
    CooldownManager,
    ProactiveSuggestionEngine,
    check_recent_history_metrics
)
from services.assistant_manager import AssistantManager


@pytest.fixture
def assistant():
    manager = AssistantManager()
    manager.config = MagicMock()
    manager.config.settings = {
        "wake_words": {
            "conversation_mode_timeout": 15.0,
            "wake_response_enabled": False,
            "greeting_cooldown": 10.0
        }
    }
    manager.wake_word = MagicMock()
    manager.wake_word.detector = MagicMock()
    manager.wake_word.detector.last_detection_time_ms = 0.0
    
    manager.speech = MagicMock()
    manager.speech.get_last_metrics.return_value = {
        "speech_capture_sec": 0.0,
        "whisper_sec": 0.0
    }
    
    def mock_speak(text, completed_event=None):
        if completed_event:
            completed_event.set()
    manager.speech.speak.side_effect = mock_speak
    
    manager.executor = MagicMock()
    return manager


@patch("services.proactive_suggestion_engine.get_system_state")
@patch("services.proactive_suggestion_engine.is_fullscreen_active")
def test_safety_check_overrides(mock_fullscreen, mock_get_state):
    # Case 1: Assistant is busy (not IDLE)
    mock_get_state.return_value = "LISTENING"
    mock_fullscreen.return_value = False
    assert should_skip_suggestion("Notepad") is True
    
    # Case 2: Fullscreen is active
    mock_get_state.return_value = "IDLE"
    mock_fullscreen.return_value = True
    assert should_skip_suggestion("Notepad") is True
    
    # Case 3: Gaming application in foreground
    mock_get_state.return_value = "IDLE"
    mock_fullscreen.return_value = False
    assert should_skip_suggestion("Cyberpunk 2077") is True
    assert should_skip_suggestion("Steam Client Bootstrapper") is True
    
    # Case 4: Presentation active
    assert should_skip_suggestion("My Presentation - Google Slides") is True
    
    # Case 5: Safe to prompt
    assert should_skip_suggestion("Visual Studio Code") is False


def test_cooldown_manager():
    cooldown = CooldownManager()
    now = time.time()
    
    # Initially no cooldown
    assert cooldown.is_cooldown_active(now) is False
    
    # After one suggestion, 30m cooldown active
    cooldown.record_suggestion()
    assert cooldown.is_cooldown_active(now + 10 * 60) is True  # 10 mins later - blocked
    assert cooldown.is_cooldown_active(now + 31 * 60) is False # 31 mins later - allowed
    
    # Check daily limit of 3
    cooldown.suggestion_dates = []
    today = datetime_now_str()
    cooldown.suggestion_dates = [today, today, today]
    assert cooldown.is_cooldown_active(now + 31 * 60) is True # Blocked since daily limit is 3
    
    # Dismissed suggestions behavior
    suggestion = "Would you like me to analyze logs?"
    assert cooldown.is_recently_dismissed(suggestion) is False
    cooldown.dismiss_suggestion(suggestion)
    assert cooldown.is_recently_dismissed(suggestion) is True
    assert cooldown.is_recently_dismissed("Different suggestion") is False


@patch("services.proactive_suggestion_engine.get_memory")
def test_history_metrics(mock_get_memory):
    mock_db = MagicMock()
    mock_get_memory.return_value = mock_db
    
    # Setup mock history logs
    mock_db.history.recent.return_value = [
        {"command": "build project", "action": "terminal_run", "result": "failure"},
        {"command": "build project", "action": "terminal_run", "result": "failure"},
        {"command": "run app", "action": "terminal_run", "result": "success"},
    ]
    
    metrics = check_recent_history_metrics()
    assert metrics["repeated_errors_count"] == 2
    assert metrics["consecutive_errors"] == 2
    assert metrics["most_repeated_command_count"] == 2


@patch("services.proactive_suggestion_engine.ask_ai_general")
def test_suggestion_scoring_filter(mock_ask_ai, assistant):
    engine = ProactiveSuggestionEngine(assistant)
    
    # Mock LLM returning score below threshold (0.50)
    mock_ask_ai.return_value = '{"should_suggest": true, "category": "Development Assistance", "confidence_score": 0.50, "suggestion_text": "Review logs?", "trigger_reason": "Errors"}'
    context = {"foreground_app": "VS Code"}
    metrics = {"consecutive_errors": 2, "most_repeated_command_count": 1, "raw_history": []}
    
    res = engine.generate_proactive_suggestion(context, metrics)
    assert res is not None
    assert res["confidence_score"] == 0.50
    
    # In evaluate_and_trigger, it should not trigger the assistant if confidence is below 0.75
    with patch.object(assistant, "trigger_proactive_suggestion") as mock_trigger:
        with patch.object(engine.cooldown, "is_cooldown_active", return_value=False):
            with patch.object(engine.cooldown, "is_recently_dismissed", return_value=False):
                with patch("services.proactive_suggestion_engine.should_skip_suggestion", return_value=False):
                    engine.evaluate_and_trigger()
                    mock_trigger.assert_not_called()
                    
    # Mock LLM returning score above threshold (0.90)
    mock_ask_ai.return_value = '{"should_suggest": true, "category": "Development Assistance", "confidence_score": 0.90, "suggestion_text": "Review logs?", "trigger_reason": "Errors"}'
    with patch.object(assistant, "trigger_proactive_suggestion") as mock_trigger:
        with patch.object(engine.cooldown, "is_cooldown_active", return_value=False):
            with patch.object(engine.cooldown, "is_recently_dismissed", return_value=False):
                with patch("services.proactive_suggestion_engine.should_skip_suggestion", return_value=False):
                    engine.evaluate_and_trigger()
                    # Trigger runs in a separate thread. Let's wait a brief moment
                    time.sleep(0.1)
                    mock_trigger.assert_called_once_with("Review logs?", 0.90, "Development Assistance", "Errors")


@patch("services.assistant_manager.emit_event")
@patch("services.assistant_manager.get_memory")
def test_voice_affirmation_processing(mock_get_memory, mock_emit, assistant):
    mock_db = MagicMock()
    mock_get_memory.return_value = mock_db
    
    # 1. Test Accept Suggestion Flow
    assistant.active_suggestion = {
        "text": "Review logs?",
        "score": 0.90,
        "category": "Development Assistance",
        "trigger_reason": "Errors"
    }
    
    with patch("core.events.get_system_state", return_value="PROACTIVE_SUGGESTION"):
        assistant.accept_suggestion()
        mock_emit.assert_any_call("SUGGESTION_ACCEPTED")
        assert assistant.conversation_mode is True
        assert assistant.active_suggestion is None
        mock_db.log.assert_called_once()
        
    # 2. Test Dismiss Suggestion Flow
    assistant.conversation_mode = False
    assistant.active_suggestion = {
        "text": "Review logs?",
        "score": 0.90,
        "category": "Development Assistance",
        "trigger_reason": "Errors"
    }
    mock_db.log.reset_mock()
    mock_emit.reset_mock()
    
    with patch("core.events.get_system_state", return_value="PROACTIVE_SUGGESTION"):
        assistant.dismiss_suggestion()
        mock_emit.assert_any_call("SUGGESTION_DISMISSED")
        mock_emit.assert_any_call("IDLE")
        assert assistant.conversation_mode is False
        assert assistant.active_suggestion is None
        mock_db.log.assert_called_once()


def datetime_now_str():
    import datetime
    return datetime.datetime.now().strftime("%Y-%m-%d")
