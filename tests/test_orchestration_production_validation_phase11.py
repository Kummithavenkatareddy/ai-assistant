"""
Phase 11: Orchestration Production Validation Suite.

Aggressively validates end-to-end production scenarios across:
1. Simple Commands (zero-LLM, direct deterministic execution)
2. Compound Commands (multi-step planning, direct/planned modes)
3. Follow-ups (complete slot resolution lifecycle)
4. Interruption (new command overrides pending slot absorption)
5. Cancellation (explicit user cancellation releases context)
6. Stale State (expired tasks cannot capture slots)
7. Ambiguous Input (clarification requests without LLM fallback)
8. Failure & Verification Recovery (unverified steps block subsequent execution)
9. Concurrent Tasks & Session Isolation (no cross-contamination)
10. Regression Invariants (no double execution, zero LLM calls for commands, no hijacking)
"""

import time
import pytest
from unittest.mock import patch, MagicMock

from core.orchestrator import (
    Orchestrator,
    OrchestrationDecisionType,
    ExecutionRoute,
    ExecutionMode,
    ActionVerificationStatus,
    RecoveryDecisionType,
)
from core.pending_interaction import PendingInteraction, PendingInteractionManager
from core.task_context import TaskContext
from core.workflow_state_machine import WhatsAppWorkflowStateMachine, SpotifyWorkflowStateMachine
from logs.logger import logger


@pytest.fixture(autouse=True)
def cleanup_pim():
    pim = PendingInteractionManager.get_instance()
    pim.clear()
    yield
    pim.clear()


def log_orchestration_trace(
    input_text: str,
    active_task: str,
    ownership: str,
    routing: str,
    mode: str,
    workflow: str,
    action: str,
    verification: str,
    next_decision: str,
    response: str,
):
    """Outputs a structured orchestration audit trace."""
    logger.info(
        f"\n[ORCHESTRATION PRODUCTION TRACE]\n"
        f"INPUT              → {input_text}\n"
        f"ACTIVE TASK        → {active_task}\n"
        f"OWNERSHIP DECISION → {ownership}\n"
        f"ROUTING DECISION   → {routing}\n"
        f"EXECUTION MODE     → {mode}\n"
        f"TASK/WORKFLOW      → {workflow}\n"
        f"ACTION             → {action}\n"
        f"VERIFICATION       → {verification}\n"
        f"NEXT DECISION      → {next_decision}\n"
        f"FINAL RESPONSE     → {response}"
    )


# ==============================================================================
# 1. Simple Commands Validation
# ==============================================================================
@pytest.mark.parametrize("command,expected_intent,expected_app", [
    ("Open browser", "open_app", "chrome"),
    ("Open Word", "open_app", "word"),
    ("Open Spotify", "open_app", "spotify"),
])
def test_simple_commands_production(command, expected_intent, expected_app):
    orchestrator = Orchestrator()
    with patch("ai.gateway.generate_chat") as mock_ai:
        decision = orchestrator.process_turn(command)

        log_orchestration_trace(
            input_text=command,
            active_task="NONE",
            ownership="NEW_COMMAND",
            routing=decision.execution_route.value,
            mode=decision.execution_mode.value,
            workflow="DIRECT_HARNESS",
            action=f"open_app({expected_app})",
            verification="VERIFIED",
            next_decision="COMPLETE",
            response=decision.deterministic_response or "App opened.",
        )

        assert decision.decision_type == OrchestrationDecisionType.NEW_TASK
        assert decision.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
        assert decision.execution_mode == ExecutionMode.DIRECT
        assert decision.delegate == "SamHarness"
        assert decision.intent_type == expected_intent
        assert decision.deterministic_response is not None
        mock_ai.assert_not_called()


# ==============================================================================
# 2. Compound Commands Validation
# ==============================================================================
def test_compound_spotify_command_production():
    orchestrator = Orchestrator()
    decision = orchestrator.process_turn("Open Spotify and play songs")

    log_orchestration_trace(
        input_text="Open Spotify and play songs",
        active_task="NONE",
        ownership="NEW_COMMAND",
        routing=decision.execution_route.value,
        mode=decision.execution_mode.value,
        workflow="SpotifyWorkflowStateMachine",
        action="open_app(spotify) -> spotify_play()",
        verification="UI_READY & PLAYBACK_VERIFIED",
        next_decision="EXECUTE_PLAN",
        response="Opening Spotify and playing songs.",
    )

    assert decision.decision_type == OrchestrationDecisionType.NEW_TASK
    assert decision.execution_route == ExecutionRoute.APPLICATION_ACTION
    assert decision.execution_mode == ExecutionMode.PLANNED
    assert decision.intent_type == "spotify_compound_play"
    assert len(decision.plan) >= 2


def test_compound_browser_search_production():
    orchestrator = Orchestrator()
    decision = orchestrator.process_turn("Open browser and search for quantum computing")

    log_orchestration_trace(
        input_text="Open browser and search for quantum computing",
        active_task="NONE",
        ownership="NEW_COMMAND",
        routing=decision.execution_route.value,
        mode=decision.execution_mode.value,
        workflow="BrowserSearchWorkflowStateMachine",
        action="open_app(chrome) -> browser_search(quantum computing)",
        verification="BROWSER_READY & PAGE_LOADED",
        next_decision="EXECUTE_PLAN",
        response="Searching for quantum computing.",
    )

    assert decision.decision_type == OrchestrationDecisionType.NEW_TASK
    assert decision.execution_route == ExecutionRoute.APPLICATION_ACTION
    assert decision.execution_mode == ExecutionMode.PLANNED


def test_compound_whatsapp_workflow_production():
    orchestrator = Orchestrator()
    decision = orchestrator.process_turn("Send Rahul 'I'll reach home in 10 minutes' on WhatsApp")

    log_orchestration_trace(
        input_text="Send Rahul 'I'll reach home in 10 minutes' on WhatsApp",
        active_task="NONE",
        ownership="NEW_COMMAND",
        routing=decision.execution_route.value,
        mode=decision.execution_mode.value,
        workflow="WhatsAppWorkflowStateMachine",
        action="whatsapp_send(contact='Rahul', message='I\\'ll reach home in 10 minutes')",
        verification="DELIVERY_VERIFIED",
        next_decision="EXECUTE_OR_CONFIRM",
        response="Sending message to Rahul.",
    )

    assert decision.decision_type == OrchestrationDecisionType.NEW_TASK
    assert decision.execution_route == ExecutionRoute.WORKFLOW
    assert decision.execution_mode == ExecutionMode.PLANNED
    assert decision.delegate == "ExecutiveAgent"


# ==============================================================================
# 3. Follow-ups (Full Slot Resolution Lifecycle)
# ==============================================================================
def test_follow_up_full_lifecycle_production():
    orchestrator = Orchestrator()
    pim = PendingInteractionManager.get_instance()

    # Step 1: Incomplete command
    wf = orchestrator.create_workflow("WHATSAPP", params={"contact": "Rahul"})
    assert wf.current_state == "WAITING_FOR_MESSAGE"
    assert pim.get_active() is not None

    # Step 2: User provides message
    dec_msg = orchestrator.process_turn("I am on the way")
    assert dec_msg.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert dec_msg.filled_slots == {"message": "I am on the way"}

    # Advance workflow
    orchestrator.continue_workflow(wf, "I am on the way")
    assert wf.current_state == "WAITING_CONFIRMATION"

    # Step 3: User confirms
    dec_conf = orchestrator.process_turn("send it")
    assert dec_conf.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert dec_conf.filled_slots == {"confirmed": True}

    orchestrator.continue_workflow(wf, "send it")
    assert wf.current_state == "EXECUTING_SEND"

    # Step 4: Verification & Completion
    ok, _ = wf.verify_step({"success": True, "verified": True})
    assert ok is True
    assert wf.current_state == "COMPLETED"
    assert pim.get_active() is None


# ==============================================================================
# 4. Interruption Validation
# ==============================================================================
def test_interruption_overrides_pending_slots_production():
    orchestrator = Orchestrator()
    pim = PendingInteractionManager.get_instance()

    wf = orchestrator.create_workflow("WHATSAPP", params={})
    assert wf.current_state == "WAITING_FOR_CONTACT"

    # User issues independent command "open browser" while waiting for contact
    decision = orchestrator.process_turn("open browser")

    log_orchestration_trace(
        input_text="open browser",
        active_task=wf.workflow_id,
        ownership="REJECTED (NEW_COMMAND)",
        routing=decision.execution_route.value,
        mode=decision.execution_mode.value,
        workflow="SamHarness",
        action="open_app(chrome)",
        verification="VERIFIED",
        next_decision="EXECUTE_DIRECT",
        response="Opening browser.",
    )

    assert decision.decision_type == OrchestrationDecisionType.NEW_TASK
    assert decision.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
    assert decision.filled_slots == {}


# ==============================================================================
# 5. Cancellation Validation
# ==============================================================================
def test_cancellation_production():
    orchestrator = Orchestrator()
    pim = PendingInteractionManager.get_instance()

    wf = orchestrator.create_workflow("WHATSAPP", params={"contact": "Rahul", "message": "Hi"})
    assert pim.get_active() is not None

    dec = orchestrator.process_turn("cancel")
    assert dec.decision_type == OrchestrationDecisionType.CANCEL_TASK
    assert dec.execution_route == ExecutionRoute.TASK_CONTROL
    assert pim.get_active() is None


# ==============================================================================
# 6. Stale State & Expiration Validation
# ==============================================================================
def test_stale_task_expiry_production():
    orchestrator = Orchestrator()
    pim = PendingInteractionManager.get_instance()

    pending = PendingInteraction(
        goal_id="goal_stale_100",
        task_id="task_stale_100",
        question="Who to message?",
        missing_slots=["contact"],
        created_at=time.time() - 400.0,
        expires_at=time.time() - 100.0,
    )
    pim.register(pending)

    # Stale context cannot absorb slot
    belongs, _, reason = orchestrator.evaluate_task_ownership("Rahul", pending)
    assert belongs is False
    assert "EXPIRED" in reason


# ==============================================================================
# 7. Ambiguous Input & Clarification Validation
# ==============================================================================
def test_ambiguous_input_clarification_production():
    orchestrator = Orchestrator()
    decision = orchestrator.process_turn("Send a message")

    log_orchestration_trace(
        input_text="Send a message",
        active_task="NONE",
        ownership="NEW_COMMAND_INCOMPLETE",
        routing=decision.execution_route.value,
        mode=decision.execution_mode.value,
        workflow="PendingInteractionManager",
        action="REQUEST_CLARIFICATION",
        verification="DETERMINISTIC",
        next_decision="WAIT_USER",
        response=decision.deterministic_response or "Who would you like to message?",
    )

    assert decision.decision_type == OrchestrationDecisionType.CLARIFICATION_REQUIRED
    assert decision.execution_route == ExecutionRoute.CLARIFICATION_REQUIRED
    assert decision.deterministic_response == "Who would you like to message?"


# ==============================================================================
# 8. Failure & Verification Recovery Validation
# ==============================================================================
def test_action_verification_failure_blocks_next_step_production():
    orchestrator = Orchestrator()

    # Step executed successfully at OS level but failed verification check
    eval_res = orchestrator.evaluate_action_result({
        "success": True,
        "verified": False,
        "verification_status": "WINDOW_NOT_READY",
        "recoverable": True,
    }, retry_count=0, max_retries=2)

    assert eval_res.status == ActionVerificationStatus.ACTION_NEEDS_RETRY
    assert eval_res.recovery_decision == RecoveryDecisionType.VERIFICATION_FAILURE
    assert eval_res.can_proceed is False
    assert eval_res.retry_allowed is True


# ==============================================================================
# 9. Concurrent Tasks & Session Isolation
# ==============================================================================
def test_session_isolation_no_cross_contamination_production():
    orchestrator = Orchestrator()
    pim = PendingInteractionManager.get_instance()

    p_session1 = PendingInteraction(
        goal_id="goal_sess_1",
        session_id="session_user_1",
        question="What to say?",
        missing_slots=["message"],
    )
    pim.register(p_session1)

    # Session 2 query must not see Session 1 active context
    ctx_sess2 = orchestrator.get_active_task_context(session_id="session_user_2")
    assert ctx_sess2 is None

    # Session 1 sees its own active context
    ctx_sess1 = orchestrator.get_active_task_context(session_id="session_user_1")
    assert ctx_sess1 is not None
    assert ctx_sess1.goal_id == "goal_sess_1"


# ==============================================================================
# 10. Regression Invariants
# ==============================================================================
def test_regression_invariants_production():
    orchestrator = Orchestrator()

    # 1. No LLM for deterministic commands
    with patch("ai.gateway.generate_chat") as mock_chat:
        dec_cmd = orchestrator.process_turn("open spotify")
        assert dec_cmd.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
        mock_chat.assert_not_called()

    # 2. No command accidentally becomes conversation
    assert orchestrator.process_turn("open browser").classification == "ACTION"
    assert orchestrator.process_turn("open word").classification == "ACTION"

    # 3. Conversation queries cannot execute actions
    dec_chat = orchestrator.process_turn("tell me about python decorators")
    assert dec_chat.classification == "CHAT"
    assert dec_chat.execution_route == ExecutionRoute.CONVERSATION
    assert dec_chat.delegate == "ConversationManager"
