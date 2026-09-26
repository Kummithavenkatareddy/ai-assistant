"""
Phase 1 Test Suite: Central Orchestrator Boundary.

Proves:
1. Normal deterministic command ("Open Chrome", "Open Spotify") reaches SamHarness / FastRouter as NEW_TASK.
2. Normal conversational input ("Good morning", "Tell me a joke") produces a CONVERSATION decision.
3. Existing pending interaction receives a genuine follow-up (CONTINUE_TASK with filled slots).
4. The Orchestrator is the single authoritative decision point.
5. No duplicate execution occurs.
6. PendingInteraction is subordinate: unrelated commands do not hijack slots.
7. Interrupt / cancel words cleanly emit INTERRUPT_TASK or CANCEL_TASK.
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from core.orchestrator import (
    Orchestrator,
    OrchestrationDecisionType,
    OrchestrationDecision,
    get_orchestrator,
)
from core.pending_interaction import (
    PendingInteraction,
    get_pending_interaction_manager,
)
from core.unified_input_pipeline import (
    UnifiedInputPipeline,
    get_unified_pipeline,
)
from core.goal import Goal, GoalStatus
from core.executive_agent import ExecutiveAgent


@pytest.fixture(autouse=True)
def clean_state():
    """Ensure clean pending interaction state before each test."""
    pim = get_pending_interaction_manager()
    pim.clear()
    mock_assistant = MagicMock()
    mock_assistant.speech = MagicMock()
    with patch("services.assistant_manager.assistant", mock_assistant):
        yield
    pim.clear()


# ---------------------------------------------------------------------------
# Test 1: Deterministic command reaches SamHarness
# ---------------------------------------------------------------------------
def test_deterministic_command_reaches_harness():
    orchestrator = get_orchestrator()
    decision = orchestrator.process_turn("Open Chrome", source="VOICE")

    assert decision.decision_type == OrchestrationDecisionType.NEW_TASK
    assert decision.classification == "ACTION"
    assert decision.intent_type == "open_app"
    assert decision.deterministic_response == "Chrome opened."
    assert len(decision.plan) == 1
    assert decision.plan[0]["action"] == "open_app"
    assert decision.plan[0]["target"] == "chrome"


# ---------------------------------------------------------------------------
# Test 2: Conversational input reaches conversation decision
# ---------------------------------------------------------------------------
def test_conversational_input_reaches_conversation_decision():
    orchestrator = get_orchestrator()
    
    greetings = ["Hello Sam", "Good morning", "How are you doing?", "Tell me a joke"]
    for utterance in greetings:
        decision = orchestrator.process_turn(utterance, source="TEXT")
        assert decision.decision_type == OrchestrationDecisionType.CONVERSATION, f"Failed for {utterance}"
        assert decision.classification == "CHAT"


# ---------------------------------------------------------------------------
# Test 3: Existing pending interaction receives genuine follow-up
# ---------------------------------------------------------------------------
def test_pending_interaction_receives_genuine_followup():
    pim = get_pending_interaction_manager()
    pi = PendingInteraction(
        goal_id="goal_whatsapp_test",
        original_request="send a message to alice",
        question="What message would you like to send?",
        missing_slots=["message"],
        known_entities={"contact": "alice", "platform": "whatsapp"},
        status="WAITING_FOR_USER",
    )
    pim.register(pi)

    orchestrator = get_orchestrator()
    decision = orchestrator.process_turn("I will be late by 10 minutes", source="VOICE")

    assert decision.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert decision.target_goal_id == "goal_whatsapp_test"
    assert "message" in decision.filled_slots
    assert decision.filled_slots["message"] == "I will be late by 10 minutes"


# ---------------------------------------------------------------------------
# Test 4: Orchestrator is single decision point in UnifiedInputPipeline
# ---------------------------------------------------------------------------
def test_unified_pipeline_delegates_to_orchestrator():
    pipeline = get_unified_pipeline()
    orchestrator = get_orchestrator()

    with patch.object(orchestrator, "process_turn", wraps=orchestrator.process_turn) as mock_process:
        with patch.object(pipeline._scheduler, "create_task") as mock_create_task:
            mock_create_task.return_value = MagicMock(task_id="task_test_orch")
            req_id = pipeline.submit("TEXT", "Open Spotify and play songs.")

            assert mock_process.called
            call_args = mock_process.call_args[1]
            assert call_args["text"] == "Open Spotify and play songs."
            assert call_args["source"] == "TEXT"

            assert mock_create_task.called
            task_call = mock_create_task.call_args[1]
            assert task_call["command"] == "Open Spotify and play songs."


# ---------------------------------------------------------------------------
# Test 5: No duplicate execution occurs
# ---------------------------------------------------------------------------
def test_no_duplicate_execution_on_deterministic_command():
    pipeline = get_unified_pipeline()
    
    with patch.object(pipeline._scheduler, "create_task") as mock_create_task:
        mock_create_task.return_value = MagicMock(task_id="task_single_exec")
        req_id = pipeline.submit("TEXT", "Open Notepad")

        # Must be called exactly once
        assert mock_create_task.call_count == 1
        meta = mock_create_task.call_args[1]["metadata"]
        assert meta.get("deterministic_response") == "Notepad opened."
        assert meta.get("harness_managed") is True


# ---------------------------------------------------------------------------
# Test 6: Subordinate PendingInteraction - Unrelated command is NOT hijacked
# ---------------------------------------------------------------------------
def test_subordinate_pending_interaction_not_hijacked():
    pim = get_pending_interaction_manager()
    pi = PendingInteraction(
        goal_id="goal_wa_pending",
        original_request="send a message to john",
        question="What message would you like to send?",
        missing_slots=["message"],
        known_entities={"contact": "john", "platform": "whatsapp"},
        status="WAITING_FOR_USER",
    )
    pim.register(pi)

    orchestrator = get_orchestrator()
    # User says an unrelated command
    decision = orchestrator.process_turn("Open Spotify and play songs.", source="VOICE")

    # Orchestrator decides this is a NEW_TASK, not slot filling
    assert decision.decision_type == OrchestrationDecisionType.NEW_TASK
    assert decision.intent_type == "spotify_compound_play"
    assert "message" not in decision.filled_slots

    # Pending interaction remains intact for the user to answer later
    assert pim.get_active() is not None
    assert pim.get_active().goal_id == "goal_wa_pending"


# ---------------------------------------------------------------------------
# Test 7: Interrupt keywords produce INTERRUPT_TASK or CANCEL_TASK
# ---------------------------------------------------------------------------
def test_interrupt_keywords_produce_correct_decisions():
    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()

    # Without active task
    decision = orchestrator.process_turn("stop", source="VOICE")
    assert decision.decision_type == OrchestrationDecisionType.INTERRUPT_TASK

    # With active pending task
    pi = PendingInteraction(
        goal_id="goal_to_cancel",
        question="Which platform?",
        missing_slots=["platform"],
        status="WAITING_FOR_USER",
    )
    pim.register(pi)

    decision_cancel = orchestrator.process_turn("cancel", source="VOICE")
    assert decision_cancel.decision_type == OrchestrationDecisionType.CANCEL_TASK
    assert decision_cancel.target_goal_id == "goal_to_cancel"
