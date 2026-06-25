import time
import pytest
from unittest.mock import patch, MagicMock
from services.context_collector import SystemContextCollector
from services.greeting_engine import GreetingEngine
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

@patch("services.context_collector.win32gui")
@patch("services.context_collector.win32api")
def test_context_collector(mock_win32api, mock_win32gui):
    mock_win32api.GetTickCount.return_value = 100000.0
    mock_win32gui.IsWindowVisible.return_value = True
    
    # Mock EnumWindows to simulate some open window titles
    def enum_windows_side_effect(callback, titles):
        callback(1234, titles)
        callback(5678, titles)
        return None
        
    mock_win32gui.EnumWindows.side_effect = enum_windows_side_effect
    
    # Mock GetWindowText to return titles for our mock handles
    def get_window_text_side_effect(hwnd):
        if hwnd == 1234:
            return "index.js - ai-assistant - Visual Studio Code"
        elif hwnd == 5678:
            return "Google Chrome"
        return ""
        
    mock_win32gui.GetWindowText.side_effect = get_window_text_side_effect
    mock_win32gui.GetForegroundWindow.return_value = 1234
    
    collector = SystemContextCollector(assistant_start_time=time.time() - 10.0)
    context = collector.collect()
    
    assert context["time_of_day"] in ["morning", "afternoon", "evening", "night"]
    assert context["foreground_app"] == "index.js - ai-assistant - Visual Studio Code"
    assert "VS Code" in context["running_ides"]
    assert context["browser_activity"] == "Google Chrome"
    assert context["current_project"] == "ai-assistant"

@patch("services.greeting_engine.OllamaClient")
@patch("services.greeting_engine.ask_gemini")
def test_greeting_engine(mock_ask_gemini, mock_ollama_client_class):
    mock_ollama = MagicMock()
    mock_ollama.ask.return_value = "Hello Reddy, welcome back."
    mock_ollama_client_class.return_value = mock_ollama
    
    engine = GreetingEngine()
    context = {"time_of_day": "morning", "current_project": "ai-assistant"}
    
    greeting, source, duration = engine.generate_greeting(context)
    assert greeting == "Hello Reddy, welcome back."
    assert source == "ollama"
    
    # Verify fallback if Ollama fails
    mock_ollama.ask.side_effect = Exception("Ollama offline")
    
    # Mock Gemini Client generate_content directly
    with patch("brain.gemini_client._client") as mock_gemini_client:
        mock_response = MagicMock()
        mock_response.text = "Good morning Reddy. Ready to code?"
        mock_gemini_client.models.generate_content.return_value = mock_response
        
        greeting_fallback, source_fallback, duration_fallback = engine.generate_greeting(context)
        assert greeting_fallback == "Good morning Reddy. Ready to code?"
        assert source_fallback == "gemini"

@patch("services.assistant_manager.emit_event")
@patch("services.context_collector.SystemContextCollector")
@patch("services.greeting_engine.GreetingEngine")
@patch("services.assistant_manager.get_memory")
def test_startup_greeting_triggers_conversation_mode(mock_get_memory, mock_greeting_engine_class, mock_collector_class, mock_emit, assistant):
    # Set up collector and greeting mocks
    mock_collector = MagicMock()
    mock_collector.collect.return_value = {"time_of_day": "morning"}
    mock_collector_class.return_value = mock_collector
    
    mock_engine = MagicMock()
    mock_engine.generate_greeting.return_value = ("Good morning Reddy.", "gemini", 0.5)
    mock_greeting_engine_class.return_value = mock_engine

    mock_db = MagicMock()
    mock_db.get_latest_session_summary.return_value = None
    mock_get_memory.return_value = mock_db
    
    assistant.lifecycle = MagicMock()
    assistant.lifecycle.is_active = True
    
    # Run greeting
    assistant._run_startup_greeting()
    
    # Verify events were emitted in order
    mock_emit.assert_any_call("STARTUP_GREETING")
    mock_emit.assert_any_call("SESSION_ANALYZED", {"context": {"time_of_day": "morning", "active_project": "global"}})
    mock_emit.assert_any_call("GREETING_COMPLETED", {"greeting": "Good morning Reddy.", "source": "gemini", "duration": 0.5})
    
    # Verify Conversation Mode is active
    assert assistant.conversation_mode
    mock_emit.assert_any_call("CONVERSATION_MODE_STARTED")

@patch("services.assistant_manager.emit_event")
@patch("services.context_collector.SystemContextCollector")
@patch("services.greeting_engine.GreetingEngine")
@patch("services.assistant_manager.get_memory")
def test_greeting_cooldown(mock_get_memory, mock_greeting_engine_class, mock_collector_class, mock_emit, assistant):
    mock_collector = MagicMock()
    mock_collector.collect.return_value = {"time_of_day": "morning"}
    mock_collector_class.return_value = mock_collector
    
    mock_engine = MagicMock()
    mock_engine.generate_greeting.return_value = ("Good morning Reddy.", "gemini", 0.5)
    mock_greeting_engine_class.return_value = mock_engine

    mock_db = MagicMock()
    mock_db.get_latest_session_summary.return_value = None
    mock_get_memory.return_value = mock_db
    
    assistant.lifecycle = MagicMock()
    assistant.lifecycle.is_active = True
    
    # First trigger should run greeting
    assistant._run_startup_greeting()
    assert mock_emit.call_count > 0
    mock_emit.reset_mock()
    
    # Second immediate trigger should skip greeting due to cooldown
    assistant._run_startup_greeting()
    mock_emit.assert_called_once_with("IDLE")
