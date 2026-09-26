"""
Test Suite for Phase 5: Direct Execution vs Planned Execution.

Validates:
1. Direct open_app commands ("Open browser", "Open Word", "Open Spotify") -> DIRECT mode
2. Direct supported single-step commands ("Mute", "Volume up", "Open YouTube") -> DIRECT mode
3. WhatsApp workflow ("Send Rahul 'I'll reach home in 10 minutes' on WhatsApp") -> PLANNED mode
4. Spotify compound command ("Open Spotify and play songs") -> PLANNED mode
5. Browser compound command ("Open browser and search for quantum physics") -> PLANNED mode
6. Conversational query ("What is the capital of Japan?") -> CONVERSATIONAL mode
7. Cancellation command ("Cancel", "Stop") -> CONTROL mode
8. Pending task followed by direct command ("Open browser") -> routes as DIRECT without hijacking pending task slots.
"""

import pytest
from unittest.mock import MagicMock, patch

from core.orchestrator import get_orchestrator, OrchestrationDecisionType, ExecutionRoute, ExecutionMode
from core.pending_interaction import get_pending_interaction_manager, PendingInteraction
from core.unified_input_pipeline import UnifiedInputPipeline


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
# Test 1: Direct open_app Commands -> DIRECT Execution Mode
# ---------------------------------------------------------------------------
def test_direct_open_app_commands():
    orchestrator = get_orchestrator()

    for cmd, expected_resp in [("Open browser", "Chrome opened."), ("Open Word", "Word opened."), ("Open Spotify", "Spotify opened.")]:
        dec = orchestrator.process_turn(cmd, source="VOICE")
        assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
        assert dec.execution_mode == ExecutionMode.DIRECT
        assert dec.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
        assert dec.delegate == "SamHarness"
        assert dec.deterministic_response == expected_resp


# ---------------------------------------------------------------------------
# Test 2: Direct Single-Step System & Browser Commands -> DIRECT Execution Mode
# ---------------------------------------------------------------------------
def test_direct_supported_single_step_commands():
    orchestrator = get_orchestrator()

    # 2a. System action
    dec1 = orchestrator.process_turn("Mute", source="VOICE")
    assert dec1.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec1.execution_mode == ExecutionMode.DIRECT
    assert dec1.execution_route == ExecutionRoute.APPLICATION_ACTION
    assert dec1.intent_type == "system_action"

    # 2b. Direct website open
    dec2 = orchestrator.process_turn("Open YouTube", source="VOICE")
    assert dec2.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec2.execution_mode == ExecutionMode.DIRECT
    assert dec2.execution_route == ExecutionRoute.APPLICATION_ACTION
    assert dec2.intent_type == "browser_open"


# ---------------------------------------------------------------------------
# Test 3: WhatsApp Workflow -> PLANNED Execution Mode
# ---------------------------------------------------------------------------
def test_whatsapp_workflow_is_planned():
    orchestrator = get_orchestrator()
    dec = orchestrator.process_turn("Send Rahul 'I'll reach home in 10 minutes' on WhatsApp", source="VOICE")

    assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec.execution_mode == ExecutionMode.PLANNED
    assert dec.execution_route == ExecutionRoute.WORKFLOW
    assert dec.delegate == "ExecutiveAgent"
    assert dec.intent_type == "whatsapp_send"
    assert len(dec.plan) > 0


# ---------------------------------------------------------------------------
# Test 4: Spotify Compound Command -> PLANNED Execution Mode
# ---------------------------------------------------------------------------
def test_spotify_compound_command_is_planned():
    orchestrator = get_orchestrator()
    dec = orchestrator.process_turn("Open Spotify and play songs", source="VOICE")

    assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec.execution_mode == ExecutionMode.PLANNED
    assert dec.execution_route == ExecutionRoute.APPLICATION_ACTION
    assert dec.delegate == "TaskScheduler"
    assert dec.intent_type == "spotify_compound_play"
    assert len(dec.plan) >= 2


# ---------------------------------------------------------------------------
# Test 5: Browser Compound Command -> PLANNED Execution Mode
# ---------------------------------------------------------------------------
def test_browser_compound_command_is_planned():
    orchestrator = get_orchestrator()
    dec = orchestrator.process_turn("Open browser and search for quantum physics", source="VOICE")

    assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec.execution_mode == ExecutionMode.PLANNED
    assert dec.execution_route == ExecutionRoute.APPLICATION_ACTION
    assert dec.delegate == "TaskScheduler"
    assert dec.intent_type == "browser_compound_search"
    assert len(dec.plan) == 2


# ---------------------------------------------------------------------------
# Test 6: Conversational Query -> CONVERSATIONAL Execution Mode
# ---------------------------------------------------------------------------
def test_conversation_is_conversational_mode():
    orchestrator = get_orchestrator()
    dec = orchestrator.process_turn("What is the capital of Japan?", source="VOICE")

    assert dec.decision_type == OrchestrationDecisionType.CONVERSATION
    assert dec.execution_mode == ExecutionMode.CONVERSATIONAL
    assert dec.execution_route == ExecutionRoute.CONVERSATION
    assert dec.delegate == "ConversationManager"


# ---------------------------------------------------------------------------
# Test 7: Cancellation -> CONTROL Execution Mode
# ---------------------------------------------------------------------------
def test_cancellation_is_control_mode():
    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()

    pi = PendingInteraction(
        goal_id="goal_control_mode_test",
        original_request="send message",
        question="Who?",
        missing_slots=["contact"],
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    dec = orchestrator.process_turn("Cancel", source="VOICE")
    assert dec.decision_type == OrchestrationDecisionType.CANCEL_TASK
    assert dec.execution_mode == ExecutionMode.CONTROL
    assert dec.execution_route == ExecutionRoute.TASK_CONTROL


# ---------------------------------------------------------------------------
# Test 8: Pending Task Followed by Direct Command -> DIRECT Mode without Slot Hijacking
# ---------------------------------------------------------------------------
def test_pending_task_followed_by_direct_command():
    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()

    pi = PendingInteraction(
        goal_id="goal_direct_during_wait_test",
        original_request="send WhatsApp message",
        question="Who would you like to message?",
        missing_slots=["contact", "message"],
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    dec = orchestrator.process_turn("Open browser", source="VOICE")
    assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec.execution_mode == ExecutionMode.DIRECT
    assert dec.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
    assert dec.target_goal_id != "goal_direct_during_wait_test"
    assert "contact" not in dec.filled_slots

    # Pending interaction remains safely in background
    assert pim.get_active() is not None
    assert pim.get_active().goal_id == "goal_direct_during_wait_test"
