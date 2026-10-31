"""
Regression Test Suite for WhatsApp Confirmation Resumption Bug Fix
===================================================================

Verifies:
1. Correct recipient and message survive a 'yes' confirmation across checkpoints.
2. contact='harshith' never becomes contact='yes'.
3. A confirmed action does not prompt for confirmation again with unchanged parameters.
4. 'no' cancels the action and sends nothing.
5. 'cancel' cancels or aborts the pending action safely.
6. A changed recipient or message requires fresh confirmation.
7. A confirmation answer cannot satisfy a recipient-selection or unrelated missing slot.
8. Invalid recipient values such as 'yes' are rejected before tool invocation.
9. Duplicate delivery of the same confirmation does not cause duplicate sends.
10. Existing WhatsApp confirmation, contact resolution, task routing, and PermissionManager
    safety tests continue to pass.
"""

import time
import uuid
import pytest
from unittest.mock import MagicMock, patch

from core.goal import Goal, GoalStatus
from core.pending_interaction import (
    PendingInteraction,
    PendingInteractionManager,
    get_pending_interaction_manager,
    QUESTION_TYPE_CONFIRMATION,
    QUESTION_TYPE_AMBIGUOUS_CONTACT,
)
from core.confirmation_manager import (
    get_confirmation_manager,
    is_confirmation_token,
    CONFIRMATION_POSITIVE_TOKENS,
    CONFIRMATION_NEGATIVE_TOKENS,
    CONFIRMATION_TOKENS,
)
from core.executive_agent import ExecutiveAgent, get_executive_agent
from execution.tools.calling_layer import ToolCallingLayer, get_tool_calling_layer
from execution.tools.request import ToolCallRequest
from core.task_context import TaskContext
from execution.adapters.whatsapp import WhatsAppSendMessageTool
from contracts.action_result import ActionResult


@pytest.fixture(autouse=True)
def clean_environment():
    """Reset singletons and pending interaction managers before each test."""
    PendingInteractionManager._instance = None
    pim = get_pending_interaction_manager()
    exec_agent = get_executive_agent()
    exec_agent.goals.clear()
    cm = get_confirmation_manager()
    with cm._lock:
        cm._pending = None
        cm._confirmed_actions.clear()
    yield
    pim.clear()
    exec_agent.goals.clear()
    with cm._lock:
        cm._pending = None
        cm._confirmed_actions.clear()


class TestWhatsAppConfirmationResumption:
    def test_1_recipient_and_message_survive_yes_confirmation(self):
        """1. Correct recipient ('harshith') and message survive a 'yes' confirmation across checkpoints."""
        pim = get_pending_interaction_manager()
        exec_agent = get_executive_agent()

        goal_id = f"goal_{uuid.uuid4().hex[:8]}"
        task_id = f"task_{goal_id[:8]}"
        original_contact = "harshith"
        original_message = "I'm going for lunch"

        goal = Goal(
            goal_text=f"send message to {original_contact} saying {original_message}",
            plan=[{"action": "whatsapp_send", "contact": original_contact, "message": original_message}],
            goal_id=goal_id,
            status=GoalStatus.WAITING_FOR_USER,
        )
        goal.task_id = task_id
        goal.waiting_for = "confirmation"
        goal.task_queue = [{
            "action": "whatsapp_send",
            "contact": original_contact,
            "message": original_message,
            "recipient_type": "CONTACT",
            "is_group": False,
        }]
        exec_agent.goals[goal_id] = goal

        pi = PendingInteraction(
            interaction_id=f"pi_{uuid.uuid4().hex[:12]}",
            goal_id=goal_id,
            task_id=task_id,
            question="Are you sure you want to send this WhatsApp message?",
            prompt_question="Are you sure you want to send this WhatsApp message?",
            missing_slots=["confirmation"],
            known_entities={
                "contact": original_contact,
                "message": original_message,
                "recipient_type": "CONTACT",
                "is_group": False,
            },
            action="whatsapp_send",
            status="ACTIVE",
            current_state="WAITING_FOR_USER",
            waiting_for="confirmation",
            workflow_type="whatsapp",
            question_type=QUESTION_TYPE_CONFIRMATION,
        )
        pim.register(pi)

        with patch.object(exec_agent, "_start_goal_execution"):
            resumed = exec_agent.resume_goal_with_clarification(
                goal_id=goal_id,
                filled_slots={"confirmed": True, "confirmation": True},
                follow_up_text="yes",
            )

        assert resumed is True
        assert goal.status == "RUNNING"
        assert len(goal.task_queue) == 1
        resumed_task = goal.task_queue[0]

        # Invariant checks: parameters are strictly preserved
        assert resumed_task["contact"] == original_contact
        assert resumed_task["message"] == original_message
        assert resumed_task.get("confirmed") is True
        assert resumed_task.get("_confirmed") is True

        # Goal text must NOT contain 'to yes'
        assert "to yes" not in goal.goal_text.lower()
        assert original_contact in goal.goal_text.lower()

    def test_2_contact_harshith_never_becomes_yes(self):
        """2. contact='harshith' never becomes contact='yes' at any layer."""
        from core.orchestrator import is_valid_contact_name
        from core.slot_types import parse_contact
        from orchestration.fast_path.whatsapp_parser import validate_whatsapp_contact

        for token in ("yes", "no", "confirm", "cancel", "proceed", "yep", "yeah", "sure"):
            assert is_confirmation_token(token) is True
            assert is_valid_contact_name(token) is False
            assert parse_contact(token) is None
            normalized_contact, error_code = validate_whatsapp_contact(token)
            assert normalized_contact == ""
            assert error_code == "INVALID_RECIPIENT_CONFIRMATION_TOKEN"

        pim = get_pending_interaction_manager()
        exec_agent = get_executive_agent()

        goal_id = f"goal_{uuid.uuid4().hex[:8]}"
        goal = Goal(
            goal_text="send message to harshith",
            plan=[{"action": "whatsapp_send", "contact": "harshith", "message": "hello"}],
            goal_id=goal_id,
            status=GoalStatus.WAITING_FOR_USER,
        )
        goal.waiting_for = "confirmation"
        goal.task_queue = [{"action": "whatsapp_send", "contact": "harshith", "message": "hello"}]
        exec_agent.goals[goal_id] = goal

        pi = PendingInteraction(
            interaction_id=f"pi_{uuid.uuid4().hex[:12]}",
            goal_id=goal_id,
            question="Confirm send?",
            missing_slots=["confirmation"],
            known_entities={"contact": "harshith", "message": "hello"},
            action="whatsapp_send",
            status="ACTIVE",
            waiting_for="confirmation",
            question_type=QUESTION_TYPE_CONFIRMATION,
        )
        pim.register(pi)

        # Even if a caller accidentally passed contact='yes' in filled_slots
        with patch.object(exec_agent, "_start_goal_execution"):
            exec_agent.resume_goal_with_clarification(
                goal_id=goal_id,
                filled_slots={"confirmed": True, "contact": "yes", "selection": "yes"},
                follow_up_text="yes",
            )

        resumed_task = goal.task_queue[0]
        assert resumed_task["contact"] == "harshith"
        assert resumed_task["contact"] != "yes"
        assert "to yes" not in goal.goal_text

    def test_3_confirmed_action_does_not_prompt_for_confirmation_again(self):
        """3. A confirmed action does not prompt for confirmation again with unchanged parameters."""
        tool = WhatsAppSendMessageTool()
        mock_automation = MagicMock()
        mock_automation.send_message.return_value = (True, "Message sent to 'harshith'", {"verified": True, "verification_status": "VERIFIED"})
        tool._automation = mock_automation

        calling_layer = get_tool_calling_layer()

        params = {
            "contact_name": "harshith",
            "message": "I'm going for lunch",
            "recipient_type": "PERSON",
            "confirmed": True,
            "_confirmed": True,
        }
        task_id = "task_test_confirm_3"

        cm = get_confirmation_manager()
        cm.mark_confirmed(task_id, "whatsapp.send_message", params)

        req = ToolCallRequest(
            tool_name="whatsapp.send_message",
            arguments=dict(params),
            task_id=task_id,
            metadata={"confirmed": True, "_confirmed": True},
        )
        context = TaskContext(
            task_id=task_id,
            metadata={"confirmed": True, "_confirmed": True},
        )

        with patch.object(calling_layer, "resolve_tool_and_operation", return_value=(tool, "whatsapp", "send_message", None, None)):
            result = calling_layer.execute(req, context=context)

        assert result.success is True
        assert result.error_type != "CONFIRMATION_REQUIRED"
        assert result.status != "WAITING_FOR_CONFIRMATION"
        mock_automation.send_message.assert_called_once()

    def test_4_no_cancels_action_and_sends_nothing(self):
        """4. 'no' cancels the action and sends nothing."""
        pim = get_pending_interaction_manager()
        exec_agent = get_executive_agent()

        goal_id = f"goal_{uuid.uuid4().hex[:8]}"
        goal = Goal(
            goal_text="send message to harshith saying lunch",
            plan=[{"action": "whatsapp_send", "contact": "harshith", "message": "lunch"}],
            goal_id=goal_id,
            status=GoalStatus.WAITING_FOR_USER,
        )
        goal.waiting_for = "confirmation"
        goal.task_queue = [{"action": "whatsapp_send", "contact": "harshith", "message": "lunch"}]
        exec_agent.goals[goal_id] = goal

        pi = PendingInteraction(
            interaction_id=f"pi_{uuid.uuid4().hex[:12]}",
            goal_id=goal_id,
            question="Confirm?",
            missing_slots=["confirmation"],
            known_entities={"contact": "harshith", "message": "lunch"},
            action="whatsapp_send",
            status="ACTIVE",
            waiting_for="confirmation",
            question_type=QUESTION_TYPE_CONFIRMATION,
        )
        pim.register(pi)

        with patch.object(exec_agent, "_start_goal_execution") as mock_start:
            resumed = exec_agent.resume_goal_with_clarification(
                goal_id=goal_id,
                filled_slots={"confirmed": False, "action": "CANCEL_TASK"},
                follow_up_text="no",
            )

        assert resumed is True
        assert goal.status == "CANCELLED"
        assert len(goal.task_queue) == 0
        mock_start.assert_not_called()

    def test_5_cancel_aborts_pending_action_safely(self):
        """5. 'cancel' cancels or aborts the pending action safely."""
        pim = get_pending_interaction_manager()
        exec_agent = get_executive_agent()

        goal_id = f"goal_{uuid.uuid4().hex[:8]}"
        goal = Goal(
            goal_text="send message to harshith",
            plan=[{"action": "whatsapp_send", "contact": "harshith", "message": "test"}],
            goal_id=goal_id,
            status=GoalStatus.WAITING_FOR_USER,
        )
        goal.waiting_for = "confirmation"
        exec_agent.goals[goal_id] = goal

        pi = PendingInteraction(
            interaction_id=f"pi_{uuid.uuid4().hex[:12]}",
            goal_id=goal_id,
            missing_slots=["confirmation"],
            known_entities={"contact": "harshith", "message": "test"},
            action="whatsapp_send",
            question_type=QUESTION_TYPE_CONFIRMATION,
        )
        pim.register(pi)

        resumed = exec_agent.resume_goal_with_clarification(
            goal_id=goal_id,
            filled_slots={"action": "CANCEL_TASK"},
            follow_up_text="cancel",
        )
        assert resumed is True
        assert goal.status == "CANCELLED"
        assert pim.get_active() is None

    def test_6_changed_recipient_or_message_requires_fresh_confirmation(self):
        """6. A changed recipient or message requires fresh confirmation."""
        cm = get_confirmation_manager()
        task_id = "task_approved_params"
        approved_params = {
            "contact_name": "harshith",
            "message": "I'm going for lunch",
        }
        cm.mark_confirmed(task_id, "whatsapp.send_message", approved_params)

        # Unchanged parameters -> confirmed is True
        assert cm.is_action_confirmed(task_id, "whatsapp.send_message", approved_params) is True

        # Mutated recipient -> confirmed is False (requires fresh confirmation)
        mutated_recipient = {
            "contact_name": "rohit",
            "message": "I'm going for lunch",
        }
        assert cm.is_action_confirmed(task_id, "whatsapp.send_message", mutated_recipient) is False

        # Mutated message -> confirmed is False (requires fresh confirmation)
        mutated_message = {
            "contact_name": "harshith",
            "message": "I'm going for dinner",
        }
        assert cm.is_action_confirmed(task_id, "whatsapp.send_message", mutated_message) is False

    def test_7_confirmation_answer_cannot_satisfy_recipient_selection_or_missing_slot(self):
        """7. A confirmation answer cannot satisfy a recipient-selection or unrelated missing slot."""
        pim = get_pending_interaction_manager()
        exec_agent = get_executive_agent()

        goal_id = f"goal_{uuid.uuid4().hex[:8]}"
        goal = Goal(
            goal_text="send message to harshith",
            plan=[],
            goal_id=goal_id,
            status=GoalStatus.WAITING_FOR_USER,
        )
        goal.waiting_for = "CONTACT_SELECTION"
        goal.waiting_candidates = ["Harshith Reddy", "Harshith Kumar"]
        exec_agent.goals[goal_id] = goal

        pi = PendingInteraction(
            interaction_id=f"pi_{uuid.uuid4().hex[:12]}",
            goal_id=goal_id,
            question="Which Harshith?",
            missing_slots=["contact"],
            known_entities={"candidates": ["Harshith Reddy", "Harshith Kumar"]},
            action="whatsapp_send",
            status="ACTIVE",
            waiting_for="contact_selection",
            question_type=QUESTION_TYPE_AMBIGUOUS_CONTACT,
            candidates=["Harshith Reddy", "Harshith Kumar"],
        )
        pim.register(pi)

        # User says "yes" to a candidate selection prompt
        with patch.object(exec_agent, "_start_goal_execution"):
            exec_agent.resume_goal_with_clarification(
                goal_id=goal_id,
                filled_slots={"contact": "yes", "selection": "yes"},
                follow_up_text="yes",
            )

        # Goal must NOT be executed with 'yes' as contact
        assert goal.status == GoalStatus.WAITING_FOR_USER
        assert "yes" not in str(goal.task_queue)

    def test_8_invalid_recipient_values_rejected_before_tool_invocation(self):
        """8. Invalid recipient values such as 'yes' are rejected before tool invocation."""
        tool = WhatsAppSendMessageTool()
        mock_automation = MagicMock()
        tool._automation = mock_automation

        for invalid_recipient in ("yes", "no", "confirm", "cancel", "proceed", "yep"):
            res = tool.execute({"contact_name": invalid_recipient, "message": "hello"})
            assert res.success is False
            assert res.error_type == "InvalidRecipientError"
            assert "Invalid recipient" in res.error
            mock_automation.send_message.assert_not_called()

        # Also test ExecutiveAgent._execute_step_inner invariant
        agent = ExecutiveAgent.__new__(ExecutiveAgent)
        agent._lock = MagicMock()
        task = {"action": "whatsapp_send", "contact": "yes", "message": "hello"}
        step_res = agent._execute_step_inner(task)
        assert step_res["success"] is False
        assert step_res["error_type"] == "InvalidRecipientError"

    def test_9_duplicate_delivery_of_same_confirmation_does_not_duplicate_sends(self):
        """9. Duplicate delivery of the same confirmation does not cause duplicate sends."""
        tool = WhatsAppSendMessageTool()
        mock_automation = MagicMock()
        mock_automation.send_message.return_value = (
            True,
            "Message sent to 'harshith'",
            {"verified": True, "verification_status": "VERIFIED"},
        )
        tool._automation = mock_automation

        params = {
            "contact_name": "harshith",
            "message": "I'm going for lunch",
            "recipient_type": "PERSON",
            "task_id": "task_idempotency_123",
            "confirmed": True,
        }

        # First send
        res1 = tool.execute(dict(params))
        assert res1.success is True
        assert mock_automation.send_message.call_count == 1

        # Duplicate delivery of the same confirmation/send request
        res2 = tool.execute(dict(params))
        assert res2.success is True
        # Automation send_message must NOT have been called a second time
        assert mock_automation.send_message.call_count == 1

    def test_10_existing_whatsapp_safety_and_permission_invariants_preserved(self):
        """10. Existing WhatsApp confirmation and PermissionManager safety levels remain intact: group requires confirmation, contact does not."""
        tool = WhatsAppSendMessageTool()
        assert tool.permission_level.value == "SAFE_WRITE"

        calling_layer = get_tool_calling_layer()

        # Unconfirmed GROUP request MUST be stopped with CONFIRMATION_REQUIRED
        group_req = ToolCallRequest(
            tool_name="whatsapp.send_message",
            arguments={"contact_name": "Project Team", "message": "hello", "recipient_type": "GROUP", "is_group": True},
            task_id="task_group_unconfirmed",
        )
        with patch.object(calling_layer, "resolve_tool_and_operation", return_value=(tool, "whatsapp", "send_message", None, None)):
            res_group = calling_layer.execute(group_req)

        assert res_group.success is False
        assert res_group.error_code == "CONFIRMATION_REQUIRED"
        assert res_group.verification_status == "CONFIRMATION_REQUIRED"

        # Validated individual contact request must NOT enter confirmation flow
        mock_automation = MagicMock()
        mock_automation.send_message.return_value = (True, "Sent", {"verified": True, "verification_status": "VERIFIED"})
        tool._automation = mock_automation
        contact_req = ToolCallRequest(
            tool_name="whatsapp.send_message",
            arguments={"contact_name": "harshith", "message": "hello", "recipient_type": "CONTACT", "is_group": False, "_recipient_validated": True},
            task_id="task_contact_confirmed",
        )
        with patch.object(calling_layer, "resolve_tool_and_operation", return_value=(tool, "whatsapp", "send_message", None, None)):
            res_contact = calling_layer.execute(contact_req)

        assert res_contact.error_code != "CONFIRMATION_REQUIRED"
        assert res_contact.verification_status != "CONFIRMATION_REQUIRED"
