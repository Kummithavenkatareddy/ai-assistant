"""
Test Suite for Phase 3: Authoritative Execution Routing in Central Orchestrator.

Validates:
1. "Open browser" -> DETERMINISTIC_COMMAND (delegate: SamHarness)
2. "Open Word" -> DETERMINISTIC_COMMAND (delegate: SamHarness)
3. "Open Spotify" -> DETERMINISTIC_COMMAND (delegate: SamHarness)
4. Spotify playback command ("Play songs on Spotify", "Play yeshanagula") -> APPLICATION_ACTION (delegate: TaskScheduler)
5. WhatsApp message ("Send Rahul a WhatsApp message") -> WORKFLOW (delegate: ExecutiveAgent)
6. Conversational question ("What is the capital of Japan?") -> CONVERSATION (delegate: ConversationManager)
7. Cancellation command ("Cancel", "Stop") -> TASK_CONTROL (delegate: PendingInteractionManager / SystemControl)
8. Pending WhatsApp task + unrelated deterministic command ("Open browser") -> routes to DETERMINISTIC_COMMAND without slot hijacking
9. Pending WhatsApp task + valid continuation ("Rahul") -> routes to WORKFLOW (CONTINUE_TASK)
10. Complex task ("Research quantum computing advances") -> COMPLEX_TASK (delegate: ExecutiveAgent)
11. Verification that exactly ONE routing decision and execution dispatch occurs (no duplicate execution).
"""

import pytest
from unittest.mock import MagicMock, patch

from core.orchestrator import get_orchestrator, OrchestrationDecisionType, ExecutionRoute
from core.pending_interaction import get_pending_interaction_manager, PendingInteraction
from core.unified_input_pipeline import UnifiedInputPipeline, get_unified_pipeline


@pytest.fixture(autouse=True)
def clean_state():
    """Cleans pending interactions and mocks speech/assistant to avoid TTS overhead."""
    pim = get_pending_interaction_manager()
    pim.clear()
    mock_assistant = MagicMock()
    mock_assistant.speech = MagicMock()
    with patch("services.assistant_manager.assistant", mock_assistant):
        yield
    pim.clear()


# ---------------------------------------------------------------------------
# Test 1: Open Browser -> DETERMINISTIC_COMMAND / SamHarness
# ---------------------------------------------------------------------------
def test_route_open_browser():
    orchestrator = get_orchestrator()
    dec = orchestrator.process_turn("Open browser", source="VOICE")

    assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
    assert dec.delegate == "SamHarness"
    assert dec.intent_type == "open_app"
    assert dec.deterministic_response == "Chrome opened."


# ---------------------------------------------------------------------------
# Test 2: Open Word -> DETERMINISTIC_COMMAND / SamHarness
# ---------------------------------------------------------------------------
def test_route_open_word():
    orchestrator = get_orchestrator()
    dec = orchestrator.process_turn("Open Word", source="VOICE")

    assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
    assert dec.delegate == "SamHarness"
    assert dec.intent_type == "open_app"
    assert dec.deterministic_response == "Word opened."


# ---------------------------------------------------------------------------
# Test 3: Open Spotify -> DETERMINISTIC_COMMAND / SamHarness
# ---------------------------------------------------------------------------
def test_route_open_spotify():
    orchestrator = get_orchestrator()
    dec = orchestrator.process_turn("Open Spotify", source="VOICE")

    assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
    assert dec.delegate == "SamHarness"
    assert dec.intent_type == "open_app"
    assert dec.deterministic_response == "Spotify opened."


# ---------------------------------------------------------------------------
# Test 4: Spotify Playback Command -> APPLICATION_ACTION / TaskScheduler
# ---------------------------------------------------------------------------
def test_route_spotify_playback():
    orchestrator = get_orchestrator()
    
    # 4a. Compound playback
    dec1 = orchestrator.process_turn("Play songs on Spotify", source="VOICE")
    assert dec1.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec1.execution_route == ExecutionRoute.APPLICATION_ACTION
    assert dec1.delegate == "TaskScheduler"
    assert dec1.intent_type in ("spotify_compound_play", "spotify_play")

    # 4b. Direct track query
    dec2 = orchestrator.process_turn("Play yeshanagula", source="VOICE")
    assert dec2.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec2.execution_route == ExecutionRoute.APPLICATION_ACTION
    assert dec2.delegate == "TaskScheduler"
    assert dec2.intent_type == "spotify_compound_play"


# ---------------------------------------------------------------------------
# Test 5: WhatsApp Message Workflow -> WORKFLOW / ExecutiveAgent
# ---------------------------------------------------------------------------
def test_route_whatsapp_workflow():
    orchestrator = get_orchestrator()
    dec = orchestrator.process_turn("Send Rahul a WhatsApp message saying hello", source="VOICE")

    assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec.execution_route == ExecutionRoute.WORKFLOW
    assert dec.delegate == "ExecutiveAgent"
    assert dec.intent_type == "whatsapp_send"
    assert len(dec.plan) > 0
    assert dec.plan[0]["contact"] == "Rahul"


# ---------------------------------------------------------------------------
# Test 6: Conversational Question -> CONVERSATION / ConversationManager
# ---------------------------------------------------------------------------
def test_route_conversational_question():
    orchestrator = get_orchestrator()
    dec = orchestrator.process_turn("What is the capital of Japan?", source="VOICE")

    assert dec.decision_type == OrchestrationDecisionType.CONVERSATION
    assert dec.execution_route == ExecutionRoute.CONVERSATION
    assert dec.delegate == "ConversationManager"
    assert dec.classification == "CHAT"


# ---------------------------------------------------------------------------
# Test 7: Task Cancellation -> TASK_CONTROL / SystemControl & PendingInteractionManager
# ---------------------------------------------------------------------------
def test_route_cancellation():
    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()

    # 7a. General stop without pending task
    dec1 = orchestrator.process_turn("Stop", source="VOICE")
    assert dec1.decision_type == OrchestrationDecisionType.INTERRUPT_TASK
    assert dec1.execution_route == ExecutionRoute.TASK_CONTROL
    assert dec1.delegate == "SystemControl"

    # 7b. Cancel with active pending task
    pi = PendingInteraction(
        goal_id="goal_cancel_test",
        original_request="send message",
        question="Who?",
        missing_slots=["contact"],
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    dec2 = orchestrator.process_turn("Cancel", source="VOICE")
    assert dec2.decision_type == OrchestrationDecisionType.CANCEL_TASK
    assert dec2.execution_route == ExecutionRoute.TASK_CONTROL
    assert dec2.delegate == "PendingInteractionManager"
    assert dec2.target_goal_id == "goal_cancel_test"


# ---------------------------------------------------------------------------
# Test 8: Pending Task + Unrelated Deterministic Command -> Non-Hijacking Route
# ---------------------------------------------------------------------------
def test_route_pending_task_plus_unrelated_command():
    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()

    pi = PendingInteraction(
        goal_id="goal_wa_route_test",
        original_request="send message",
        question="Who should I message?",
        missing_slots=["contact", "message"],
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    dec = orchestrator.process_turn("Open browser", source="VOICE")
    assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
    assert dec.delegate == "SamHarness"
    assert dec.target_goal_id != "goal_wa_route_test"
    assert "contact" not in dec.filled_slots

    # Pending interaction remains active
    assert pim.get_active() is not None
    assert pim.get_active().goal_id == "goal_wa_route_test"


# ---------------------------------------------------------------------------
# Test 9: Pending Task + Valid Continuation -> WORKFLOW (CONTINUE_TASK)
# ---------------------------------------------------------------------------
def test_route_pending_task_plus_continuation():
    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()

    pi = PendingInteraction(
        goal_id="goal_wa_cont_test",
        original_request="send message",
        question="Who should I message?",
        missing_slots=["contact", "message"],
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    dec = orchestrator.process_turn("Rahul", source="VOICE")
    assert dec.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert dec.execution_route == ExecutionRoute.WORKFLOW
    assert dec.delegate == "ExecutiveAgent"
    assert dec.target_goal_id == "goal_wa_cont_test"
    assert dec.filled_slots.get("contact") == "Rahul"


# ---------------------------------------------------------------------------
# Test 10: Complex Task / LLM Reasoned Goal -> COMPLEX_TASK / ExecutiveAgent
# ---------------------------------------------------------------------------
def test_route_complex_task():
    orchestrator = get_orchestrator()
    dec = orchestrator.process_turn("Research the latest quantum computing breakthroughs", source="VOICE")

    assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec.execution_route == ExecutionRoute.COMPLEX_TASK
    assert dec.delegate == "ExecutiveAgent"
    assert dec.classification == "COMPLEX"


# ---------------------------------------------------------------------------
# Test 11: Single Authoritative Dispatch (No Duplicate Routing or Execution)
# ---------------------------------------------------------------------------
def test_no_duplicate_routing_or_execution():
    pipeline = UnifiedInputPipeline()

    with patch.object(pipeline._scheduler, "create_task") as mock_scheduler_create, \
         patch("core.harness.harness.SamHarness.handle_open_app") as mock_harness_handle:
        
        mock_harness_handle.return_value = MagicMock(task_id="harness_task_1")
        
        # Submit deterministic command "Open Word"
        req_id = pipeline.submit("VOICE", "Open Word")
        
        # SamHarness handles it directly
        assert mock_harness_handle.call_count == 1
        # TaskScheduler create_task MUST NOT be called as a secondary duplicate!
        assert mock_scheduler_create.call_count == 0
