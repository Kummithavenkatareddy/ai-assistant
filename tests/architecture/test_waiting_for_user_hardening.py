"""
Tests for SAM Phase 13: WAITING-FOR-USER + Long-Running Task Continuity Hardening.
tests/architecture/test_waiting_for_user_hardening.py
"""

import time
import pytest

from agents.main_agent import MainAgent, MainAgentContext
from contracts.agents.intent import IntentType
from contracts.decision_routing import InteractionType
from contracts.task_state import CanonicalTaskState, TaskStateEnum
from core.deadline_manager import DeadlineManager, TaskHeartbeatTracker
from core.slot_types import SlotType, SlotValidator
from interaction.pending.pending_interaction import (
    PendingInteraction,
    PendingInteractionManager,
    QUESTION_TYPE_AMBIGUOUS_CONTACT,
)
from interaction.routing.layer1_router import Layer1IntentRouter
from interaction.routing.task_ownership import OwnershipDecision, TaskOwnershipResolver
from persistence.task_state_store import TaskStateStore


@pytest.fixture
def store(tmp_path):
    db_path = str(tmp_path / "test_waiting.db")
    return TaskStateStore(db_path=db_path)


@pytest.fixture
def pim():
    manager = PendingInteractionManager()
    manager.clear()
    return manager


def test_waiting_task_preserves_canonical_fields(store):
    """Requirement 2 & 3: WAITING_FOR_USER preserves structured schema, reason, checkpoint, and version."""
    task = CanonicalTaskState(
        task_id="task_wa_001",
        session_id="sess_1",
        goal="Send WhatsApp message to John",
        status=TaskStateEnum.RUNNING.value,
        task_version=10,
    )
    store.save_canonical_task(task)

    schema = {
        "task_id": "task_wa_001",
        "question": "Which John do you mean — John Smith or John Doe?",
        "input_type": "CONTACT_SELECTION",
        "required_slot": "recipient",
        "allowed_values": ["John Smith", "John Doe"],
    }

    ok, msg, parked = store.park_canonical_task_waiting_for_user(
        task_id="task_wa_001",
        question=schema["question"],
        reason="Ambiguous recipient contact",
        schema=schema,
    )

    assert ok is True
    assert parked.status == TaskStateEnum.WAITING_FOR_USER.value
    assert parked.pending_question == schema["question"]
    assert parked.waiting_reason == "Ambiguous recipient contact"
    assert parked.pending_input_schema == schema
    assert parked.resumable is True
    assert parked.waiting_since is not None
    assert parked.task_version == 11


def test_unrelated_conversation_while_waiting(store):
    """Requirement 6 & 17: Chitchat while waiting does NOT alter pending slot or fail task."""
    task = CanonicalTaskState(
        task_id="task_wa_002",
        session_id="sess_1",
        goal="Send WhatsApp message to John",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which John do you mean?",
        waiting_reason="Ambiguous contact",
        pending_input_schema={"input_type": "CONTACT_SELECTION", "allowed_values": ["John Smith", "John Doe"]},
    )
    store.save_canonical_task(task)

    agent = MainAgent(task_store=store)
    decision = agent.classify_sync(
        MainAgentContext(
            user_text="How are you?",
            session_id="sess_1",
            active_tasks=[{"task_id": "task_wa_002", "action": task.goal, "status": "WAITING_FOR_USER"}],
        )
    )
    assert decision.intent_type == IntentType.CHAT

    stored = store.get_canonical_task("task_wa_002")
    assert stored.status == TaskStateEnum.WAITING_FOR_USER.value
    assert stored.pending_user_input is None
    assert stored.variables.get("recipient") is None


def test_false_resume_prevented(store):
    """Requirement 28: Test for false resume — 'How is it going?' does not satisfy DATE slot."""
    task = CanonicalTaskState(
        task_id="task_bus_003",
        session_id="sess_1",
        goal="Search buses from Nellore to Bangalore",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="What date should I search?",
        pending_input_schema={"input_type": "DATE", "required_slot": "date"},
    )
    store.save_canonical_task(task)
    pi = PendingInteraction(
        goal_id=task.goal,
        task_id="task_bus_003",
        session_id="sess_1",
        question="What date should I search?",
        missing_slots=["date"],
        waiting_for="date",
        expected_input_types={"date": SlotType.DATE},
    )

    l1 = Layer1IntentRouter()
    d1 = l1.classify("How is it going?", session_id="sess_1")
    assert d1.interaction_type == InteractionType.CHAT
    stored1 = store.get_canonical_task("task_bus_003")
    assert stored1.status == TaskStateEnum.WAITING_FOR_USER.value
    assert stored1.variables.get("date") is None

    resolver = TaskOwnershipResolver()
    d2 = resolver.resolve_ownership("October 10", [pi], session_id="sess_1")
    assert d2.decision == OwnershipDecision.CONTINUE_TASK
    assert d2.target_task_id == "task_bus_003"
    assert "date" in d2.filled_slots


def test_user_answer_resumes_same_task(store):
    """Requirement 4 & 5: Valid answer updates task state, increments version, and enables resume."""
    task = CanonicalTaskState(
        task_id="task_wa_004",
        session_id="sess_1",
        goal="Send WhatsApp message to John",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        task_version=12,
        pending_question="Which John do you mean?",
        pending_input_schema={
            "input_type": "CONTACT_SELECTION",
            "required_slot": "recipient",
            "allowed_values": ["John Smith", "John Doe"],
        },
    )
    store.save_canonical_task(task)
    pi = PendingInteraction(
        goal_id=task.goal,
        task_id="task_wa_004",
        session_id="sess_1",
        question="Which John do you mean?",
        question_type=QUESTION_TYPE_AMBIGUOUS_CONTACT,
        missing_slots=["recipient"],
        candidates=["John Smith", "John Doe"],
    )

    own = TaskOwnershipResolver().resolve_ownership("John Smith", [pi], session_id="sess_1")
    assert own.decision == OwnershipDecision.CONTINUE_TASK
    assert own.target_task_id == "task_wa_004"

    ok, msg, resumed = store.resume_canonical_task_from_user(
        task_id="task_wa_004",
        user_input={"recipient": own.filled_slots.get("selected_contact", "John Smith")},
    )
    assert ok is True
    assert resumed.status == TaskStateEnum.RUNNING.value
    assert resumed.task_version == 13
    assert resumed.variables["recipient"] == "John Smith"
    assert resumed.pending_question is None
    assert resumed.waiting_since is None


def test_invalid_input_rejected_safely(store):
    """Requirement 10: Invalid input does NOT destroy the task or resume blindly."""
    task = CanonicalTaskState(
        task_id="task_bus_005",
        session_id="sess_1",
        goal="Search buses to Bangalore",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="What date should I use?",
        pending_input_schema={"input_type": "DATE", "required_slot": "date"},
    )
    store.save_canonical_task(task)
    pi = PendingInteraction(
        goal_id=task.goal,
        task_id="task_bus_005",
        session_id="sess_1",
        question="What date should I use?",
        missing_slots=["date"],
        waiting_for="date",
        expected_input_types={"date": SlotType.DATE},
    )

    own = TaskOwnershipResolver().resolve_ownership("Blue.", [pi], session_id="sess_1")
    assert own.decision == OwnershipDecision.NO_MATCH

    stored = store.get_canonical_task("task_bus_005")
    assert stored.status == TaskStateEnum.WAITING_FOR_USER.value


def test_explicit_resume_with_missing_slot_does_not_autofill(store):
    """Requirement 9: 'Continue.' while waiting with missing date slot does not autofill or resume."""
    task = CanonicalTaskState(
        task_id="task_wa_006",
        session_id="sess_1",
        goal="Search bus tickets",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which travel date should I use?",
        pending_input_schema={"input_type": "DATE", "required_slot": "date"},
    )
    store.save_canonical_task(task)
    pi = PendingInteraction(
        goal_id=task.goal,
        task_id="task_wa_006",
        session_id="sess_1",
        question="Which travel date should I use?",
        missing_slots=["date"],
        waiting_for="date",
        expected_input_types={"date": SlotType.DATE},
    )

    own = TaskOwnershipResolver().resolve_ownership("Continue.", [pi], session_id="sess_1")
    assert own.decision == OwnershipDecision.NO_MATCH
    assert own.filled_slots == {}

    stored = store.get_canonical_task("task_wa_006")
    assert stored.status == TaskStateEnum.WAITING_FOR_USER.value


def test_new_task_while_another_waits_preserves_waiting_task(store):
    """Requirement 7: Starting a new task does NOT cancel or corrupt the waiting task."""
    task = CanonicalTaskState(
        task_id="task_wa_007",
        session_id="sess_1",
        goal="Send WhatsApp message to John",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which John do you mean?",
    )
    store.save_canonical_task(task)

    agent = MainAgent(task_store=store)
    decision = agent.classify_sync(
        MainAgentContext(
            user_text="Open Spotify.",
            session_id="sess_1",
            active_tasks=[{"task_id": "task_wa_007", "action": task.goal, "status": "WAITING_FOR_USER"}],
        )
    )
    assert decision.intent_type == IntentType.ACTIONABLE_TASK

    stored = store.get_canonical_task("task_wa_007")
    assert stored.status == TaskStateEnum.WAITING_FOR_USER.value


def test_explicit_cancel_while_waiting(store):
    """Requirement 8: 'Cancel that' cancels the waiting task without harness execution."""
    task = CanonicalTaskState(
        task_id="task_wa_008",
        session_id="sess_1",
        goal="Send WhatsApp message to John",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which John do you mean?",
    )
    store.save_canonical_task(task)

    agent = MainAgent(task_store=store)
    decision = agent.classify_sync(
        MainAgentContext(
            user_text="Cancel that.",
            session_id="sess_1",
            active_tasks=[{"task_id": "task_wa_008", "action": task.goal, "status": "WAITING_FOR_USER"}],
        )
    )
    assert decision.intent_type == IntentType.TASK_CONTROL
    assert (decision.metadata or {}).get("control_action") == "CANCEL"
    assert decision.target_task_id == "task_wa_008"

    ok, msg, cancelled = store.transition_canonical_task(
        task_id="task_wa_008",
        to_state=TaskStateEnum.CANCELLED.value,
        from_state=TaskStateEnum.WAITING_FOR_USER.value,
        reason="User requested cancellation",
    )
    assert ok is True
    assert cancelled.status == TaskStateEnum.CANCELLED.value


def test_multi_waiting_task_arbitration(store):
    """Requirement 13 & 29: Disambiguate answer between multiple waiting tasks."""
    task_a = CanonicalTaskState(
        task_id="task_bus_date",
        session_id="sess_1",
        goal="Search buses from Nellore",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="What date should I search?",
        pending_input_schema={"input_type": "DATE", "required_slot": "date"},
    )
    task_b = CanonicalTaskState(
        task_id="task_wa_contact",
        session_id="sess_1",
        goal="Send WhatsApp message",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which contact?",
        pending_input_schema={"input_type": "CONTACT_SELECTION", "allowed_values": ["John Smith", "John Doe"]},
    )
    store.save_canonical_task(task_a)
    store.save_canonical_task(task_b)

    pi_a = PendingInteraction(
        goal_id=task_a.goal,
        task_id="task_bus_date",
        session_id="sess_1",
        question="What date should I search?",
        missing_slots=["date"],
        waiting_for="date",
        expected_input_types={"date": SlotType.DATE},
    )
    pi_b = PendingInteraction(
        goal_id=task_b.goal,
        task_id="task_wa_contact",
        session_id="sess_1",
        question="Which contact?",
        question_type=QUESTION_TYPE_AMBIGUOUS_CONTACT,
        missing_slots=["contact"],
        candidates=["John Smith", "John Doe"],
    )

    own = TaskOwnershipResolver().resolve_ownership("John Smith", [pi_a, pi_b], session_id="sess_1")
    assert own.decision == OwnershipDecision.CONTINUE_TASK
    assert own.target_task_id == "task_wa_contact"

    stored_a = store.get_canonical_task("task_bus_date")
    assert stored_a.status == TaskStateEnum.WAITING_FOR_USER.value
    assert stored_a.variables.get("date") is None


def test_slot_validators_and_partial_state_retention(store):
    """Requirement 11 & 12: Partial updates retain WAITING_FOR_USER until missing slots resolve."""
    task = CanonicalTaskState(
        task_id="task_travel_011",
        session_id="sess_1",
        goal="Search bus tickets",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="I need origin, destination and date.",
        pending_input_schema={
            "input_type": "MULTI_SLOT",
            "required_slots": ["origin", "destination", "date"],
        },
    )
    store.save_canonical_task(task)

    date_ok, normalized_date, _ = SlotValidator.validate_and_normalize("October 10", SlotType.DATE)
    assert date_ok is True
    assert normalized_date

    # Partial update preserves WAITING_FOR_USER
    store.modify_canonical_task(
        "task_travel_011",
        {"origin": "Nellore", "destination": "Bangalore"},
        reason="Partial travel slots captured",
    )
    stored = store.get_canonical_task("task_travel_011")
    assert stored.status == TaskStateEnum.WAITING_FOR_USER.value
    assert stored.variables["origin"] == "Nellore"
    assert stored.variables["destination"] == "Bangalore"

    ok, _, resumed = store.resume_canonical_task_from_user("task_travel_011", {"date": normalized_date})
    assert ok is True
    assert resumed.status == TaskStateEnum.RUNNING.value


def test_user_response_timeout_lifecycle_policy(store):
    """Requirement 14 & G6: UserResponseTimeout is decoupled from task execution deadline and inactivity."""
    now = time.time()
    dm = DeadlineManager()

    task = CanonicalTaskState(
        task_id="task_timeout_012",
        session_id="sess_1",
        goal="Payment authorization",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        waiting_since=now - 4000.0,
        created_at=now - 5000.0,
        task_deadline=now + 3600.0,
    )
    store.save_canonical_task(task)

    assert dm.is_user_response_expired(task, timeout_seconds=None, now=now) is False
    assert dm.check_waiting_lifecycle(task, timeout_seconds=None, now=now) == "ACTIVE"

    assert dm.is_user_response_expired(task, timeout_seconds=3600.0, now=now) is True
    assert dm.check_waiting_lifecycle(task, timeout_seconds=3600.0, now=now) == "EXPIRED"

    assert dm.check_waiting_lifecycle(task, timeout_seconds=7200.0, warn_threshold_seconds=1800.0, now=now) == "WAITING_TOO_LONG"

    ok, msg = dm.handle_user_response_timeout(task, store=store, reason="User response timeout reached")
    assert ok is True
    expired_task = store.get_canonical_task("task_timeout_012")
    assert expired_task.status == "EXPIRED"
    assert expired_task.waiting_reason == "User response timeout reached"


def test_pending_interaction_manager_multi_task_indexing(pim):
    """Requirement 13: Pending interactions are indexed by task_id and session_id."""
    int_a = PendingInteraction(
        interaction_id="int_a",
        goal_id="goal_alpha",
        session_id="sess_1",
        task_id="task_alpha",
        question="Select date",
        task_version=5,
    )
    int_b = PendingInteraction(
        interaction_id="int_b",
        goal_id="goal_beta",
        session_id="sess_1",
        task_id="task_beta",
        question="Select contact",
        task_version=8,
    )
    pim.register(int_a)
    pim.register(int_b)

    assert pim.get_by_task_id("task_alpha").question == "Select date"
    assert pim.get_by_task_id("task_beta").question == "Select contact"
    assert len(pim.get_all_active()) == 2

    pim.resolve("sess_1", task_id="task_alpha", user_response="October 10")
    assert pim.get_by_task_id("task_alpha") is None
    assert pim.get_by_task_id("task_beta") is not None
