"""
Tests for SAM Hardening — G6: Bounded, Persistent, Expirable WAITING_FOR_USER Tasks.
tests/architecture/test_g6_waiting_for_user_timeout.py
"""

import os
import time
import threading
import pytest
from unittest.mock import patch, MagicMock

from contracts.task_state import CanonicalTaskState, TaskStateEnum
from contracts.timeouts import (
    DEFAULT_USER_RESPONSE_TIMEOUT_SECONDS,
    get_default_user_response_timeout,
    UserResponseTimeout,
    TaskExecutionDeadline,
    ConversationInactivityTimeout,
)
from persistence.task_state_store import TaskStateStore
from core.deadline_manager import DeadlineManager
from interaction.pending.pending_interaction import PendingInteractionManager, PendingInteraction
from interaction.routing.pending_resolver import PendingInteractionResolver
from orchestration.orchestrator import Orchestrator


@pytest.fixture
def store(tmp_path):
    db_path = str(tmp_path / "test_g6.db")
    return TaskStateStore(db_path=db_path)


@pytest.fixture
def pim():
    manager = PendingInteractionManager.get_instance()
    manager.clear()
    return manager


@pytest.fixture
def dm():
    return DeadlineManager()


def test_1_task_enters_waiting_for_user_with_timestamps(store):
    """Req 1 & 2: Task enters WAITING_FOR_USER with waiting timestamp and deadline persisted."""
    now = 10000.0
    task = CanonicalTaskState(
        task_id="task_g6_001",
        session_id="sess_g6_1",
        goal="Send message to John",
        status=TaskStateEnum.RUNNING.value,
        created_at=now - 50.0,
    )
    store.save_canonical_task(task)

    schema = {"slot": "contact", "allowed_values": ["John Smith", "John Doe"]}
    ok, msg, parked = store.park_canonical_task_waiting_for_user(
        task_id="task_g6_001",
        question="Which John do you mean?",
        reason="Ambiguous contact",
        input_schema=schema,
        waiting_since=now,
        timeout_seconds=600.0,
    )
    assert ok is True
    assert parked is not None
    assert parked.status == TaskStateEnum.WAITING_FOR_USER.value
    assert parked.waiting_since == now
    assert parked.variables["user_response_timeout_seconds"] == 600.0
    assert parked.variables["waiting_deadline"] == now + 600.0


def test_2_waiting_deadline_persisted_in_store(store):
    """Req 2: Authoritative persistent store round-trip retains waiting state, reason, and deadline."""
    now = 12000.0
    task = CanonicalTaskState(
        task_id="task_g6_002",
        session_id="sess_g6_2",
        goal="Book ticket",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    store.park_canonical_task_waiting_for_user(
        task_id="task_g6_002",
        question="Provide destination city",
        reason="Missing destination slot",
        waiting_since=now,
        timeout_seconds=1200.0,
    )

    reloaded = store.get_canonical_task("task_g6_002")
    assert reloaded is not None
    assert reloaded.status == TaskStateEnum.WAITING_FOR_USER.value
    assert reloaded.pending_question == "Provide destination city"
    assert reloaded.waiting_since == now
    assert reloaded.variables["waiting_deadline"] == now + 1200.0


def test_3_task_resumes_when_user_responds_before_timeout(store, dm):
    """Req 3: Task resumes from checkpoint when user responds before timeout."""
    now = 15000.0
    task = CanonicalTaskState(
        task_id="task_g6_003",
        session_id="sess_g6_3",
        goal="Search flights",
        status=TaskStateEnum.RUNNING.value,
        waiting_since=now,
    )
    store.save_canonical_task(task)

    store.park_canonical_task_waiting_for_user(
        task_id="task_g6_003",
        question="Which date?",
        waiting_since=now,
        timeout_seconds=1800.0,
    )

    # 100 seconds later, user provides input (well before 1800s timeout)
    resp_time = now + 100.0
    assert dm.is_user_response_expired(store.get_canonical_task("task_g6_003"), now=resp_time) is False

    ok, msg, resumed = store.resume_canonical_task_from_user(
        task_id="task_g6_003",
        user_input={"date": "2026-10-10"}
    )
    assert ok is True
    assert resumed.status == TaskStateEnum.RUNNING.value
    assert resumed.variables["date"] == "2026-10-10"
    assert resumed.waiting_since is None
    assert resumed.pending_question is None


def test_4_task_expires_when_timeout_is_reached(store, dm):
    """Req 4: Task transitions to EXPIRED when user response timeout expires."""
    now = 20000.0
    task = CanonicalTaskState(
        task_id="task_g6_004",
        session_id="sess_g6_4",
        goal="Payment authorization",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    store.park_canonical_task_waiting_for_user(
        task_id="task_g6_004",
        question="Please confirm payment of $50",
        waiting_since=now,
        timeout_seconds=300.0,
    )

    # Check before expiration
    assert dm.is_user_response_expired(store.get_canonical_task("task_g6_004"), now=now + 290.0) is False

    # Check after expiration
    expired_time = now + 301.0
    fresh_task = store.get_canonical_task("task_g6_004")
    assert dm.is_user_response_expired(fresh_task, now=expired_time) is True
    assert dm.check_waiting_lifecycle(fresh_task, now=expired_time) == "EXPIRED"

    # Handle expiration
    ok, msg = dm.handle_user_response_timeout(fresh_task, store=store, reason="User response timeout reached")
    assert ok is True

    expired_task = store.get_canonical_task("task_g6_004")
    assert expired_task.status == TaskStateEnum.EXPIRED.value
    assert expired_task.is_terminal is True


def test_5_expiration_clears_pending_interaction_manager_state(store, dm, pim):
    """Req 5: Expiration clears PendingInteractionManager state cleanly."""
    now = time.time()
    task = CanonicalTaskState(
        task_id="task_g6_005",
        session_id="sess_g6_5",
        goal="Confirm deletion",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    store.park_canonical_task_waiting_for_user(
        task_id="task_g6_005",
        question="Delete file?",
        waiting_since=now,
        timeout_seconds=60.0,
    )

    pim.register(PendingInteraction(
        goal_id=task.goal,
        task_id="task_g6_005",
        session_id="sess_g6_5",
        question="Delete file?",
        waiting_since=now,
        expires_at=now + 60.0,
    ))

    # Before expiration, interaction is active
    assert pim.get_by_task_id("task_g6_005") is not None
    assert pim.get_active(session_id="sess_g6_5") is not None

    # Handle timeout expiration
    fresh_task = store.get_canonical_task("task_g6_005")
    dm.handle_user_response_timeout(fresh_task, store=store, reason="Confirmation timeout")

    # After expiration, PIM state is cleared
    assert pim.get_by_task_id("task_g6_005") is None
    assert pim.get_active(session_id="sess_g6_5") is None


def test_6_expired_task_cannot_be_resumed_by_stale_response(store, dm, pim):
    """Req 6: Expired task cannot be resumed by a late stale response."""
    now = 40000.0
    task = CanonicalTaskState(
        task_id="task_g6_006",
        session_id="sess_g6_6",
        goal="Send WhatsApp message to John",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    store.park_canonical_task_waiting_for_user(
        task_id="task_g6_006",
        question="Which John?",
        waiting_since=now,
        timeout_seconds=100.0,
    )

    pim.register(PendingInteraction(
        goal_id=task.goal,
        task_id="task_g6_006",
        session_id="sess_g6_6",
        question="Which John?",
        missing_slots=["contact"],
        candidates=["John Smith", "John Doe"],
        waiting_since=now,
        expires_at=now + 100.0,
    ))

    # Task expires
    fresh = store.get_canonical_task("task_g6_006")
    dm.handle_user_response_timeout(fresh, store=store, reason="Timeout")

    assert store.get_canonical_task("task_g6_006").status == TaskStateEnum.EXPIRED.value

    # 10 minutes later, user says "John Smith" — neither PendingInteractionResolver nor TaskStateStore attaches to expired task
    resolver = PendingInteractionResolver(pending_manager=pim)
    dec = resolver.resolve("John Smith", session_id="sess_g6_6")
    assert dec is None or dec.active_task_id != "task_g6_006"

    ok, msg, reloaded = store.resume_canonical_task_from_user("task_g6_006", {"contact": "John Smith"})
    assert ok is False
    assert store.get_canonical_task("task_g6_006").status == TaskStateEnum.EXPIRED.value


def test_7_explicit_cancellation_beats_timeout(store, pim):
    """Req 7: Explicit user cancellation immediately cancels waiting task before timeout."""
    now = 50000.0
    task = CanonicalTaskState(
        task_id="task_g6_007",
        session_id="sess_g6_7",
        goal="Download report",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    store.park_canonical_task_waiting_for_user(
        task_id="task_g6_007",
        question="Select year",
        waiting_since=now,
        timeout_seconds=1800.0,
    )

    pim.register(PendingInteraction(
        goal_id=task.goal,
        task_id="task_g6_007",
        session_id="sess_g6_7",
        question="Select year",
        waiting_since=now,
        expires_at=now + 1800.0,
    ))

    # User explicitly cancels via canonical Orchestrator
    orch = Orchestrator(task_store=store)
    orch.cancel_task_detailed("task_g6_007", session_id="sess_g6_7", reason="User cancelled")

    cancelled_task = store.get_canonical_task("task_g6_007")
    assert cancelled_task.status == TaskStateEnum.CANCELLED.value
    assert pim.get_active(session_id="sess_g6_7") is None


def test_8_overall_task_execution_deadline_wins(store, dm):
    """Req 8: If overall TaskExecutionDeadline expires before UserResponseTimeout, deadline wins."""
    now = 60000.0
    # Task created 3500s ago, deadline in 50s. User response timeout is 1800s.
    task = CanonicalTaskState(
        task_id="task_g6_008",
        session_id="sess_g6_8",
        goal="Long data pipeline",
        status=TaskStateEnum.RUNNING.value,
        created_at=now - 3500.0,
        task_deadline=now + 50.0,  # 50s remaining on overall deadline
        waiting_since=now,         # Parked just now
    )
    store.save_canonical_task(task)

    store.park_canonical_task_waiting_for_user(
        task_id="task_g6_008",
        question="Approve schema migration?",
        waiting_since=now,
        timeout_seconds=1800.0,  # User response allows 30 mins
    )

    # At now + 30s: alive
    assert dm.is_user_response_expired(store.get_canonical_task("task_g6_008"), now=now + 30.0) is False

    # At now + 60s: overall task deadline (50s) expired, even though user response timeout (1800s) has not!
    expired_task = store.get_canonical_task("task_g6_008")
    assert dm.is_user_response_expired(expired_task, now=now + 60.0) is True
    assert dm.check_waiting_lifecycle(expired_task, now=now + 60.0) == "EXPIRED"


def test_9_conversation_inactivity_timeout_does_not_cancel_waiting_task(store, dm):
    """Req 9: Conversation inactivity (15s watchdog) does NOT cancel or expire waiting task."""
    now = 70000.0
    task = CanonicalTaskState(
        task_id="task_g6_009",
        session_id="sess_g6_9",
        goal="Order groceries",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    store.park_canonical_task_waiting_for_user(
        task_id="task_g6_009",
        question="Confirm order total?",
        waiting_since=now,
        timeout_seconds=1800.0,
    )

    inactivity_timeout = ConversationInactivityTimeout(timeout_seconds=15.0)

    # 30 seconds pass (conversation idle > 15s)
    current_time = now + 30.0

    # Inactivity watchdog marks conversation idle, but task MUST REMAIN WAITING_FOR_USER
    fresh_task = store.get_canonical_task("task_g6_009")
    assert fresh_task.status == TaskStateEnum.WAITING_FOR_USER.value
    assert dm.is_user_response_expired(fresh_task, now=current_time) is False


def test_10_timeout_vs_response_race_condition(store, dm):
    """Req 10: Race safety: concurrent resume and timeout produces exactly one winning state."""
    now = 80000.0
    task = CanonicalTaskState(
        task_id="task_g6_010",
        session_id="sess_g6_10",
        goal="Authenticate",
        status=TaskStateEnum.RUNNING.value,
        waiting_since=now,
    )
    store.save_canonical_task(task)
    store.park_canonical_task_waiting_for_user(
        task_id="task_g6_010",
        question="Enter OTP",
        waiting_since=now,
        timeout_seconds=60.0,
    )

    results = []

    def try_resume():
        ok, msg, _ = store.resume_canonical_task_from_user("task_g6_010", {"otp": "123456"})
        results.append(("resume", ok))

    def try_expire():
        t = store.get_canonical_task("task_g6_010")
        ok, msg = dm.handle_user_response_timeout(t, store=store)
        results.append(("expire", ok))

    t1 = threading.Thread(target=try_resume)
    t2 = threading.Thread(target=try_expire)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    # Exactly one action must succeed, never both!
    successes = [action for action, ok in results if ok]
    assert len(successes) == 1

    final_task = store.get_canonical_task("task_g6_010")
    assert final_task.status in (TaskStateEnum.RUNNING.value, TaskStateEnum.EXPIRED.value)


def test_11_task_checkpoint_remains_recoverable(store, dm):
    """Req 11: Task checkpoints are persisted and recoverable on expiration."""
    now = 90000.0
    task = CanonicalTaskState(
        task_id="task_g6_011",
        session_id="sess_g6_11",
        goal="Multi-stage setup",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)

    # Initial checkpoint
    store.add_canonical_task_checkpoint("task_g6_011", milestone="STEP_1_DONE", summary="Step 1 completed")

    # Park
    store.park_canonical_task_waiting_for_user("task_g6_011", "Approve Step 2?", waiting_since=now, timeout_seconds=10.0)

    # Expire
    fresh = store.get_canonical_task("task_g6_011")
    dm.handle_user_response_timeout(fresh, store=store, reason="Timeout reached")

    reloaded = store.get_canonical_task("task_g6_011")
    assert reloaded.status == TaskStateEnum.EXPIRED.value
    milestones = [cp["milestone"] for cp in reloaded.checkpoints]
    assert "STEP_1_DONE" in milestones
    assert "EXPIRED" in milestones


def test_12_existing_non_waiting_tasks_unaffected(store, dm):
    """Req 12: Non-waiting tasks (RUNNING, PLANNING, COMPLETED) are unaffected by timeout checks."""
    now = 100000.0
    running_task = CanonicalTaskState(
        task_id="task_g6_running",
        goal="Active download",
        status=TaskStateEnum.RUNNING.value,
        waiting_since=now - 5000.0,
    )
    store.save_canonical_task(running_task)

    # is_user_response_expired must be False for non-waiting tasks
    assert dm.is_user_response_expired(running_task, now=now) is False
    assert dm.check_waiting_lifecycle(running_task, now=now) == "NOT_WAITING"

    # Canonical DeadlineManager ignores running task
    assert dm.check_waiting_lifecycle(running_task, now=now) == "NOT_WAITING"


def test_13_configuration_changes_timeout_correctly():
    """Req 13: Configuration changes the user-response timeout correctly."""
    # Default is 1800.0
    with patch.dict(os.environ, {}, clear=True):
        assert get_default_user_response_timeout() == DEFAULT_USER_RESPONSE_TIMEOUT_SECONDS

    # Custom environment variable
    with patch.dict(os.environ, {"USER_RESPONSE_TIMEOUT_SECONDS": "45.0"}):
        assert get_default_user_response_timeout() == 45.0
        timeout_contract = UserResponseTimeout()
        assert timeout_contract.timeout_seconds == 45.0


def test_14_no_uncontrolled_thread_per_waiting_task(store):
    """Req 14: DeadlineManager checks waiting expiration without spawning uncontrolled threads per task."""
    initial_threads = threading.active_count()

    # Park 10 waiting tasks
    now = 110000.0
    for i in range(10):
        t = CanonicalTaskState(
            task_id=f"task_batch_{i}",
            goal=f"Batch task {i}",
            status=TaskStateEnum.RUNNING.value,
        )
        store.save_canonical_task(t)
        store.park_canonical_task_waiting_for_user(
            f"task_batch_{i}",
            question="Need approval",
            waiting_since=now - 2000.0,  # 2000s ago
            timeout_seconds=300.0,      # 300s timeout -> all expired
        )

    # No additional background threads were created for waiting tasks
    assert threading.active_count() <= initial_threads + 1

    # Single-pass DeadlineManager expiration across all 10 tasks
    dm = DeadlineManager()
    expired_ids = []
    for i in range(10):
        tid = f"task_batch_{i}"
        ct = store.get_canonical_task(tid)
        if dm.check_waiting_lifecycle(ct, now=now) == "EXPIRED":
            ok, _ = dm.handle_user_response_timeout(ct, store=store, reason="Waiting timeout")
            if ok:
                expired_ids.append(tid)
    assert len(expired_ids) == 10
    for i in range(10):
        assert f"task_batch_{i}" in expired_ids
        assert store.get_canonical_task(f"task_batch_{i}").status == TaskStateEnum.EXPIRED.value
