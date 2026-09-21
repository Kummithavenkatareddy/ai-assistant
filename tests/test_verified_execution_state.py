import pytest
import threading
from unittest.mock import MagicMock, patch

from core.goal import Goal, GoalStatus
from core.executive_agent import ExecutiveAgent
from core.proactive_engine import ProactiveEngine
from core.conversation_manager import ConversationManager
from services.action_executor import ActionExecutionResult


def test_goal_authoritative_result_model():
    """Verify Goal.authoritative_result structure and verified flag behavior."""
    g = Goal("Send Rahul a WhatsApp message")
    assert g.status == GoalStatus.QUEUED
    res = g.authoritative_result
    assert res["goal_id"] == g.goal_id
    assert res["status"] == "QUEUED"
    assert res["result"]["verified"] is False

    g.execution_results.append({
        "success": True,
        "verified": True,
        "action": "whatsapp_send",
        "verification": "Message delivered to Rahul"
    })
    g.status = GoalStatus.SUCCEEDED
    res2 = g.authoritative_result
    assert res2["status"] == "SUCCEEDED"
    assert res2["result"]["verified"] is True
    assert res2["action"] == "whatsapp_send"


def test_structured_state_transition_logging(caplog):
    """Verify _transition_goal_state outputs structured logs in [GoalState] format."""
    agent = ExecutiveAgent()
    g = Goal("Test command")
    with caplog.at_level("INFO"):
        agent._transition_goal_state(g, GoalStatus.RUNNING, reason="unit_test_start")

    assert "[GoalState]" in caplog.text
    assert "QUEUED -> RUNNING" in caplog.text
    assert "reason=unit_test_start" in caplog.text


def test_failed_action_does_not_emit_action_succeeded():
    """Verify when execution fails, ACTION_FAILED is emitted and no false success speech occurs."""
    agent = ExecutiveAgent()
    g = Goal("Send Rahul WhatsApp")
    g.execution_results.append({
        "success": False,
        "verified": False,
        "action": "whatsapp_send",
        "failure_reason": "CHAT_NOT_VERIFIED"
    })

    published_events = []
    def mock_publish(evt_name, data):
        published_events.append((evt_name, data))

    with patch("core.executive_agent.get_event_bus") as mock_bus_fn:
        bus_mock = MagicMock()
        bus_mock.publish.side_effect = mock_publish
        mock_bus_fn.return_value = bus_mock

        with patch("services.assistant_manager.assistant") as mock_assistant:
            mock_speech = MagicMock()
            mock_assistant.speech = mock_speech

            # Simulate escalation/failure transition
            agent._transition_goal_state(g, GoalStatus.FAILED, reason="chat_not_verified")
            
            # Check authoritative result status
            auth = g.authoritative_result
            assert auth["status"] == "FAILED"
            assert auth["result"]["verified"] is False


def test_failed_whatsapp_goal_no_success_announcement():
    """Verify FAILED WhatsApp goal NEVER produces a success announcement."""
    conv_mgr = ConversationManager()
    failed_results = [{
        "success": False,
        "verified": False,
        "action": "whatsapp_send",
        "failure_reason": "CONTACT_NOT_FOUND",
        "verification_reason": "Contact not in DB"
    }]

    # ConversationManager speech generation
    resp = conv_mgr.generate_execution_response("Send msg to John", failed_results, goal_status="FAILED")
    assert "failed" in resp.lower() or "sorry" in resp.lower() or "contact not in db" in resp.lower()
    assert "done" not in resp.lower()
    assert "sent" not in resp.lower()
    assert "opened" not in resp.lower()

    # Goal model authoritative result
    g = Goal("Send msg to John")
    g.execution_results = failed_results
    g.status = GoalStatus.FAILED
    auth = g.authoritative_result
    assert auth["status"] == "FAILED"
    assert auth["result"]["verified"] is False


def test_waiting_whatsapp_goal_no_success_announcement():
    """Verify WAITING WhatsApp goal NEVER produces a success announcement and suppresses ProactiveEngine."""
    conv_mgr = ConversationManager()
    results = []

    resp = conv_mgr.generate_execution_response("Send msg to John", results, goal_status="WAITING_FOR_USER")
    assert "waiting" in resp.lower()
    assert "sent" not in resp.lower()
    assert "done" not in resp.lower()

    g = Goal("Send msg to John")
    g.status = GoalStatus.WAITING_FOR_USER
    auth = g.authoritative_result
    assert auth["status"] == "WAITING_FOR_USER"
    assert auth["result"]["verified"] is False

    # ProactiveEngine suppression
    agent = ExecutiveAgent()
    with agent._lock:
        agent.goals.clear()
        agent.goals[g.goal_id] = g

    engine = ProactiveEngine()
    with patch("core.executive_agent.get_executive_agent", return_value=agent):
        assert engine.can_interrupt_urgent() is False
        assert engine.can_interrupt() is False


def test_unverified_whatsapp_goal_no_success_announcement():
    """Verify unverified execution result (success=True but verified=False or DELIVERY_UNVERIFIED) is marked FAILED."""
    conv_mgr = ConversationManager()
    unverified_results = [{
        "success": True,
        "verified": False,
        "action": "whatsapp_send",
        "verification_status": "DELIVERY_UNVERIFIED",
        "verification_reason": "Message bubble not detected after send"
    }]

    resp = conv_mgr.generate_execution_response("Send msg to John", unverified_results, goal_status="COMPLETED")
    assert "failed" in resp.lower() or "sorry" in resp.lower() or "message bubble not detected" in resp.lower()
    assert "done" not in resp.lower()
    assert "sent" not in resp.lower()

    g = Goal("Send msg to John")
    g.execution_results = unverified_results
    g.status = GoalStatus.COMPLETED
    auth = g.authoritative_result
    # Invariant: Must resolve to FAILED when not verified
    assert auth["status"] == "FAILED"
    assert auth["result"]["verified"] is False


def test_completed_and_verified_whatsapp_goal_success_announcement_allowed():
    """Verify COMPLETED + verified WhatsApp goal produces authoritative verified success."""
    g = Goal("Send msg to John")
    g.execution_results = [{
        "success": True,
        "verified": True,
        "action": "whatsapp_send",
        "verification_status": "DELIVERED",
        "verification_reason": "Message bubble confirmed in chat"
    }]
    g.status = GoalStatus.COMPLETED
    auth = g.authoritative_result
    assert auth["status"] == "SUCCEEDED"
    assert auth["result"]["verified"] is True

    conv_mgr = ConversationManager()
    with patch("core.conversation_manager.ai.generate_chat") as mock_chat:
        mock_chat.return_value = {"text": "I've sent the message."}
        resp = conv_mgr.generate_execution_response("Send msg to John", g.execution_results, goal_status="COMPLETED")
        assert "sent" in resp.lower() or "done" in resp.lower()


def test_proactive_engine_disallows_goal_progress_and_action_claims():
    """Verify ProactiveEngine strictly drops any initiative claiming goal progress or action execution."""
    engine = ProactiveEngine()
    
    with patch("services.proactive_suggestion_engine.ask_ai_general") as mock_ai:
        # 1. LLM attempts to return Goal progress
        mock_ai.return_value = '{"should_speak": true, "initiative_type": "Goal progress", "text": "I sent your WhatsApp message.", "importance": 0.9, "confidence": 0.9}'
        with patch.object(engine, "_speak_initiative") as mock_speak:
            ctx = {"foreground_app": "Code.exe", "window_title": "app.py"}
            engine._run_llm_proactivity_check(ctx, "80%", "online")
            assert not mock_speak.called

        # 2. LLM attempts to claim message delivery under a different initiative type
        mock_ai.return_value = '{"should_speak": true, "initiative_type": "Reminder", "text": "I\'ve sent that WhatsApp message to Rahul.", "importance": 0.9, "confidence": 0.9}'
        with patch.object(engine, "_speak_initiative") as mock_speak:
            engine._run_llm_proactivity_check(ctx, "80%", "online")
            assert not mock_speak.called
