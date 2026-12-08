"""
Regression tests for TaskStateStore execution ownership transfer.
Verifies foreign-key integrity, atomic BEGIN IMMEDIATE transitions, and failure resilience.
"""

import os
import tempfile
import pytest
from persistence.task_state_store import TaskStateStore


@pytest.fixture
def temp_store():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = os.path.join(tmpdir, "test_ownership.db")
        store = TaskStateStore(db_path=db_path)
        yield store


def test_transition_execution_owner_with_unregistered_task(temp_store: TaskStateStore):
    """
    Verifies that transition_execution_owner does not fail with FOREIGN KEY constraint error
    even if the task_id was not previously recorded in the tasks table.
    """
    unregistered_task_id = "goal_test_unregistered_12345"

    # Must succeed and not throw sqlite3.IntegrityError: FOREIGN KEY constraint failed
    success = temp_store.transition_execution_owner(
        task_id=unregistered_task_id,
        from_owner="FOREGROUND",
        to_owner="DETACHED_TAIL_CALLBACK"
    )
    assert success is True

    # Active owner should now be DETACHED_TAIL_CALLBACK
    owner = temp_store.get_execution_owner(unregistered_task_id)
    assert owner == "DETACHED_TAIL_CALLBACK"


def test_transition_execution_owner_lifecycle(temp_store: TaskStateStore):
    """
    Verifies full lifecycle of ownership transfer from FOREGROUND to DETACHED_TAIL_CALLBACK.
    """
    task_id = "task_norm_lifecycle_999"

    temp_store.record_task_created(task_id=task_id, action="whatsapp_send", status="RUNNING")

    # Initial handoff
    success = temp_store.transition_execution_owner(
        task_id=task_id,
        from_owner="FOREGROUND",
        to_owner="DETACHED_TAIL_CALLBACK"
    )
    assert success is True
    assert temp_store.get_execution_owner(task_id) == "DETACHED_TAIL_CALLBACK"

    # Terminal state transition by DETACHED_TAIL_CALLBACK must succeed
    won, status = temp_store.try_atomic_terminal_transition(
        task_id=task_id,
        target_status="COMPLETED",
        execution_owner="DETACHED_TAIL_CALLBACK"
    )
    assert won is True
    assert status == "COMPLETED"

    # Late transition by FOREGROUND must be rejected
    won2, status2 = temp_store.try_atomic_terminal_transition(
        task_id=task_id,
        target_status="FAILED",
        execution_owner="FOREGROUND"
    )
    assert won2 is False
    assert status2 == "COMPLETED"
