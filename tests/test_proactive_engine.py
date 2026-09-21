import time
import json
import os
import pytest
from datetime import datetime
from unittest.mock import patch, MagicMock, ANY

from memory.memory_manager import get_memory
from core.proactive_engine import ProactiveEngine, get_proactive_engine

def mock_speak(text, completed_event=None):
    if completed_event:
        completed_event.set()

@pytest.fixture(autouse=True)
def clean_db():
    db = get_memory()
    with db._db.conn() as c:
        c.execute("DELETE FROM episodic_memories")
        c.execute("DELETE FROM daily_summaries")
    if os.path.exists("logs/proactive_learning.json"):
        try:
            os.remove("logs/proactive_learning.json")
        except Exception:
            pass
    yield

def test_decision_scoring_above_and_below_threshold():
    engine = ProactiveEngine()
    engine.interruption_threshold = 0.70
    engine.last_initiative_times = {}
    
    # Cooldown check mocks
    engine._check_cooldown = MagicMock(return_value=True)
    engine._speak_initiative = MagicMock()
    
    # 1. Below threshold: importance=0.8, confidence=0.8 -> score = 0.64 <= 0.70 (silent)
    with patch("ai.generate_chat") as mock_ai:
        mock_ai.return_value = {
            "text": json.dumps({
                "should_speak": True,
                "initiative_type": "Reminder",
                "text": "Hello below",
                "importance": 0.8,
                "confidence": 0.8,
                "reasoning": "test"
            })
        }
        engine._run_llm_proactivity_check({}, "100%", "online")
        engine._speak_initiative.assert_not_called()
        
    # 2. Above threshold: importance=0.9, confidence=0.9 -> score = 0.81 > 0.70 (speaks)
    with patch("ai.generate_chat") as mock_ai:
        mock_ai.return_value = {
            "text": json.dumps({
                "should_speak": True,
                "initiative_type": "Reminder",
                "text": "Hello above",
                "importance": 0.9,
                "confidence": 0.9,
                "reasoning": "test"
            })
        }
        engine._run_llm_proactivity_check({}, "100%", "online")
        engine._speak_initiative.assert_called_once_with("Reminder", "Hello above")

@patch("core.events.get_system_state")
def test_interruption_safety_suppression(mock_get_state):
    assistant = MagicMock()
    assistant.speech.is_speaking_or_queued.return_value = False
    
    engine = ProactiveEngine(assistant)
    engine.last_interruption_time = 0.0
    engine.last_initiative_times = {}
    
    # 1. State is IDLE, no TTS -> can interrupt
    mock_get_state.return_value = "IDLE"
    assert engine.can_interrupt() is True
    
    # 2. State is LISTENING -> cannot interrupt
    mock_get_state.return_value = "LISTENING"
    assert engine.can_interrupt() is False
    
    # 3. TTS is speaking -> cannot interrupt
    mock_get_state.return_value = "IDLE"
    assistant.speech.is_speaking_or_queued.return_value = True
    assert engine.can_interrupt() is False
    assistant.speech.is_speaking_or_queued.return_value = False
    
    # 4. ExecutiveAgent is running -> cannot interrupt
    with patch("core.executive_agent.get_executive_agent") as mock_exec_agent:
        mock_exec_agent.return_value.goal_status = "RUNNING"
        assert engine.can_interrupt() is False

def test_cooldown_deduplication():
    engine = ProactiveEngine()
    engine.last_initiative_times = {}
    engine.last_initiative_times["Warning"] = time.time() - 10.0
    
    # Warning has cooldown of 1200 seconds -> not elapsed
    assert engine._check_cooldown("Warning", 1200.0) is False
    
    # Warning with 5.0 seconds cooldown -> elapsed
    assert engine._check_cooldown("Warning", 5.0) is True

@patch("core.desktop_context_manager.get_desktop_context_manager")
@patch("services.assistant_manager.assistant")
@patch("core.events.get_system_state")
@patch("core.executive_agent.get_executive_agent")
def test_urgent_alerts_battery_and_network(mock_exec_agent, mock_get_state, mock_assistant, mock_desktop_mgr):
    mock_get_state.return_value = "IDLE"
    mock_exec_agent.return_value.goal_status = "IDLE"
    import core.events
    core.events.vad_active = False
    
    engine = ProactiveEngine(mock_assistant)
    engine.interruption_threshold = 0.70
    engine._last_llm_attempt = time.time()
    engine.last_initiative_times = {}
    
    # Mock speech and executor
    mock_speech = MagicMock()
    mock_speech.is_speaking_or_queued.return_value = False
    mock_speech.speak.side_effect = mock_speak
    mock_assistant.speech = mock_speech
    
    # 1. Low battery alert (< 20%, discharging)
    mock_desktop_mgr.return_value.context = {
        "battery": "15% (Discharging)",
        "network": "online",
        "cpu": "10.0"
    }
    
    engine._evaluate_observations()
    mock_speech.speak.assert_any_call("Battery has dropped below 20%. I recommend plugging in.")
    
    # Reset mock
    mock_speech.speak.reset_mock()
    
    # 2. Network offline alert
    mock_desktop_mgr.return_value.context = {
        "battery": "100% (AC Power)",
        "network": "offline",
        "cpu": "10.0"
    }
    
    engine._evaluate_observations()
    mock_speech.speak.assert_any_call("The internet connection disappeared. I'll automatically switch to local models.")

def test_learning_feedback_loop():
    engine = ProactiveEngine()
    engine.interruption_threshold = 0.70
    engine.last_initiative_times = {}
    
    # Create mock pending suggestion
    engine.last_proactive_suggestion = {
        "type": "Reminder",
        "text": "Do your chores",
        "timestamp": time.time(),
        "status": "PENDING"
    }
    
    # 1. Accepted -> threshold drops
    engine.handle_user_input("yes, please go ahead")
    assert engine.interruption_threshold < 0.70
    
    # Reset
    engine.interruption_threshold = 0.70
    engine.last_proactive_suggestion = {
        "type": "Reminder",
        "text": "Do your chores",
        "timestamp": time.time(),
        "status": "PENDING"
    }
    
    # 2. Dismissed -> threshold rises
    engine.handle_user_input("shut up, go away")
    assert engine.interruption_threshold > 0.70
    
    # Reset
    engine.interruption_threshold = 0.70
    engine.last_proactive_suggestion = {
        "type": "Reminder",
        "text": "Do your chores",
        "timestamp": time.time() - 40.0,  # 40 seconds ago
        "status": "PENDING"
    }
    
    # 3. Ignored (timeout) -> status checked in loop
    engine._run_loop = MagicMock() # block actual thread logic
    # Call loop step to trigger ignore check
    sugg = engine.last_proactive_suggestion
    if sugg and time.time() - sugg["timestamp"] > 30.0:
        engine.record_feedback(sugg["type"], "ignored")
        engine.last_proactive_suggestion = None
        
    assert engine.interruption_threshold > 0.70
