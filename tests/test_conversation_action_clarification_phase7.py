"""
Test Suite for Phase 7: Conversation, Action, and Clarification Orchestration.

Validates:
1. "Open browser" -> ACTION (NEW_TASK / DETERMINISTIC_COMMAND)
2. "What time is it?" -> CONVERSATION
3. "Tell me about Python decorators." -> CONVERSATION
4. "Send Rahul a message." -> ACTION (NEW_TASK / WORKFLOW)
5. "Send it." with active pending task -> CONTINUATION (CONTINUE_TASK)
6. "Cancel." -> TASK CONTROL (CANCEL_TASK)
7. "I don't know." without task -> CONVERSATION
8. Ambiguous action ("Send a message") -> CLARIFICATION (CLARIFICATION_REQUIRED)
9. Commands cannot accidentally become conversation when deterministic execution is available
10. Conversational queries cannot accidentally hijack active task slots.
"""

import pytest
from unittest.mock import MagicMock, patch

from core.orchestrator import (
    get_orchestrator,
    OrchestrationDecisionType,
    ExecutionRoute,
    ExecutionMode
)
from core.pending_interaction import get_pending_interaction_manager, PendingInteraction


@pytest.fixture(autouse=True)
def clean_state():
    """Cleans pending interactions and mocks speech/assistant."""
    pim = get_pending_interaction_manager()
    pim.clear()
    mock_assistant = MagicMock()
    mock_assistant.speech = MagicMock()
    with patch("services.assistant_manager.assistant", mock_assistant):
        yield
    pim.clear()


# ---------------------------------------------------------------------------
# Test 1: "Open browser" -> ACTION
# ---------------------------------------------------------------------------
def test_open_browser_is_action():
    orchestrator = get_orchestrator()
    dec = orchestrator.process_turn("Open browser", source="VOICE")

    assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec.classification == "ACTION"
    assert dec.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
    assert dec.execution_mode == ExecutionMode.DIRECT
    assert dec.delegate == "SamHarness"


# ---------------------------------------------------------------------------
# Test 2: "What time is it?" -> CONVERSATION
# ---------------------------------------------------------------------------
def test_what_time_is_it_is_conversation():
    orchestrator = get_orchestrator()
    dec = orchestrator.process_turn("What time is it?", source="VOICE")

    assert dec.decision_type == OrchestrationDecisionType.CONVERSATION
    assert dec.classification == "CHAT"
    assert dec.execution_route == ExecutionRoute.CONVERSATION
    assert dec.execution_mode == ExecutionMode.CONVERSATIONAL
    assert dec.delegate == "ConversationManager"


# ---------------------------------------------------------------------------
# Test 3: "Tell me about Python decorators." -> CONVERSATION
# ---------------------------------------------------------------------------
def test_tell_me_about_decorators_is_conversation():
    orchestrator = get_orchestrator()
    dec = orchestrator.process_turn("Tell me about Python decorators.", source="VOICE")

    assert dec.decision_type == OrchestrationDecisionType.CONVERSATION
    assert dec.classification == "CHAT"
    assert dec.execution_route == ExecutionRoute.CONVERSATION
    assert dec.delegate == "ConversationManager"


# ---------------------------------------------------------------------------
# Test 4: "Send Rahul a message." -> ACTION / WORKFLOW
# ---------------------------------------------------------------------------
def test_send_rahul_message_is_action_workflow():
    orchestrator = get_orchestrator()
    dec = orchestrator.process_turn("Send Rahul a message.", source="VOICE")

    assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec.classification == "ACTION"
    assert dec.execution_route == ExecutionRoute.WORKFLOW
    assert dec.execution_mode == ExecutionMode.PLANNED
    assert dec.delegate == "ExecutiveAgent"


# ---------------------------------------------------------------------------
# Test 5: "Send it." with active task -> CONTINUATION
# ---------------------------------------------------------------------------
def test_send_it_with_active_task_is_continuation():
    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()

    pi = PendingInteraction(
        goal_id="goal_wa_send_it_test",
        original_request="send message to Rahul",
        question="Should I send this message to Rahul?",
        missing_slots=["confirmation"],
        waiting_for="confirmation",
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    dec = orchestrator.process_turn("Send it.", source="VOICE")
    assert dec.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert dec.execution_route == ExecutionRoute.WORKFLOW
    assert dec.target_goal_id == "goal_wa_send_it_test"
    assert dec.filled_slots.get("confirmed") is True


# ---------------------------------------------------------------------------
# Test 6: "Cancel." -> TASK CONTROL
# ---------------------------------------------------------------------------
def test_cancel_is_task_control():
    orchestrator = get_orchestrator()
    dec = orchestrator.process_turn("Cancel.", source="VOICE")

    assert dec.decision_type in (OrchestrationDecisionType.CANCEL_TASK, OrchestrationDecisionType.INTERRUPT_TASK)
    assert dec.execution_route == ExecutionRoute.TASK_CONTROL
    assert dec.execution_mode == ExecutionMode.CONTROL


# ---------------------------------------------------------------------------
# Test 7: "I don't know." -> CONVERSATION (not treated as contact slot)
# ---------------------------------------------------------------------------
def test_i_dont_know_is_conversation_and_not_slot():
    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()

    pi = PendingInteraction(
        goal_id="goal_wa_idk_test",
        original_request="send message",
        question="Who would you like to message?",
        missing_slots=["contact"],
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    # 7a. Rejected as contact slot
    belongs, filled, reason = orchestrator.evaluate_task_ownership("I don't know.", pi)
    assert belongs is False
    assert "contact" not in filled

    # 7b. Evaluated as CONVERSATION
    dec = orchestrator.process_turn("I don't know.", source="VOICE")
    assert dec.decision_type == OrchestrationDecisionType.CONVERSATION
    assert dec.classification == "CHAT"
    assert dec.execution_route == ExecutionRoute.CONVERSATION


# ---------------------------------------------------------------------------
# Test 8: Ambiguous action ("Send a message") -> CLARIFICATION
# ---------------------------------------------------------------------------
def test_ambiguous_send_message_requires_clarification():
    orchestrator = get_orchestrator()
    dec = orchestrator.process_turn("Send a message", source="VOICE")

    assert dec.decision_type == OrchestrationDecisionType.CLARIFICATION_REQUIRED
    assert dec.execution_route == ExecutionRoute.CLARIFICATION_REQUIRED
    assert dec.delegate == "PendingInteractionManager"
    assert dec.deterministic_response == "Who would you like to message?"


# ---------------------------------------------------------------------------
# Test 9: Deterministic Commands Cannot Become Conversation
# ---------------------------------------------------------------------------
def test_commands_cannot_become_conversation():
    orchestrator = get_orchestrator()

    for cmd in ["Open browser", "Open Word", "Open Spotify", "Mute", "Volume up"]:
        dec = orchestrator.process_turn(cmd, source="VOICE")
        assert dec.classification == "ACTION"
        assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
        assert dec.execution_route != ExecutionRoute.CONVERSATION


# ---------------------------------------------------------------------------
# Test 10: Conversation Queries Cannot Hijack Pending Task Slots
# ---------------------------------------------------------------------------
def test_conversation_queries_do_not_hijack_pending_slots():
    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()

    pi = PendingInteraction(
        goal_id="goal_wa_chat_isolation_test",
        original_request="send message",
        question="Who would you like to message?",
        missing_slots=["contact"],
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    queries = [
        "What time is it?",
        "How are you doing today?",
        "Tell me a joke",
        "Explain quantum computing"
    ]

    for q in queries:
        dec = orchestrator.process_turn(q, source="VOICE")
        assert dec.decision_type == OrchestrationDecisionType.CONVERSATION
        assert dec.classification == "CHAT"
        assert dec.target_goal_id != "goal_wa_chat_isolation_test"
        assert "contact" not in dec.filled_slots

    # Active pending interaction remains intact
    assert pim.get_active() is not None
    assert pim.get_active().goal_id == "goal_wa_chat_isolation_test"
