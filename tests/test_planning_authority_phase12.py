"""
Phase 12: Planning Authority and Workflow Contract Test Suite.

Proves the 12 core planning authority invariants:
1. Direct command does not invoke planner.
2. Planned task invokes planner/workflow.
3. Orchestrator does not execute workflow steps itself.
4. Workflow owns its internal transitions.
5. Executor only executes actions.
6. Verification controls whether workflow proceeds.
7. Failed verification prevents dependent step execution.
8. Workflow can request user input.
9. User input returns through Orchestrator ownership arbitration.
10. Cancellation terminates workflow.
11. Workflow completion releases task ownership.
12. LangGraph cannot bypass Orchestrator task ownership.
"""

import time
import pytest
from unittest.mock import patch, MagicMock

from core.orchestrator import (
    Orchestrator,
    OrchestrationDecisionType,
    ExecutionRoute,
    ExecutionMode,
)
from core.pending_interaction import PendingInteraction, PendingInteractionManager
from core.workflow_state_machine import (
    BaseWorkflowStateMachine,
    WhatsAppWorkflowStateMachine,
    SpotifyWorkflowStateMachine,
    BrowserSearchWorkflowStateMachine,
    WorkflowOutcomeStatus,
    InvalidWorkflowTransitionError,
)
from core.langgraph_workflow import LangGraphWhatsAppWorkflow


@pytest.fixture(autouse=True)
def cleanup_pim():
    pim = PendingInteractionManager.get_instance()
    pim.clear()
    yield
    pim.clear()


# ==============================================================================
# Invariant 1 & 2: Direct vs Planned Contract
# ==============================================================================
def test_1_direct_command_does_not_invoke_planner():
    """Direct commands (e.g. Open browser) execute via direct delegate with zero planner calls."""
    orchestrator = Orchestrator()
    with patch("core.executive_agent.ExecutiveAgent._plan_goal") as mock_planner, \
         patch("ai.gateway.generate_chat") as mock_ai:
        decision = orchestrator.process_turn("open browser")
        assert decision.execution_mode == ExecutionMode.DIRECT
        assert decision.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
        assert decision.delegate == "SamHarness"
        mock_planner.assert_not_called()
        mock_ai.assert_not_called()


def test_2_planned_task_invokes_planner_or_workflow():
    """Compound / multi-step commands trigger PLANNED execution mode."""
    orchestrator = Orchestrator()
    decision = orchestrator.process_turn("open spotify and play songs")
    assert decision.execution_mode == ExecutionMode.PLANNED
    assert decision.execution_route == ExecutionRoute.APPLICATION_ACTION
    assert len(decision.plan) >= 2


# ==============================================================================
# Invariant 3, 4, 5: Role Separation (Orchestrator vs Workflow vs Executor)
# ==============================================================================
def test_3_orchestrator_does_not_execute_workflow_steps_itself():
    """
    The Orchestrator decides what should execute and delegates to the workflow/executor.
    It does not execute low-level OS steps directly.
    """
    orchestrator = Orchestrator()
    wf = orchestrator.create_workflow("WHATSAPP", params={"contact": "Rahul", "message": "hello", "require_confirmation": False})

    # The workflow object provides the action payload for the executor to run
    next_action = wf.get_next_action()
    assert next_action == {
        "action": "whatsapp_send",
        "contact": "Rahul",
        "message": "hello",
        "platform": "whatsapp",
    }
    # Orchestrator did not execute OS action itself
    assert wf.current_state == "EXECUTING_SEND"


def test_4_workflow_owns_its_internal_transitions():
    """Workflow state machine validates and strictly controls its internal transitions."""
    wf = WhatsAppWorkflowStateMachine(contact="Rahul")
    assert wf.current_state == "WAITING_FOR_MESSAGE"

    # Illegal transition attempt directly to COMPLETED without send/verification
    with pytest.raises(InvalidWorkflowTransitionError):
        wf.transition_to("COMPLETED")

    # Valid step transition
    wf.process_input("Meeting at 3 PM")
    assert wf.current_state == "WAITING_CONFIRMATION"


def test_5_executor_only_executes_actions():
    """Action executor performs low-level actions and returns ActionResult without making routing decisions."""
    from automation.whatsapp_capability import WhatsAppCapability
    from automation.desktop_automation_router import AutomationAction, AutomationContext

    cap = WhatsAppCapability()
    # Execute unknown contact action
    action = AutomationAction(action_type="whatsapp_send", target="NonExistentContact9999", text="Hello")
    result = cap.execute(action, AutomationContext())

    # Result returns execution status; capability does not modify global routing
    assert result.success is False
    assert result.error_type == "UNKNOWN_CONTACT"


# ==============================================================================
# Invariant 6 & 7: Verification Contract
# ==============================================================================
def test_6_verification_controls_whether_workflow_proceeds():
    """Verification outcome determines state machine progression."""
    wf = WhatsAppWorkflowStateMachine(contact="Rahul", message="Hi", require_confirmation=False)
    assert wf.current_state == "EXECUTING_SEND"

    # Verified action -> Transitions to COMPLETED
    ok, _ = wf.verify_step({"success": True, "verified": True})
    assert ok is True
    assert wf.current_state == "COMPLETED"
    outcome = wf.get_outcome()
    assert outcome.status == WorkflowOutcomeStatus.SUCCESS


def test_7_failed_verification_prevents_dependent_step_execution():
    """Spotify workflow blocks track search/playback if window and UI readiness verification fails."""
    wf = SpotifyWorkflowStateMachine(query="Song X")
    wf.on_app_launched()
    assert wf.current_state == "VERIFYING_APP_READY"

    # Verification fails (e.g. process launched but UI not ready)
    ready = wf.verify_app_ready(window_ready=True, player_ready=False)
    assert ready is False
    assert wf.current_state == "FAILED"
    outcome = wf.get_outcome()
    assert outcome.status == WorkflowOutcomeStatus.VERIFICATION_FAILURE


# ==============================================================================
# Invariant 8 & 9: User Input & Ownership Arbitration Contract
# ==============================================================================
def test_8_workflow_can_request_user_input():
    """When slots are missing, workflow transitions to waiting state with prompt question."""
    orchestrator = Orchestrator()
    wf = orchestrator.create_workflow("WHATSAPP", params={})
    assert wf.current_state == "WAITING_FOR_CONTACT"
    assert wf.waiting_for == "contact"
    assert wf.prompt_question == "Who would you like to message?"

    outcome = wf.get_outcome()
    assert outcome.status == WorkflowOutcomeStatus.USER_REQUIRED


def test_9_user_input_returns_through_orchestrator_ownership_arbitration():
    """User continuation turn is evaluated by Orchestrator before being fed to workflow."""
    orchestrator = Orchestrator()
    pim = PendingInteractionManager.get_instance()

    wf = orchestrator.create_workflow("WHATSAPP", params={"contact": "Rahul"})
    assert wf.current_state == "WAITING_FOR_MESSAGE"
    assert pim.get_active() is not None

    # Turn passes through Orchestrator task ownership arbiter
    decision = orchestrator.process_turn("I will be there in 5 minutes")
    assert decision.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert decision.filled_slots == {"message": "I will be there in 5 minutes"}

    # Orchestrator feeds continuation to workflow
    res = orchestrator.continue_workflow(wf, "I will be there in 5 minutes")
    assert res["status"] == "CONTINUE"
    assert wf.current_state == "WAITING_CONFIRMATION"


# ==============================================================================
# Invariant 10 & 11: Cancellation & Completion Lifecycle
# ==============================================================================
def test_10_cancellation_terminates_workflow():
    """User cancellation terminates workflow and marks outcome as CANCELLED."""
    orchestrator = Orchestrator()
    pim = PendingInteractionManager.get_instance()

    wf = orchestrator.create_workflow("WHATSAPP", params={"contact": "Rahul", "message": "Hi"})
    assert pim.get_active() is not None

    orchestrator.cancel_workflow(wf)
    assert wf.current_state == "CANCELLED"
    assert pim.get_active() is None

    outcome = wf.get_outcome()
    assert outcome.status == WorkflowOutcomeStatus.CANCELLED


def test_11_workflow_completion_releases_task_ownership():
    """Completing a workflow immediately clears pending state and releases ownership."""
    orchestrator = Orchestrator()
    pim = PendingInteractionManager.get_instance()

    wf = orchestrator.create_workflow("WHATSAPP", params={"contact": "Rahul", "message": "Hi", "require_confirmation": False})
    wf.verify_step({"success": True, "verified": True})
    assert wf.current_state == "COMPLETED"
    assert pim.get_active() is None


# ==============================================================================
# Invariant 12: LangGraph Boundary
# ==============================================================================
def test_12_langgraph_cannot_bypass_orchestrator_task_ownership():
    """
    LangGraph operates strictly as an internal state graph within the delegated workflow.
    It does not own global routing or task ownership arbitration.
    """
    orchestrator = Orchestrator()
    pim = PendingInteractionManager.get_instance()

    lg_wf = orchestrator.create_workflow("WHATSAPP", params={}, use_langgraph=True)
    assert isinstance(lg_wf, LangGraphWhatsAppWorkflow)
    assert lg_wf.current_state == "WAITING_FOR_CONTACT"

    # Independent command "open word" is routed independently by Orchestrator
    # and does NOT get swallowed by LangGraph
    dec_cmd = orchestrator.process_turn("open word")
    assert dec_cmd.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec_cmd.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
    assert dec_cmd.filled_slots == {}
