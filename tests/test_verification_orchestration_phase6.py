"""
Test Suite for Phase 6: Verification-Aware Orchestration.

Validates:
1. Successful deterministic command -> ACTION_VERIFIED / SUCCESS (can_proceed=True)
2. Execution success + verification failure -> ACTION_NEEDS_RETRY or ACTION_FAILED / VERIFICATION_FAILURE (can_proceed=False)
3. Transient failure + retry -> ACTION_NEEDS_RETRY / TRANSIENT_FAILURE (retry_allowed=True)
4. Permanent failure -> ACTION_FAILED / PERMANENT_FAILURE (can_proceed=False)
5. User-required state -> ACTION_NEEDS_USER / USER_REQUIRED (can_proceed=False)
6. Multi-step task where step 2 must not execute if step 1 verification fails
7. Task completion occurs only after required verification
8. Stale task ownership remains correct after failure (ownership released, no hijack).
"""

import pytest
from unittest.mock import MagicMock, patch

from core.goal import Goal, GoalStatus
from core.executive_agent import ExecutiveAgent
from core.orchestrator import (
    get_orchestrator,
    ActionVerificationStatus,
    RecoveryDecisionType,
    ActionResultEvaluation,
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
# Test 1: Successful Deterministic Command
# ---------------------------------------------------------------------------
def test_successful_deterministic_command_evaluation():
    orchestrator = get_orchestrator()
    action_result = {
        "success": True,
        "verified": True,
        "verification_status": "VERIFIED",
        "action": "open_app",
        "target": "chrome"
    }

    eval_res = orchestrator.evaluate_action_result(action_result)
    assert eval_res.status == ActionVerificationStatus.ACTION_VERIFIED
    assert eval_res.recovery_decision == RecoveryDecisionType.SUCCESS
    assert eval_res.can_proceed is True
    assert eval_res.retry_allowed is False


# ---------------------------------------------------------------------------
# Test 2: Execution Success + Verification Failure
# ---------------------------------------------------------------------------
def test_execution_success_with_verification_failure():
    orchestrator = get_orchestrator()
    # E.g. Spotify process started, but window / UI not ready for playback
    action_result = {
        "success": True,
        "verified": False,
        "verification_status": "WINDOW_NOT_READY",
        "action": "open_app",
        "target": "spotify"
    }

    eval_res = orchestrator.evaluate_action_result(action_result, retry_count=0, max_retries=2)
    assert eval_res.status == ActionVerificationStatus.ACTION_NEEDS_RETRY
    assert eval_res.recovery_decision == RecoveryDecisionType.VERIFICATION_FAILURE
    assert eval_res.can_proceed is False
    assert eval_res.retry_allowed is True

    # When retries exhausted:
    eval_exhausted = orchestrator.evaluate_action_result(action_result, retry_count=2, max_retries=2)
    assert eval_exhausted.status == ActionVerificationStatus.ACTION_FAILED
    assert eval_exhausted.recovery_decision == RecoveryDecisionType.VERIFICATION_FAILURE
    assert eval_exhausted.can_proceed is False
    assert eval_exhausted.retry_allowed is False


# ---------------------------------------------------------------------------
# Test 3: Transient Failure + Retry
# ---------------------------------------------------------------------------
def test_transient_failure_triggers_retry():
    orchestrator = get_orchestrator()
    action_result = {
        "success": False,
        "recoverable": True,
        "error_type": "TEMPORARY_NETWORK_ERROR",
        "failure_reason": "Connection dropped"
    }

    eval_res = orchestrator.evaluate_action_result(action_result, retry_count=0, max_retries=2)
    assert eval_res.status == ActionVerificationStatus.ACTION_NEEDS_RETRY
    assert eval_res.recovery_decision == RecoveryDecisionType.TRANSIENT_FAILURE
    assert eval_res.can_proceed is False
    assert eval_res.retry_allowed is True


# ---------------------------------------------------------------------------
# Test 4: Permanent Failure
# ---------------------------------------------------------------------------
def test_permanent_failure_blocks_execution():
    orchestrator = get_orchestrator()
    action_result = {
        "success": False,
        "recoverable": False,
        "error_type": "CAPABILITY_NOT_SUPPORTED",
        "failure_reason": "Action not supported on this OS"
    }

    eval_res = orchestrator.evaluate_action_result(action_result, retry_count=0, max_retries=2)
    assert eval_res.status == ActionVerificationStatus.ACTION_FAILED
    assert eval_res.recovery_decision == RecoveryDecisionType.PERMANENT_FAILURE
    assert eval_res.can_proceed is False
    assert eval_res.retry_allowed is False


# ---------------------------------------------------------------------------
# Test 5: User-Required State
# ---------------------------------------------------------------------------
def test_user_required_state_evaluation():
    orchestrator = get_orchestrator()
    action_result = {
        "success": False,
        "error_type": "AMBIGUOUS_CONTACT",
        "status": "WAITING_FOR_USER",
        "waiting_for": "contact_selection",
        "candidates": ["Rahul Work", "Rahul Personal"]
    }

    eval_res = orchestrator.evaluate_action_result(action_result)
    assert eval_res.status == ActionVerificationStatus.ACTION_NEEDS_USER
    assert eval_res.recovery_decision == RecoveryDecisionType.USER_REQUIRED
    assert eval_res.can_proceed is False
    assert eval_res.retry_allowed is False


# ---------------------------------------------------------------------------
# Test 6: Multi-Step Task: Step 2 Must NOT Execute If Step 1 Verification Fails
# ---------------------------------------------------------------------------
def test_multistep_task_step2_blocked_if_step1_verification_fails():
    orchestrator = get_orchestrator()
    
    # 2-step compound plan: [Step 1: open_app spotify, Step 2: spotify_play]
    step_1_result = {
        "action": "open_app",
        "target": "spotify",
        "success": True,
        "verified": False,
        "verification_status": "WINDOW_NOT_READY"
    }

    eval_step_1 = orchestrator.evaluate_action_result(step_1_result)
    assert eval_step_1.can_proceed is False

    # Simulate multi-step sequential runner checking evaluation
    executed_steps = []
    if eval_step_1.can_proceed:
        executed_steps.append("step_2_spotify_play")

    assert "step_2_spotify_play" not in executed_steps


# ---------------------------------------------------------------------------
# Test 7: Task Completion Occurs ONLY After Required Verification
# ---------------------------------------------------------------------------
def test_task_completion_only_after_verification():
    goal = Goal(goal_text="send whatsapp message to Alice")
    goal.execution_results.append({
        "action": "whatsapp_send",
        "success": True,
        "verified": False,
        "verification_status": "DELIVERY_UNVERIFIED"
    })
    goal.status = GoalStatus.COMPLETED

    # Authoritative result must be FAILED because verification did not pass!
    auth_res = goal.authoritative_result
    assert auth_res["status"] == "FAILED"
    assert auth_res["result"]["verified"] is False

    # Now verify with verified=True
    goal.execution_results[-1]["verified"] = True
    goal.execution_results[-1]["verification_status"] = "VERIFIED"
    auth_res_ok = goal.authoritative_result
    assert auth_res_ok["status"] == "SUCCEEDED"
    assert auth_res_ok["result"]["verified"] is True


# ---------------------------------------------------------------------------
# Test 8: Stale Task Ownership Remains Correct After Failure
# ---------------------------------------------------------------------------
def test_ownership_released_after_task_failure():
    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()

    with patch("threading.Thread"):
        agent = ExecutiveAgent()

    goal = Goal(goal_text="send message", status=GoalStatus.WAITING_FOR_USER)
    agent.goals[goal.goal_id] = goal

    pi = PendingInteraction(
        goal_id=goal.goal_id,
        original_request=goal.goal_text,
        question="Who to send to?",
        missing_slots=["contact"],
        status="WAITING_FOR_USER"
    )
    pim.register(pi)
    assert pim.get_active() is not None

    # Fail the goal
    agent._transition_goal_state(goal, GoalStatus.FAILED, reason="Verification failed")

    # Pending interaction must be released
    assert pim.get_active() is None

    # Subsequent input should NOT be captured by the failed task
    dec = orchestrator.process_turn("Open browser", source="VOICE")
    assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec.target_goal_id != goal.goal_id
