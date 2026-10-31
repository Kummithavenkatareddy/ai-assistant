"""
Regression Tests for WhatsApp Confirmation Integrity.
tests/workflows/test_whatsapp_confirmation_integrity.py

Verifies:
1. Group resolution preserves recipient_type='GROUP', is_group=True, display_name, and target identity.
2. Affirmative responses ("yes confirm", "yes", "confirm", "yeah go ahead") are normalized consistently.
3. Negative responses ("no", "cancel", "dont send") reject/cancel the confirmation cleanly.
4. Dedicated confirmation state cannot be substituted by generic answer slot.
5. TaskStateStore state transitions are strictly valid (CREATED -> RUNNING -> WAITING_FOR_USER -> RUNNING) without stale transition errors.
6. Resumed goal retains authoritative group parameters and resumes exactly once (idempotent consumption).
"""

import pytest
from unittest.mock import MagicMock, patch

from contracts.action_result import ExecutionStatus, VerificationStatus
from contracts.task_state import CanonicalTaskState, TaskStateEnum, VALID_TASK_TRANSITIONS
from core.confirmation_manager import (
    ConfirmationManager,
    is_confirmation_token,
    CONFIRMATION_POSITIVE_TOKENS,
    CONFIRMATION_NEGATIVE_TOKENS,
    get_confirmation_manager,
)
from core.conversation_task_router import (
    ConversationTaskRouter,
    RoutingClassification,
)
from core.executive_agent import ExecutiveAgent, Goal, GoalStatus
from core.task_state_store import TaskStateStore
from core.pending_interaction import PendingInteraction, get_pending_interaction_manager
from execution.adapters.whatsapp import WhatsAppSendMessageTool


# ==============================================================================
# 1. Group Resolution & Metadata Preservation
# ==============================================================================

def test_whatsapp_group_resolution_preserves_metadata():
    """
    Verifies WhatsAppSendMessageTool returns authoritative group metadata
    (recipient_type='GROUP', is_group=True, display_name) when confirmation is required.
    """
    mock_automation = MagicMock()
    tool = WhatsAppSendMessageTool(automation=mock_automation)

    params = {
        "contact_name": "GAAND CHAT... 📉",
        "message": "dinner time",
        "recipient_type": "GROUP",
        "is_group": True,
    }

    result = tool.execute(params)

    assert result.success is False
    assert result.error_type == "CONFIRMATION_REQUIRED"
    assert result.status == "WAITING_FOR_CONFIRMATION"
    assert result.data["recipient_type"] == "GROUP"
    assert result.data["is_group"] is True
    assert result.data["contact_name"] == "GAAND CHAT... 📉"
    assert result.data["display_name"] == "GAAND CHAT... 📉"
    # Ensure no real WhatsApp automation send was called
    mock_automation.send_message.assert_not_called()


# ==============================================================================
# 2. Affirmative Token Normalization
# ==============================================================================

@pytest.mark.parametrize("affirmative_phrase", [
    "yes confirm",
    "yeah confirm",
    "yes",
    "confirm",
    "yeah go ahead",
    "yes please confirm",
    "please confirm",
    "confirm it",
    "sure confirm",
    "yes send it",
    "proceed",
    "do it",
])
def test_affirmative_phrases_normalize_consistently(affirmative_phrase):
    """
    Verifies that compound and single-word affirmative responses all resolve
    consistently as CONFIRMED.
    """
    assert is_confirmation_token(affirmative_phrase) is True
    assert ConfirmationManager.is_confirmation_phrase(affirmative_phrase) == "CONFIRMED"


@pytest.mark.parametrize("negative_phrase", [
    "no",
    "cancel",
    "stop",
    "dont send",
    "cancel send",
    "abort",
    "never mind",
])
def test_negative_phrases_normalize_as_rejected(negative_phrase):
    """
    Verifies negative responses resolve consistently as REJECTED.
    """
    assert is_confirmation_token(negative_phrase) is True
    assert ConfirmationManager.is_confirmation_phrase(negative_phrase) == "REJECTED"


# ==============================================================================
# 3. Dedicated Confirmation State vs Generic Answer Slot
# ==============================================================================

def test_generic_answer_slot_never_substitutes_for_confirmation(tmp_path):
    """
    Verifies that ConversationTaskRouter evaluates 'yes confirm' as a dedicated
    confirmation (confirmed=True, confirmation=True) and NEVER maps it to a generic
    answer slot (answer='yes confirm') when a task is waiting for confirmation.
    """
    db_file = str(tmp_path / "test_conf_router.db")
    store = TaskStateStore(db_path=db_file)
    router = ConversationTaskRouter(task_store=store)

    task = CanonicalTaskState(
        task_id="task_conf_123",
        session_id="test_session",
        goal="send message to GAAND CHAT... 📉 on whatsapp saying that dinner time",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="GAAND CHAT... 📉 is a group chat — requires confirmation. Send it?",
        waiting_reason="Waiting for user confirmation",
        variables={"missing_slots": ["confirmation"]},
    )
    store.save_canonical_task(task)

    decision = router.route_message("yes confirm", session_id="test_session")

    assert decision.classification == RoutingClassification.ANSWER_PENDING_TASK.value
    assert decision.task_id == "task_conf_123"
    assert decision.slot_updates.get("confirmed") is True
    assert decision.slot_updates.get("confirmation") is True
    # CRITICAL: Generic 'answer' slot MUST NOT be populated
    assert "answer" not in decision.slot_updates


def test_non_affirmative_text_does_not_populate_generic_answer_on_confirmation(tmp_path):
    """
    Verifies that arbitrary text does NOT populate an 'answer' slot when task
    is waiting for confirmation.
    """
    db_file = str(tmp_path / "test_conf_router_2.db")
    store = TaskStateStore(db_path=db_file)
    router = ConversationTaskRouter(task_store=store)

    task = CanonicalTaskState(
        task_id="task_conf_456",
        session_id="test_session",
        goal="send message to group",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Do you want me to send it?",
        waiting_reason="Waiting for user confirmation",
        variables={"missing_slots": ["confirmation"]},
    )
    store.save_canonical_task(task)

    decision = router.route_message("sounds weird", session_id="test_session")

    assert "answer" not in (decision.slot_updates or {})


# ==============================================================================
# 4. Resumed Goal Preserves Group and Recipient Type
# ==============================================================================

def test_resume_goal_preserves_authoritative_group_parameters():
    """
    Verifies that ExecutiveAgent.resume_goal_with_clarification retains:
    - contact = 'GAAND CHAT... 📉'
    - recipient_type = 'GROUP'
    - is_group = True
    and marks confirmation in ConfirmationManager without falling back to CONTACT/False.
    """
    agent = ExecutiveAgent()
    goal_id = "goal_whatsapp_group_test"

    goal = Goal(
        goal_text="send message to gaand chat on whatsapp saying dinner time",
        plan=[{
            "action": "whatsapp_send",
            "contact": "GAAND CHAT... 📉",
            "contact_name": "GAAND CHAT... 📉",
            "display_name": "GAAND CHAT... 📉",
            "message": "dinner time",
            "recipient_type": "GROUP",
            "is_group": True,
        }],
        request_id="req_test_1",
        status="WAITING_FOR_USER",
    )
    goal.goal_id = goal_id
    goal.waiting_for = "confirmation"
    agent.goals[goal_id] = goal

    pim = get_pending_interaction_manager()
    pi = PendingInteraction(
        interaction_id="pi_whatsapp_group_test",
        goal_id=goal_id,
        task_id=goal_id,
        question="Confirmation required for GAAND CHAT... 📉",
        missing_slots=["confirmation"],
        known_entities={
            "contact": "GAAND CHAT... 📉",
            "contact_name": "GAAND CHAT... 📉",
            "display_name": "GAAND CHAT... 📉",
            "message": "dinner time",
            "recipient_type": "GROUP",
            "is_group": True,
        },
        action="whatsapp_send",
        workflow_type="whatsapp",
        question_type="CONFIRMATION",
    )
    pim.register(pi)

    # Resume with 'yes confirm'
    with patch.object(agent, "_start_goal_execution"):
        resumed = agent.resume_goal_with_clarification(
            goal_id=goal_id,
            filled_slots={"confirmed": True, "confirmation": True},
            follow_up_text="yes confirm",
        )

    assert resumed is True
    assert goal.status in (GoalStatus.RUNNING, "RUNNING")
    resumed_task = goal.task_queue[0]
    assert resumed_task["recipient_type"] == "GROUP"
    assert resumed_task["is_group"] is True
    assert resumed_task["contact"] == "GAAND CHAT... 📉"
    assert resumed_task["contact_name"] == "GAAND CHAT... 📉"
    assert resumed_task["display_name"] == "GAAND CHAT... 📉"
    assert resumed_task["confirmed"] is True
    assert "answer" not in resumed_task


# ==============================================================================
# 5. TaskStateStore Transition Invariants
# ==============================================================================

def test_task_state_store_legal_transitions_and_resumption():
    """
    Verifies that TaskStateStore supports CREATED -> WAITING_FOR_USER and
    resumption to RUNNING without stale transition errors.
    """
    assert TaskStateEnum.WAITING_FOR_USER.value in VALID_TASK_TRANSITIONS[TaskStateEnum.CREATED.value]

    store = TaskStateStore.get_instance()
    task_id = "test_task_state_sequence_1"

    # Step 1: Record task created
    store.record_task_created(
        task_id=task_id,
        action="whatsapp_send",
        status="QUEUED"
    )

    # Step 2: Park task waiting for user confirmation
    ok_park, msg_park, parked_state = store.park_canonical_task_waiting_for_user(
        task_id=task_id,
        question="Confirm send to GAAND CHAT... 📉?",
        reason="group_confirmation_required"
    )
    assert ok_park is True
    assert parked_state.status == TaskStateEnum.WAITING_FOR_USER.value

    # Step 3: Resume task with user confirmation
    ok_resume, msg_resume, resumed_state = store.resume_canonical_task_from_user(
        task_id=task_id,
        user_input={"confirmed": True}
    )
    assert ok_resume is True
    assert resumed_state.status == TaskStateEnum.RUNNING.value

    # Step 4: Atomic terminal transition to COMPLETED
    won, auth_st = store.try_atomic_terminal_transition(
        task_id=task_id,
        target_status=TaskStateEnum.COMPLETED.value,
        execution_owner="FOREGROUND",
        reason="execution_success"
    )
    assert won is True
    assert auth_st == TaskStateEnum.COMPLETED.value


# ==============================================================================
# 6. Exactly-Once Resumption & Confirmation Consumption
# ==============================================================================

def test_exactly_once_resumption_and_idempotence():
    """
    Verifies that once a goal is completed, subsequent duplicate confirmation
    events are ignored, and confirmed action permissions are consumed.
    """
    cm = get_confirmation_manager()
    goal_id = "goal_idempotent_send_1"

    approved_params = {
        "contact_name": "GAAND CHAT... 📉",
        "message": "dinner time",
        "recipient_type": "GROUP",
        "is_group": True,
    }

    # Register confirmation
    cm.mark_confirmed(goal_id, "whatsapp.send_message", approved_params)
    assert cm.is_action_confirmed(goal_id, "whatsapp.send_message", approved_params) is True

    # Consume confirmed action (simulating successful first send)
    consumed = cm.consume_confirmed(goal_id, "whatsapp.send_message")
    assert consumed is True

    # A second send check must return False
    assert cm.is_action_confirmed(goal_id, "whatsapp.send_message", approved_params) is False

    # ExecutiveAgent idempotency guard: Completed goal ignores duplicate resumption
    agent = ExecutiveAgent()
    goal = Goal(
        goal_text="send message to GAAND CHAT... 📉",
        plan=[],
        status=GoalStatus.COMPLETED,
    )
    goal.goal_id = goal_id
    agent.goals[goal_id] = goal

    resumed_again = agent.resume_goal_with_clarification(
        goal_id=goal_id,
        filled_slots={"confirmed": True},
        follow_up_text="yes confirm",
    )
    assert resumed_again is True
    assert goal.status == GoalStatus.COMPLETED
