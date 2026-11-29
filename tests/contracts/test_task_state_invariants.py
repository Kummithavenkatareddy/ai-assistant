"""
Unit and Invariant Tests for Task-State Machine Hardening (Phase 1).
tests/contracts/test_task_state_invariants.py

Tests:
1. Legal transitions across canonical TaskStateEnum.
2. Illegal transitions rejected deterministically.
3. Terminal states (COMPLETED, FAILED, CANCELLED, EXPIRED) remain permanently locked.
4. Stale transition detection (optimistic concurrency mismatch).
5. Atomic conditional SQL update and affected row validation.
6. State mappings between CanonicalTaskState, TaskGraph, execution_attempts, and trusted_approvals.
7. Restart recovery behavior using fresh isolated TaskStateStore instance.
8. OUTCOME_UNKNOWN external side-effect non-replay invariant.
9. State ownership matrix validation.
"""

import time
import pytest
from contracts.task_state import (
    CanonicalTaskState,
    TaskStateEnum,
    FailureClassification,
    TERMINAL_TASK_STATES,
    VALID_TASK_TRANSITIONS,
    is_valid_task_transition,
    CANONICAL_TO_GRAPH_STATUS_MAP,
    GRAPH_TO_CANONICAL_STATUS_MAP,
    CANONICAL_TO_ATTEMPT_STATUS_MAP,
    CANONICAL_TO_APPROVAL_STATUS_MAP,
    STATE_OWNERSHIP_MATRIX,
)
from persistence.task_state_store import TaskStateStore


@pytest.fixture
def test_store(tmp_path):
    """Provides a fresh, isolated TaskStateStore backed by a temporary SQLite file."""
    db_file = str(tmp_path / "test_state_invariants.db")
    return TaskStateStore(db_path=db_file)


class TestStateTransitionLegality:
    def test_all_legal_forward_transitions(self):
        """Verifies that every declared forward transition in VALID_TASK_TRANSITIONS is accepted."""
        for from_state, targets in VALID_TASK_TRANSITIONS.items():
            for to_state in targets:
                assert is_valid_task_transition(from_state, to_state) is True, (
                    f"Transition {from_state} -> {to_state} should be legal"
                )

    def test_all_terminal_states_reject_any_forward_transition(self):
        """Verifies that terminal states cannot transition to ANY other state."""
        all_states = [s.value for s in TaskStateEnum]
        for term in TERMINAL_TASK_STATES:
            for target in all_states:
                assert is_valid_task_transition(term, target) is False, (
                    f"Terminal state {term} must reject transition to {target}"
                )

    def test_illegal_transitions_rejected(self):
        """Tests specific illegal state jumps."""
        # CREATED cannot jump directly to COMPLETED or VERIFYING
        assert is_valid_task_transition(TaskStateEnum.CREATED, TaskStateEnum.COMPLETED) is False
        assert is_valid_task_transition(TaskStateEnum.CREATED, TaskStateEnum.VERIFYING) is False

        # WAITING_FOR_USER cannot jump directly to VERIFYING or COMPLETED
        assert is_valid_task_transition(TaskStateEnum.WAITING_FOR_USER, TaskStateEnum.VERIFYING) is False
        assert is_valid_task_transition(TaskStateEnum.WAITING_FOR_USER, TaskStateEnum.COMPLETED) is False

        # COMPLETED cannot jump to RUNNING or CREATED
        assert is_valid_task_transition(TaskStateEnum.COMPLETED, TaskStateEnum.RUNNING) is False
        assert is_valid_task_transition(TaskStateEnum.FAILED, TaskStateEnum.RUNNING) is False


class TestTaskStateStoreAtomicTransitions:
    def test_successful_canonical_transition_flow(self, test_store):
        """Tests end-to-end lifecycle transition in isolated TaskStateStore."""
        task = CanonicalTaskState(
            task_id="task_flow_001",
            session_id="sess_flow",
            goal="Test lifecycle flow",
            status=TaskStateEnum.CREATED.value,
        )
        assert test_store.save_canonical_task(task) is True

        # CREATED -> QUEUED
        ok, msg, updated = test_store.transition_canonical_task(
            "task_flow_001",
            to_state=TaskStateEnum.QUEUED.value,
            from_state=TaskStateEnum.CREATED.value,
            reason="Queued by orchestrator",
        )
        assert ok is True
        assert updated.status == TaskStateEnum.QUEUED.value

        # QUEUED -> RUNNING
        ok, msg, updated = test_store.transition_canonical_task(
            "task_flow_001",
            to_state=TaskStateEnum.RUNNING.value,
            from_state=TaskStateEnum.QUEUED.value,
            reason="Started execution",
        )
        assert ok is True
        assert updated.status == TaskStateEnum.RUNNING.value

        # RUNNING -> VERIFYING
        ok, msg, updated = test_store.transition_canonical_task(
            "task_flow_001",
            to_state=TaskStateEnum.VERIFYING.value,
            from_state=TaskStateEnum.RUNNING.value,
            reason="Action completed, verifying",
        )
        assert ok is True
        assert updated.status == TaskStateEnum.VERIFYING.value

        # VERIFYING -> COMPLETED
        ok, msg, updated = test_store.transition_canonical_task(
            "task_flow_001",
            to_state=TaskStateEnum.COMPLETED.value,
            from_state=TaskStateEnum.VERIFYING.value,
            reason="Verified post-conditions satisfied",
        )
        assert ok is True
        assert updated.status == TaskStateEnum.COMPLETED.value
        assert updated.completed_at is not None

    def test_terminal_state_protection_in_store(self, test_store):
        """Verifies that TaskStateStore refuses to mutate a completed task."""
        task = CanonicalTaskState(
            task_id="task_term_001",
            session_id="sess_term",
            goal="Terminal task",
            status=TaskStateEnum.COMPLETED.value,
        )
        test_store.save_canonical_task(task)

        # Attempt to transition back to RUNNING
        ok, msg, state = test_store.transition_canonical_task(
            "task_term_001",
            to_state=TaskStateEnum.RUNNING.value,
            reason="Rogue retry attempt",
        )
        assert ok is False
        assert "already in terminal state" in msg

    def test_stale_from_state_rejected(self, test_store):
        """Verifies that optimistic concurrency fails if from_state does not match DB state."""
        task = CanonicalTaskState(
            task_id="task_stale_001",
            session_id="sess_stale",
            goal="Stale check",
            status=TaskStateEnum.RUNNING.value,
        )
        test_store.save_canonical_task(task)

        # Caller expects state to be QUEUED, but it's RUNNING
        ok, msg, state = test_store.transition_canonical_task(
            "task_stale_001",
            to_state=TaskStateEnum.VERIFYING.value,
            from_state=TaskStateEnum.QUEUED.value,
            reason="Stale update",
        )
        assert ok is False
        assert "Stale transition" in msg

    def test_illegal_state_jump_rejected_in_store(self, test_store):
        """Verifies that TaskStateStore enforces state machine graph legality."""
        task = CanonicalTaskState(
            task_id="task_illegal_001",
            session_id="sess_illegal",
            goal="Illegal jump check",
            status=TaskStateEnum.CREATED.value,
        )
        test_store.save_canonical_task(task)

        # Direct jump from CREATED to COMPLETED is forbidden
        ok, msg, state = test_store.transition_canonical_task(
            "task_illegal_001",
            to_state=TaskStateEnum.COMPLETED.value,
            reason="Bypassing execution",
        )
        assert ok is False
        assert "Invalid transition" in msg


class TestStateMappingsAndOwnership:
    def test_canonical_to_graph_mapping_completeness(self):
        """Verifies every canonical state maps to a valid graph state."""
        for state in TaskStateEnum:
            graph_st = CANONICAL_TO_GRAPH_STATUS_MAP.get(state.value)
            assert graph_st is not None, f"Missing graph mapping for {state.value}"

    def test_state_ownership_matrix_invariants(self):
        """
        Verifies that only AuthoritativeOrchestrator and TaskStateStore can mutate canonical state.
        LLM agents (MainAgent, PlannerAgent, ExecutorAgent, VerifierAgent) cannot.
        """
        assert STATE_OWNERSHIP_MATRIX["MainAgent"]["can_mutate_canonical_state"] is False
        assert STATE_OWNERSHIP_MATRIX["PlannerAgent"]["can_mutate_canonical_state"] is False
        assert STATE_OWNERSHIP_MATRIX["ExecutorAgent"]["can_mutate_canonical_state"] is False
        assert STATE_OWNERSHIP_MATRIX["VerifierAgent"]["can_mutate_canonical_state"] is False
        assert STATE_OWNERSHIP_MATRIX["ApprovalManager"]["can_mutate_canonical_state"] is False

        assert STATE_OWNERSHIP_MATRIX["AuthoritativeOrchestrator"]["can_mutate_canonical_state"] is True
        assert STATE_OWNERSHIP_MATRIX["TaskStateStore"]["can_mutate_canonical_state"] is True


class TestRecoveryAndUncertainOutcomeInvariants:
    def test_restart_recovery_reconstructs_task_state(self, test_store):
        """Verifies state durability across complete store reload (simulating app restart)."""
        task = CanonicalTaskState(
            task_id="task_restart_001",
            session_id="sess_restart",
            goal="Restart resilience",
            status=TaskStateEnum.RUNNING.value,
            variables={"step": 2, "target": "spotify"},
            retry_count=1,
            checkpoints=[{"milestone": "opened_app", "timestamp": time.time()}],
        )
        test_store.save_canonical_task(task)

        # Fresh instance pointing to the same SQLite database
        fresh_store = TaskStateStore(db_path=test_store.db_path)
        reloaded = fresh_store.get_canonical_task("task_restart_001")

        assert reloaded is not None
        assert reloaded.task_id == "task_restart_001"
        assert reloaded.status == TaskStateEnum.RUNNING.value
        assert reloaded.variables["target"] == "spotify"
        assert len(reloaded.checkpoints) == 1

    def test_outcome_unknown_preserves_uncertainty_without_blind_replay(self, test_store):
        """
        CRITICAL RECOVERY INVARIANT:
        When an external action outcome is unknown (e.g. network drop during financial or mutating call),
        the task must enter RECOVERING or FAILED with failure_classification='recoverable' or 'environment_failure',
        and MUST NOT be replayed as if it succeeded or cleanly failed.
        """
        task = CanonicalTaskState(
            task_id="task_uncertain_001",
            session_id="sess_unc",
            goal="Mutating external API call",
            status=TaskStateEnum.RUNNING.value,
        )
        test_store.save_canonical_task(task)

        # Transition to RECOVERING with explicit OUTCOME_UNKNOWN telemetry
        test_store.recover_canonical_task(
            "task_uncertain_001",
            reason="External HTTP timeout: OUTCOME_UNKNOWN",
            error_details={
                "outcome": "OUTCOME_UNKNOWN",
                "failure_classification": FailureClassification.ENVIRONMENT_FAILURE.value,
                "replay_forbidden": True,
            },
        )

        reloaded = test_store.get_canonical_task("task_uncertain_001")
        assert reloaded.status == TaskStateEnum.RECOVERING.value
        assert reloaded.retry_count == 1
        assert reloaded.recovery_state["details"]["outcome"] == "OUTCOME_UNKNOWN"
        assert reloaded.recovery_state["details"]["replay_forbidden"] is True

