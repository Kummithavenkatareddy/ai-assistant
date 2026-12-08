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
from interaction.pending.confirmation_manager import (
    ConfirmationManager,
    is_confirmation_token,
    CONFIRMATION_POSITIVE_TOKENS,
    CONFIRMATION_NEGATIVE_TOKENS,
    get_confirmation_manager,
)
from interaction.routing.pending_resolver import PendingInteractionResolver
from interaction.routing.task_ownership import TaskOwnershipResolver, OwnershipDecision
from persistence.task_state_store import TaskStateStore
from interaction.pending.pending_interaction import (
    PendingInteraction,
    PendingInteractionManager,
    QUESTION_TYPE_CONFIRMATION,
    get_pending_interaction_manager,
)
from capabilities.whatsapp.tools import WhatsAppSendMessageTool


# ==============================================================================
# 1. Group Resolution & Metadata Preservation
# ==============================================================================

def test_whatsapp_group_resolution_preserves_metadata():
    """
    Verifies canonical ToolCallingLayer + WhatsAppSendMessageTool returns authoritative group metadata
    (recipient_type='GROUP', is_group=True, display_name, group_jid, participant_count)
    when confirmation is required without invoking automation.send_message.
    """
    from execution.tools.registry import ToolRegistry
    from execution.tools.calling_layer import ToolCallingLayer
    from contracts.action_schema import ToolCallRequest

    mock_automation = MagicMock()
    tool = WhatsAppSendMessageTool(automation=mock_automation)
    reg = ToolRegistry()
    reg.register(tool)
    tcl = ToolCallingLayer(registry=reg)

    req = ToolCallRequest(
        tool_name="whatsapp.send_message",
        arguments={
            "contact_name": "GAAND CHAT... 📉",
            "display_name": "GAAND CHAT... 📉",
            "message": "dinner time",
            "recipient_type": "GROUP",
            "is_group": True,
            "group_jid": "1234567890-111@g.us",
            "participant_count": 14,
        },
        task_id="task_wa_group_meta",
        request_id="req_wa_group_meta",
    )

    result = tcl.execute(req)

    assert result.success is False
    assert result.error_type in ("CONFIRMATION_REQUIRED", "ConfirmationRequiredError")
    assert result.execution_status == "WAITING_FOR_CONFIRMATION"
    assert result.data["recipient_type"] == "GROUP"
    assert result.data["is_group"] is True
    assert result.data["contact_name"] == "GAAND CHAT... 📉"
    assert result.data["display_name"] == "GAAND CHAT... 📉"
    assert result.data["group_jid"] == "1234567890-111@g.us"
    assert result.data["participant_count"] == 14
    assert result.data.get("approval_id")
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

def test_generic_answer_slot_never_substitutes_for_confirmation():
    """
    Verifies that PendingInteractionResolver evaluates 'yes confirm' as a dedicated
    confirmation (confirmed=True, confirmation=True) and NEVER maps it to a generic
    answer slot when a pending interaction is waiting for confirmation.
    """
    pim = PendingInteractionManager()
    pi = PendingInteraction(
        interaction_id="pi_conf_123",
        goal_id="goal_conf_123",
        task_id="task_conf_123",
        session_id="test_session",
        action="whatsapp_send",
        question="GAAND CHAT... 📉 is a group chat — requires confirmation. Send it?",
        question_type=QUESTION_TYPE_CONFIRMATION,
        missing_slots=["confirmation"],
        waiting_for="confirmation",
    )
    pim.register(pi)

    resolver = PendingInteractionResolver(pending_manager=pim)
    decision = resolver.resolve("yes confirm", session_id="test_session")

    assert decision is not None
    assert decision.active_task_id == "task_conf_123"
    assert decision.metadata.get("confirmation_resolved") == "CONFIRMED"
    assert decision.metadata.get("confirmed") is True
    assert decision.metadata.get("confirmation") is True
    assert "answer" not in decision.metadata


def test_non_affirmative_text_does_not_populate_generic_answer_on_confirmation():
    """
    Verifies that arbitrary text does NOT populate confirmation=True or an 'answer'
    slot in TaskOwnershipResolver / PendingInteractionResolver when waiting for confirmation.
    """
    pim = PendingInteractionManager()
    pi = PendingInteraction(
        interaction_id="pi_conf_456",
        goal_id="goal_conf_456",
        task_id="task_conf_456",
        session_id="test_session",
        action="whatsapp_send",
        question="Do you want me to send it?",
        question_type=QUESTION_TYPE_CONFIRMATION,
        missing_slots=["confirmation"],
        waiting_for="confirmation",
    )
    pim.register(pi)

    resolver = PendingInteractionResolver(pending_manager=pim)
    dec = resolver.resolve("sounds weird", session_id="test_session")
    assert dec is None or (
        dec.metadata.get("confirmation_resolved") != "CONFIRMED"
        and "answer" not in (dec.metadata or {})
    )

    ownership = TaskOwnershipResolver().resolve_ownership("sounds weird", [pi], session_id="test_session")
    assert ownership.filled_slots.get("confirmed") is not True
    assert "answer" not in (ownership.filled_slots or {})


# ==============================================================================
# 4. Resumed Goal Preserves Group and Recipient Type
# ==============================================================================

def test_resume_goal_preserves_authoritative_group_parameters():
    """
    Verifies that PendingInteractionManager retains:
    - contact = 'GAAND CHAT... 📉'
    - recipient_type = 'GROUP'
    - is_group = True
    without falling back to CONTACT/False.
    """
    goal_id = "goal_whatsapp_group_test"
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
    loaded = pim.get_by_task_id(goal_id)
    assert loaded is not None
    assert loaded.known_entities["recipient_type"] == "GROUP"
    assert loaded.known_entities["is_group"] is True
    assert loaded.known_entities["contact"] == "GAAND CHAT... 📉"
    assert loaded.known_entities["display_name"] == "GAAND CHAT... 📉"
    pim.resolve(goal_id)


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
