"""
Tests for SAM Phase 13: WAITING-FOR-USER + Long-Running Task Continuity Hardening.
tests/architecture/test_waiting_for_user_hardening.py
"""

import time
import pytest
from contracts.task_state import CanonicalTaskState, TaskStateEnum
from contracts.timeouts import UserResponseTimeout, TaskExecutionDeadline
from core.conversation_task_router import ConversationTaskRouter, RoutingClassification
from core.task_state_store import TaskStateStore
from core.pending_interaction import PendingInteractionManager, PendingInteraction
from core.deadline_manager import DeadlineManager, TaskHeartbeatTracker


@pytest.fixture
def store(tmp_path):
    db_path = str(tmp_path / "test_waiting.db")
    return TaskStateStore(db_path=db_path)


@pytest.fixture
def pim():
    manager = PendingInteractionManager()
    manager.clear()
    return manager


@pytest.fixture
def router(store):
    return ConversationTaskRouter(task_store=store)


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


def test_unrelated_conversation_while_waiting(store, router):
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

    decision = router.route_message("How are you?", session_id="sess_1")

    assert decision.decision == RoutingClassification.CONVERSATION.value
    assert decision.task_id is None

    # Verify task in store remains WAITING_FOR_USER untouched
    stored = store.get_canonical_task("task_wa_002")
    assert stored.status == TaskStateEnum.WAITING_FOR_USER.value
    assert stored.pending_user_input is None
    assert stored.variables.get("recipient") is None


def test_false_resume_prevented(store, router):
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

    # 1. Chitchat -> CONVERSATION
    d1 = router.route_message("How is it going?", session_id="sess_1")
    assert d1.decision == RoutingClassification.CONVERSATION.value
    stored1 = store.get_canonical_task("task_bus_003")
    assert stored1.status == TaskStateEnum.WAITING_FOR_USER.value
    assert stored1.variables.get("date") is None

    # 2. Valid date answer -> ANSWER_PENDING_INPUT
    d2 = router.route_message("October 10", session_id="sess_1")
    assert d2.decision == RoutingClassification.ANSWER_PENDING_INPUT.value
    assert d2.task_id == "task_bus_003"
    assert "date" in d2.slot_updates


def test_user_answer_resumes_same_task(store, router):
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

    decision = router.route_message("John Smith", session_id="sess_1")
    assert decision.decision == RoutingClassification.ANSWER_PENDING_INPUT.value
    assert decision.task_id == "task_wa_004"

    # Store processes resume
    ok, msg, resumed = store.resume_canonical_task_from_user(
        task_id="task_wa_004",
        user_input={"recipient": "John Smith"},
    )
    assert ok is True
    assert resumed.status == TaskStateEnum.RUNNING.value
    assert resumed.task_version == 13
    assert resumed.variables["recipient"] == "John Smith"
    assert resumed.pending_question is None
    assert resumed.waiting_since is None


def test_invalid_input_rejected_safely(store, router):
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

    decision = router.route_message("Blue.", session_id="sess_1")
    assert decision.decision == RoutingClassification.CLARIFICATION_REQUIRED.value
    assert decision.task_id == "task_bus_005"
    assert "didn't catch a valid answer" in decision.clarification_prompt

    # Task remains WAITING_FOR_USER
    stored = store.get_canonical_task("task_bus_005")
    assert stored.status == TaskStateEnum.WAITING_FOR_USER.value


def test_explicit_resume_with_missing_slot_explains_requirement(store, router):
    """Requirement 9: 'Continue' while waiting with missing slot explains what is needed."""
    task = CanonicalTaskState(
        task_id="task_wa_006",
        session_id="sess_1",
        goal="Send WhatsApp message",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which contact do you want to message?",
        pending_input_schema={"input_type": "CONTACT", "required_slot": "contact"},
    )
    store.save_canonical_task(task)

    decision = router.route_message("Continue.", session_id="sess_1")
    assert decision.decision == RoutingClassification.CLARIFICATION_REQUIRED.value
    assert decision.task_id == "task_wa_006"
    assert "Before I can continue" in decision.clarification_prompt
    assert "Which contact do you want to message?" in decision.clarification_prompt

    # Task is not blindly resumed
    stored = store.get_canonical_task("task_wa_006")
    assert stored.status == TaskStateEnum.WAITING_FOR_USER.value


def test_new_task_while_another_waits_preserves_waiting_task(store, router):
    """Requirement 7: Starting a new task does NOT cancel or corrupt the waiting task."""
    task = CanonicalTaskState(
        task_id="task_wa_007",
        session_id="sess_1",
        goal="Send WhatsApp message to John",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which John do you mean?",
    )
    store.save_canonical_task(task)

    decision = router.route_message("Open Spotify.", session_id="sess_1")
    assert decision.decision == RoutingClassification.NEW_TASK.value

    # Waiting task is preserved
    stored = store.get_canonical_task("task_wa_007")
    assert stored.status == TaskStateEnum.WAITING_FOR_USER.value


def test_explicit_cancel_while_waiting(store, router):
    """Requirement 8: 'Cancel that' cancels the waiting task without harness execution."""
    task = CanonicalTaskState(
        task_id="task_wa_008",
        session_id="sess_1",
        goal="Send WhatsApp message to John",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which John do you mean?",
    )
    store.save_canonical_task(task)

    decision = router.route_message("Cancel that.", session_id="sess_1")
    assert decision.decision == RoutingClassification.CANCEL_TASK.value
    assert decision.task_id == "task_wa_008"

    # Transition to CANCELLED in store
    ok, msg, cancelled = store.transition_canonical_task(
        task_id="task_wa_008",
        to_state=TaskStateEnum.CANCELLED.value,
        from_state=TaskStateEnum.WAITING_FOR_USER.value,
        reason="User requested cancellation",
    )
    assert ok is True
    assert cancelled.status == TaskStateEnum.CANCELLED.value


def test_multi_waiting_task_arbitration(store, router):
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

    # User answers contact
    decision = router.route_message("John Smith", session_id="sess_1")
    assert decision.decision == RoutingClassification.ANSWER_PENDING_INPUT.value
    assert decision.task_id == "task_wa_contact"

    # Task A remains waiting and unchanged
    stored_a = store.get_canonical_task("task_bus_date")
    assert stored_a.status == TaskStateEnum.WAITING_FOR_USER.value
    assert stored_a.variables.get("date") is None


def test_multi_slot_input_resolution(store, router):
    """Requirement 12: Resolve multiple slots in a single turn."""
    task = CanonicalTaskState(
        task_id="task_travel_010",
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

    decision = router.route_message("Nellore to Bangalore on October 10.", session_id="sess_1")
    assert decision.decision == RoutingClassification.ANSWER_PENDING_INPUT.value
    assert decision.task_id == "task_travel_010"
    assert decision.slot_updates["origin"] == "Nellore"
    assert decision.slot_updates["destination"] == "Bangalore"
    assert "date" in decision.slot_updates


def test_partial_slot_answer_retains_waiting_state(store, router):
    """Requirement 11: Partial answer updates variables, remains WAITING_FOR_USER, and asks for missing slot."""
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

    # User supplies only origin and destination
    d1 = router.route_message("Nellore to Bangalore.", session_id="sess_1")
    assert d1.decision == RoutingClassification.CLARIFICATION_REQUIRED.value
    assert d1.task_id == "task_travel_011"
    assert "What date should I use?" in d1.clarification_prompt

    # Task in store has updated variables and remains WAITING_FOR_USER
    stored = store.get_canonical_task("task_travel_011")
    assert stored.status == TaskStateEnum.WAITING_FOR_USER.value
    assert stored.variables["origin"] == "Nellore"
    assert stored.variables["destination"] == "Bangalore"

    # User then supplies date -> resumes same task!
    d2 = router.route_message("October 10", session_id="sess_1")
    assert d2.decision == RoutingClassification.ANSWER_PENDING_INPUT.value
    assert d2.task_id == "task_travel_011"


def test_user_response_timeout_lifecycle_policy(store):
    """Requirement 14 & G6: UserResponseTimeout is decoupled from task execution deadline and inactivity."""
    now = time.time()
    dm = DeadlineManager()

    task = CanonicalTaskState(
        task_id="task_timeout_012",
        session_id="sess_1",
        goal="Payment authorization",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        waiting_since=now - 4000.0,  # 4000s ago
        created_at=now - 5000.0,
        task_deadline=now + 3600.0,  # Execution deadline has 1h remaining
    )
    store.save_canonical_task(task)

    # 1. Default policy (timeout_seconds=None): Indefinite parking, not expired
    assert dm.is_user_response_expired(task, timeout_seconds=None, now=now) is False
    assert dm.check_waiting_lifecycle(task, timeout_seconds=None, now=now) == "ACTIVE"

    # 2. Configured policy: Exceeds timeout -> EXPIRED
    assert dm.is_user_response_expired(task, timeout_seconds=3600.0, now=now) is True
    assert dm.check_waiting_lifecycle(task, timeout_seconds=3600.0, now=now) == "EXPIRED"

    # 3. Warning threshold -> WAITING_TOO_LONG
    assert dm.check_waiting_lifecycle(task, timeout_seconds=7200.0, warn_threshold_seconds=1800.0, now=now) == "WAITING_TOO_LONG"

    # 4. Handle expiration cleanly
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

    # Resolving task_alpha leaves task_beta intact
    pim.resolve("sess_1", task_id="task_alpha", user_response="October 10")
    assert pim.get_by_task_id("task_alpha") is None
    assert pim.get_by_task_id("task_beta") is not None
