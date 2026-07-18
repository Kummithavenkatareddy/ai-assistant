import time
import pytest
from unittest.mock import patch, MagicMock
from services.assistant_manager import AssistantManager

@pytest.fixture
def assistant():
    manager = AssistantManager()
    manager.config = MagicMock()
    manager.config.settings = {
        "wake_words": {
            "conversation_mode_timeout": 15.0,
            "wake_response_enabled": False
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
    
    # Mock speak to set completed_event to prevent blocking
    def mock_speak(text, completed_event=None):
        if completed_event:
            completed_event.set()
    manager.speech.speak.side_effect = mock_speak
    
    manager.executor = MagicMock()
    return manager

def test_conversation_mode_initialization(assistant):
    assert not assistant.conversation_mode
    assert assistant.conversation_start_time is None
    assert assistant.last_interaction_time is None

def test_get_conversation_timeout(assistant):
    # Custom config
    assert assistant.get_conversation_timeout() == 15.0

    # Default fallback
    assistant.config.settings = {}
    assert assistant.get_conversation_timeout() == 15.0

@patch("services.assistant_manager.emit_event")
def test_start_stop_conversation_mode(mock_emit, assistant):
    # Test start
    assistant.start_conversation_mode()
    assert assistant.conversation_mode
    assert assistant.conversation_start_time is not None
    assert assistant.last_interaction_time is not None
    mock_emit.assert_called_with("CONVERSATION_SESSION")

    # Reset mock and test stop
    mock_emit.reset_mock()
    assistant.stop_conversation_mode(reason="test")
    assert not assistant.conversation_mode
    assert assistant.conversation_start_time is None
    assert assistant.last_interaction_time is None
    mock_emit.assert_any_call("PASSIVE_MODE")

@patch("services.assistant_manager.emit_event")
def test_listen_and_process_success_resets_timer(mock_emit, assistant):
    assistant.start_conversation_mode()
    initial_time = assistant.last_interaction_time
    
    # Mock speech.listen to return a command
    assistant.speech.listen.return_value = "Open VS Code"
    
    # We need to mock lifecycle to be active
    assistant.lifecycle = MagicMock()
    assistant.lifecycle.is_active = True
 
    # Sleep briefly to ensure time difference
    time.sleep(0.01)

    with patch.object(assistant, "process_text_pipeline") as mock_pipeline:
        assistant._listen_and_process_impl()
        mock_pipeline.assert_called_once_with("Open VS Code")
        
    assert assistant.last_interaction_time > initial_time
    # Should emit CONVERSATION_SESSION at the end of command processing
    mock_emit.assert_any_call("CONVERSATION_SESSION")

@patch("services.assistant_manager.emit_event")
def test_listen_and_process_silence_keeps_active_but_does_not_reset_timer(mock_emit, assistant):
    assistant.start_conversation_mode()
    initial_time = assistant.last_interaction_time
    
    # Mock speech.listen to return empty string (silence)
    assistant.speech.listen.return_value = ""
    assistant.lifecycle = MagicMock()
    assistant.lifecycle.is_active = True

    # Sleep briefly
    time.sleep(0.01)

    with patch.object(assistant, "process_text_pipeline") as mock_pipeline:
        assistant._listen_and_process_impl()
        mock_pipeline.assert_not_called()
        
    # Inactivity timer should NOT have been updated (still initial_time)
    assert assistant.last_interaction_time == initial_time
    # Speech speak should not be called with repeat prompts
    assistant.speech.speak.assert_not_called()
    mock_emit.assert_called_with("CONVERSATION_SESSION")

@patch("services.assistant_manager.emit_event")
def test_run_loop_handles_timeout(mock_emit, assistant):
    # Set timeout to very small value (e.g. 0.01 seconds)
    assistant.config.settings["wake_words"]["conversation_mode_timeout"] = 0.01
    assistant.start_conversation_mode()
    assistant.prompted_anything_else = True # Ensure second timeout triggers shutdown
    
    assistant._running = True
    
    # We want to mock listen_and_process so it doesn't run forever
    assistant.listen_and_process = MagicMock()
    
    # After 0.02 seconds, the check should trigger a timeout in the loop
    time.sleep(0.02)
    
    # Run loop check manually or let it run. Let's mock loop condition to stop after first check
    # Instead of running the thread, we can test the step logic directly inside a patched loop.
    # We patch stop_conversation_mode to set _running to False to break the loop
    original_stop = assistant.stop_conversation_mode
    def custom_stop(reason):
        original_stop(reason)
        assistant._running = False
        
    with patch.object(assistant, "stop_conversation_mode", side_effect=custom_stop) as mock_stop:
        assistant._run_loop()
        mock_stop.assert_called_once_with(reason="timeout")
