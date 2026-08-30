import pytest
import os
import json
import threading
from unittest.mock import MagicMock, patch, ANY
from core.conversation_manager import ConversationManager, get_conversation_manager
from services.assistant_manager import AssistantManager

@patch("ai.generate_chat")
def test_conversation_manager_chat(mock_generate_chat):
    mock_generate_chat.return_value = {
        "text": json.dumps({
            "classification": "CHAT",
            "response": "Good morning, Reddy. What are we building?",
            "state": {
                "active_topic": "Greeting",
                "current_task": "Coding ConversationManager",
                "user_mood": "happy",
                "pending_question": "None",
                "conversation_summary": "Reddy greeted the AI."
            }
        })
    }

    # Force a fresh manager instance
    mgr = ConversationManager()
    mgr.messages = []
    
    res = mgr.process_message("Good morning")
    
    assert res["classification"] == "CHAT"
    assert res["response"] == "Good morning, Reddy. What are we building?"
    assert mgr.active_topic == "Greeting"
    assert mgr.user_mood == "happy"
    assert mgr.current_task == "Coding ConversationManager"
    assert len(mgr.messages) == 2  # User message + assistant response
    assert mgr.messages[0]["content"] == "Good morning"
    assert mgr.messages[1]["content"] == "Good morning, Reddy. What are we building?"


@patch("ai.generate_chat")
def test_conversation_manager_action(mock_generate_chat):
    mock_generate_chat.return_value = {
        "text": json.dumps({
            "classification": "ACTION",
            "response": "",
            "state": {
                "active_topic": "Workspace control",
                "current_task": "Opening editor",
                "user_mood": "focused",
                "pending_question": "None",
                "conversation_summary": "Reddy requested to open an app."
            }
        })
    }

    mgr = ConversationManager()
    mgr.messages = []
    
    res = mgr.process_message("organize my workspace files and create a summary report")
    
    assert res["classification"] == "ACTION"
    assert res["response"] == ""
    assert mgr.active_topic == "Workspace control"
    assert mgr.user_mood == "focused"
    assert len(mgr.messages) == 1  # Only user message is appended for actions
    assert mgr.messages[0]["content"] == "organize my workspace files and create a summary report"



@patch("ai.generate_chat")
def test_conversation_manager_fallback(mock_generate_chat):
    # Simulate LLM failing or returning garbage
    mock_generate_chat.side_effect = Exception("API down")

    mgr = ConversationManager()
    mgr.messages = []
    
    # Text contains "tired" -> Heuristic chat check should catch it
    res = mgr.process_message("I am tired today")
    
    assert res["classification"] == "CHAT"
    assert "tired" in res["response"].lower() or "break" in res["response"].lower()


@patch("services.assistant_manager.emit_event")
@patch("core.conversation_manager.ConversationManager.process_message")
def test_assistant_manager_pipeline_chat_route(mock_process_message, mock_emit):
    mock_process_message.return_value = {
        "classification": "CHAT",
        "response": "Sure, I am here."
    }

    assistant = AssistantManager()
    assistant.speech = MagicMock()
    
    # Handle the completed_event block by setting the event inside the side_effect
    def mock_speak(text, completed_event=None):
        if completed_event:
            completed_event.set()
    assistant.speech.speak.side_effect = mock_speak
    
    assistant.lifecycle = MagicMock()
    assistant.lifecycle.is_active = True

    with patch("services.assistant_manager.get_memory") as mock_get_memory:
        assistant.process_text_pipeline("hello")
        
        # Verify speech service was called to output assistant response
        assistant.speech.speak.assert_any_call("Sure, I am here.", ANY)

        # Verify the pipeline logged to history table
        mock_get_memory.return_value.log.assert_called_with(
            command="hello",
            action="chat_response",
            params={"response": "Sure, I am here."},
            result="success"
        )
