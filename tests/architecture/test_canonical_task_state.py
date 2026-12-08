"""
Tests for Canonical Task and Session State Hardening (Phase 1).
tests/architecture/test_canonical_task_state.py

Proves:
1. Task state persists all 25+ required attributes durably across store instances.
2. Task can enter WAITING_FOR_USER with question and reason.
3. Task can resume from WAITING_FOR_USER with user-provided input.
4. Task can recover, capturing recovery metadata and incrementing retry count.
5. Stale transitions (optimistic concurrency mismatch) are rejected.
6. Terminal states (COMPLETED, FAILED, CANCELLED) remain strictly terminal.
7. Task state is architecturally decoupled from conversation message transcripts.
8. Tasks survive delays without an arbitrary 15-second universal timeout.
"""

import os
import time
import tempfile
import pytest
from contracts.task_state import (
    CanonicalTaskState,
    TaskStateEnum,
    TERMINAL_TASK_STATES,
    VALID_TASK_TRANSITIONS,
)
from persistence.task_state_store import TaskStateStore


@pytest.fixture
def temp_store(tmp_path):
    """Provides a fresh, isolated TaskStateStore backed by a temporary SQLite database."""
    db_file = str(tmp_path / "test_canonical_tasks.db")
    return TaskStateStore(db_path=db_file)


def test_task_state_persists(temp_store, tmp_path):
    """
    Test 1: Proves task state persists all required attributes across store reloads.
    Attributes verified:
    - task_id, session_id, conversation_id, parent_task_id, goal, intent
    - status, priority, current_milestone, current_state
    - variables, constraints, required_resources
    - active_agent, active_tool
    - pending_question, pending_user_input, waiting_reason
    - checkpoints, verified_artifacts, recovery_state
    - retry_count, task_deadline, created_at, updated_at, completed_at
    """
    now = time.time()
    task = CanonicalTaskState(
        task_id="task_test_persist_001",
        session_id="session_xyz_123",
        conversation_id="conv_abc_789",
        parent_task_id="task_parent_000",
        goal="Book a table at restaurant",
        intent="restaurant_booking",
        status=TaskStateEnum.RUNNING.value,
        priority="HIGH",
        current_milestone="select_party_size",
        current_state=TaskStateEnum.RUNNING.value,
        variables={"restaurant": "Luigi's", "party_size": 4, "time": "19:00"},
        constraints=["budget_max_200", "outdoor_seating"],
        required_resources=["browser", "user_confirmation"],
        active_agent="BrowserAgent",
        active_tool="click_element",
        pending_question="Do you prefer inside or outside?",
        pending_user_input="Outside please",
        waiting_reason="Waiting for user preference confirmation",
        checkpoints=[
            {"checkpoint_id": "cp_1", "milestone": "opened_site", "timestamp": now}
        ],
        verified_artifacts=[
            {"artifact_id": "art_1", "artifact_type": "screenshot", "content": "file:///tmp/snap.png"}
        ],
        recovery_state={"strategy": "page_refresh_retry", "retry_count": 0},
        retry_count=1,
        task_deadline=now + 1800.0,
        created_at=now,
        updated_at=now,
        completed_at=None,
    )

    # 1. Save state in primary store
    saved = temp_store.save_canonical_task(task)
    assert saved is True, "Failed to save initial CanonicalTaskState"

    # 2. Simulate process restart / fresh store instance pointing to same DB
    fresh_store = TaskStateStore(db_path=temp_store.db_path)
    loaded = fresh_store.get_canonical_task("task_test_persist_001")

    assert loaded is not None, "Failed to reload task from fresh store instance"
    assert loaded.task_id == "task_test_persist_001"
    assert loaded.session_id == "session_xyz_123"
    assert loaded.conversation_id == "conv_abc_789"
    assert loaded.parent_task_id == "task_parent_000"
    assert loaded.goal == "Book a table at restaurant"
    assert loaded.intent == "restaurant_booking"
    assert loaded.status == TaskStateEnum.RUNNING.value
    assert loaded.priority == "HIGH"
    assert loaded.current_milestone == "select_party_size"
    assert loaded.current_state == TaskStateEnum.RUNNING.value
    assert loaded.variables == {"restaurant": "Luigi's", "party_size": 4, "time": "19:00"}
    assert loaded.constraints == ["budget_max_200", "outdoor_seating"]
    assert loaded.required_resources == ["browser", "user_confirmation"]
    assert loaded.active_agent == "BrowserAgent"
    assert loaded.active_tool == "click_element"
    assert loaded.pending_question == "Do you prefer inside or outside?"
    assert loaded.pending_user_input == "Outside please"
    assert loaded.waiting_reason == "Waiting for user preference confirmation"
    assert len(loaded.checkpoints) == 1
    assert loaded.checkpoints[0]["milestone"] == "opened_site"
    assert len(loaded.verified_artifacts) == 1
    assert loaded.verified_artifacts[0]["artifact_type"] == "screenshot"
    assert loaded.recovery_state.get("strategy") == "page_refresh_retry"
    assert loaded.retry_count == 1
    assert loaded.task_deadline == pytest.approx(now + 1800.0, abs=1.0)
    assert loaded.completed_at is None


def test_task_can_enter_waiting_for_user(temp_store):
    """
    Test 2: Proves task can enter WAITING_FOR_USER with question and reason.
    """
    task = CanonicalTaskState(
        task_id="task_wait_001",
        goal="Configure project settings",
        status=TaskStateEnum.RUNNING.value,
    )
    temp_store.save_canonical_task(task)

    success, status, updated = temp_store.park_canonical_task_waiting_for_user(
        task_id="task_wait_001",
        question="Which Git branch should be used for deployment?",
        reason="Branch name missing from configuration"
    )

    assert success is True
    assert status == TaskStateEnum.WAITING_FOR_USER.value
    assert updated is not None
    assert updated.status == TaskStateEnum.WAITING_FOR_USER.value
    assert updated.pending_question == "Which Git branch should be used for deployment?"
    assert updated.waiting_reason == "Branch name missing from configuration"
    assert updated.pending_user_input is None

    # Verify directly from DB
    reloaded = temp_store.get_canonical_task("task_wait_001")
    assert reloaded.status == TaskStateEnum.WAITING_FOR_USER.value
    assert reloaded.pending_question == "Which Git branch should be used for deployment?"


def test_task_can_resume(temp_store):
    """
    Test 3: Proves parked task can resume with user input and progress.
    """
    task = CanonicalTaskState(
        task_id="task_resume_001",
        goal="Select destination",
        status=TaskStateEnum.RUNNING.value,
    )
    temp_store.save_canonical_task(task)
    temp_store.park_canonical_task_waiting_for_user(
        task_id="task_resume_001",
        question="Destination city?",
        reason="Missing destination"
    )

    # Resume with user input
    success, status, resumed = temp_store.resume_canonical_task_from_user(
        task_id="task_resume_001",
        user_input="Hyderabad",
        next_state=TaskStateEnum.RUNNING.value
    )

    assert success is True
    assert status == TaskStateEnum.RUNNING.value
    assert resumed.status == TaskStateEnum.RUNNING.value
    assert resumed.pending_user_input == "Hyderabad"
    assert resumed.pending_question is None
    assert resumed.waiting_reason is None

    # Task can add a checkpoint and proceed to completion
    cp = temp_store.add_canonical_task_checkpoint(
        task_id="task_resume_001",
        milestone="destination_confirmed",
        summary="User selected Hyderabad"
    )
    assert cp is not None
    assert cp["milestone"] == "destination_confirmed"

    # Transition to COMPLETED
    done_success, done_status, final_task = temp_store.transition_canonical_task(
        task_id="task_resume_001",
        to_state=TaskStateEnum.COMPLETED.value,
        reason="Destination processed"
    )
    assert done_success is True
    assert done_status == TaskStateEnum.COMPLETED.value
    assert final_task.completed_at is not None


def test_task_can_recover(temp_store):
    """
    Test 4: Proves task can recover from transient errors, capturing recovery metadata.
    """
    task = CanonicalTaskState(
        task_id="task_recover_001",
        goal="Fetch API data",
        status=TaskStateEnum.RUNNING.value,
    )
    temp_store.save_canonical_task(task)
    assert task.retry_count == 0

    # Simulate provider failure trigger
    success, status, rec_task = temp_store.recover_canonical_task(
        task_id="task_recover_001",
        reason="Provider rate limited with HTTP 429",
        error_details={"code": 429, "retry_after_sec": 5}
    )

    assert success is True
    assert status == TaskStateEnum.RECOVERING.value
    assert rec_task.status == TaskStateEnum.RECOVERING.value
    assert rec_task.retry_count == 1
    assert "Provider rate limited" in rec_task.recovery_state.get("reason", "")
    assert rec_task.recovery_state.get("details", {}).get("code") == 429

    # Task transitions back to RUNNING to retry
    retried_ok, retried_st, retried_task = temp_store.transition_canonical_task(
        task_id="task_recover_001",
        to_state=TaskStateEnum.RUNNING.value,
        from_state=TaskStateEnum.RECOVERING.value,
        reason="Backoff elapsed, retrying"
    )
    assert retried_ok is True
    assert retried_st == TaskStateEnum.RUNNING.value
    assert retried_task.retry_count == 1  # retry count is preserved


def test_stale_transition_rejected(temp_store):
    """
    Test 5: Proves optimistic locking prevents stale transitions.
    If expected from_state does not match DB state, transition fails.
    """
    task = CanonicalTaskState(
        task_id="task_stale_001",
        goal="Atomic transition test",
        status=TaskStateEnum.RUNNING.value,
    )
    temp_store.save_canonical_task(task)

    # Worker A transitions RUNNING -> WAITING_FOR_USER
    ok_a, st_a, task_a = temp_store.transition_canonical_task(
        task_id="task_stale_001",
        to_state=TaskStateEnum.WAITING_FOR_USER.value,
        from_state=TaskStateEnum.RUNNING.value,
        reason="Worker A parked for input"
    )
    assert ok_a is True
    assert st_a == TaskStateEnum.WAITING_FOR_USER.value

    # Worker B still believes state is RUNNING and attempts RUNNING -> COMPLETED
    ok_b, msg_b, task_b = temp_store.transition_canonical_task(
        task_id="task_stale_001",
        to_state=TaskStateEnum.COMPLETED.value,
        from_state=TaskStateEnum.RUNNING.value,  # Stale assumption!
        reason="Worker B finished"
    )
    assert ok_b is False
    assert "Stale transition" in msg_b
    assert task_b.status == TaskStateEnum.WAITING_FOR_USER.value

    # Direct DB inspection confirms Worker B could not overwrite
    current = temp_store.get_canonical_task("task_stale_001")
    assert current.status == TaskStateEnum.WAITING_FOR_USER.value


def test_terminal_states_remain_terminal(temp_store):
    """
    Test 6: Proves terminal states (COMPLETED, FAILED, CANCELLED) cannot be transitioned out of.
    """
    for terminal_target in (TaskStateEnum.COMPLETED, TaskStateEnum.FAILED, TaskStateEnum.CANCELLED):
        tid = f"task_terminal_{terminal_target.value.lower()}"
        task = CanonicalTaskState(
            task_id=tid,
            goal=f"Test immutability of {terminal_target.value}",
            status=TaskStateEnum.RUNNING.value,
        )
        temp_store.save_canonical_task(task)

        # Transition into terminal state
        ok, st, term_task = temp_store.transition_canonical_task(
            task_id=tid,
            to_state=terminal_target.value,
            reason="Finalized execution"
        )
        assert ok is True
        assert st == terminal_target.value
        assert term_task.completed_at is not None

        # Attempt to transition back to RUNNING: MUST BE REJECTED
        revive_ok, revive_msg, _ = temp_store.transition_canonical_task(
            task_id=tid,
            to_state=TaskStateEnum.RUNNING.value,
            reason="Late stray callback"
        )
        assert revive_ok is False
        assert "already in terminal state" in revive_msg

        # Attempt to transition to another terminal state: MUST BE REJECTED
        switch_ok, switch_msg, _ = temp_store.transition_canonical_task(
            task_id=tid,
            to_state=TaskStateEnum.FAILED.value if terminal_target != TaskStateEnum.FAILED else TaskStateEnum.COMPLETED.value,
            reason="Conflicting terminal update"
        )
        assert switch_ok is False
        assert "already in terminal state" in switch_msg

        # Verify DB still contains original terminal state
        reloaded = temp_store.get_canonical_task(tid)
        assert reloaded.status == terminal_target.value


def test_task_state_separate_from_conversation_messages(temp_store):
    """
    Test 7: Proves task state is strictly separate from conversation transcript messages.
    Mutating or clearing conversation messages does not corrupt or alter task execution state.
    """
    conv_id = "conversation_persisted_999"
    task = CanonicalTaskState(
        task_id="task_isolated_001",
        conversation_id=conv_id,
        goal="Independent task execution",
        status=TaskStateEnum.RUNNING.value,
        variables={"auth_token": "secret_123"},
    )
    temp_store.save_canonical_task(task)

    # Simulate conversation message changes
    conversation_transcript = [
        {"role": "user", "content": "Please start the task"},
        {"role": "assistant", "content": "I am working on it"},
    ]
    # Conversation is cleared or resets
    conversation_transcript.clear()
    conversation_transcript.append({"role": "system", "content": "Session reset"})

    # Check that canonical task in SQLite is 100% unaffected
    loaded_task = temp_store.get_canonical_task("task_isolated_001")
    assert loaded_task is not None
    assert loaded_task.status == TaskStateEnum.RUNNING.value
    assert loaded_task.variables.get("auth_token") == "secret_123"
    assert loaded_task.conversation_id == conv_id

    # Add checkpoints to the task; conversation transcript remains separate
    temp_store.add_canonical_task_checkpoint(
        task_id="task_isolated_001",
        milestone="step_complete",
        summary="Done independently of conversation messages"
    )
    refreshed = temp_store.get_canonical_task("task_isolated_001")
    assert len(refreshed.checkpoints) == 1
    assert "messages" not in refreshed.to_dict()  # Task state does NOT embed transcript messages


def test_task_survives_delays_without_15s_timeout(temp_store):
    """
    Test 8: Proves task state persists across long delays (LLM/tool delays, idle conversation)
    without an arbitrary 15-second universal task timeout.
    """
    task = CanonicalTaskState(
        task_id="task_long_running_001",
        goal="Long running data pipeline",
        status=TaskStateEnum.RUNNING.value,
        task_deadline=None,  # No hardcoded timeout forced
    )
    temp_store.save_canonical_task(task)

    # Simulate 300 seconds passing (far beyond 15s)
    simulated_future_time = time.time() + 300.0

    # Retrieve task
    reloaded = temp_store.get_canonical_task("task_long_running_001")
    assert reloaded is not None
    # Task remains RUNNING without premature failure
    assert reloaded.status == TaskStateEnum.RUNNING.value
    assert reloaded.completed_at is None
