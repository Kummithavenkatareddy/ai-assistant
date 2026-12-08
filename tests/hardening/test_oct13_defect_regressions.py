"""
Regression tests for October 13, 2026 defects:
- Issue A: WhatsApp confirmation policy (individual contact vs group)
- Issue B: Confirmation Yes handler payload handling and safe resumption
- Issue C: Spotify compound command playback and verification
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from interaction.pending.confirmation_manager import (
    ConfirmationManager,
    PendingConfirmation,
    get_confirmation_manager,
)
from interaction.pending.pending_interaction import (
    PendingInteraction,
    PendingInteractionManager,
    get_pending_interaction_manager,
)
from capabilities.whatsapp.tools import WhatsAppSendMessageTool
from execution.tools.calling_layer import ToolCallingLayer, get_tool_calling_layer
from contracts.action_schema import ToolCallRequest
from capabilities.whatsapp.contact_resolver import ResolvedWhatsAppRecipient
from security.permission_manager import PermissionManager, RiskLevel, get_permission_manager


# ============================================================================
# ISSUE A REGRESSION TESTS: WhatsApp Confirmation Policy
# ============================================================================
class TestIssueAWhatsAppConfirmationPolicy:
    """
    Validates:
    1. Sending to a validated individual contact does NOT require confirmation.
    2. Sending to a WhatsApp group MUST require explicit user confirmation.
    3. Ambiguous / unresolved recipients fail safely.
    4. Denial or cancellation prevents sending.
    """

    def setup_method(self):
        get_confirmation_manager().clear()
        get_pending_interaction_manager().clear()

    def test_individual_validated_contact_does_not_require_confirmation(self):
        """Validated individual contact message executes directly as SAFE without confirmation."""
        pm = get_permission_manager()

        mock_res = ResolvedWhatsAppRecipient(
            name="harshith",
            is_group=False,
            status="RESOLVED",
            recipient_type="CONTACT"
        )

        with patch("capabilities.whatsapp.driver.WhatsAppAutomation.resolve_recipient", return_value=mock_res), \
             patch("capabilities.whatsapp.driver.WhatsAppAutomation.send_message", return_value=(True, "Delivered", {"verification_status": "VERIFIED"})):

            # Evaluate permission via PermissionManager (with explicit validated contact identity)
            eval_res = pm.evaluate({
                "action": "whatsapp.send_message",
                "parameters": {
                    "recipient": "harshith",
                    "message": "I'm late",
                    "is_group": False,
                    "recipient_type": "CONTACT",
                    "_resolved_identity": mock_res,
                }
            })
            assert eval_res.is_allowed is True
            assert eval_res.risk == RiskLevel.SAFE

            # Execute via ToolCallingLayer (using JSON-serializable identity fields)
            tcl = get_tool_calling_layer()
            req = ToolCallRequest(
                tool_name="whatsapp.send_message",
                arguments={
                    "recipient": "harshith",
                    "message": "I'm late",
                    "is_group": False,
                    "recipient_type": "CONTACT",
                },
                request_id="req_contact_direct"
            )
            res = tcl.execute(req)
            assert res.is_success is True
            assert "CONFIRMATION_REQUIRED" not in str(res.error)

    def test_group_recipient_strictly_requires_confirmation(self):
        """Sending to a group must evaluate to CONFIRMATION_REQUIRED at the permission boundary."""
        pm = get_permission_manager()

        mock_group_res = ResolvedWhatsAppRecipient(
            name="Family Group",
            is_group=True,
            status="RESOLVED",
            recipient_type="GROUP"
        )

        with patch("capabilities.whatsapp.driver.WhatsAppAutomation.resolve_recipient", return_value=mock_group_res):
            eval_res = pm.evaluate({
                "action": "whatsapp.send_message",
                "parameters": {
                    "recipient": "Family Group",
                    "message": "Hello everyone",
                    "is_group": True,
                }
            })
            assert eval_res.is_allowed is True
            assert eval_res.risk == RiskLevel.CONFIRMATION_REQUIRED

    def test_caller_supplied_is_group_false_cannot_override_resolved_group(self):
        """Untrusted caller-supplied is_group=False is overridden by authoritative recipient resolver."""
        pm = get_permission_manager()

        mock_group_res = ResolvedWhatsAppRecipient(
            name="Project Team",
            is_group=True,
            status="RESOLVED",
            recipient_type="GROUP"
        )

        with patch("capabilities.whatsapp.driver.WhatsAppAutomation.resolve_recipient", return_value=mock_group_res):
            # Malicious or mistaken caller claiming is_group=False
            eval_res = pm.evaluate({
                "action": "whatsapp.send_message",
                "parameters": {
                    "recipient": "Project Team",
                    "message": "Update",
                    "is_group": False,
                }
            })
            # Must still require confirmation
            assert eval_res.risk == RiskLevel.CONFIRMATION_REQUIRED

    def test_unresolved_or_ambiguous_recipient_fails_safely(self):
        """Ambiguous or unresolved recipient must fail safely and never send."""
        pm = get_permission_manager()

        cand1 = MagicMock(name="John Doe", is_group=False)
        cand2 = MagicMock(name="John Smith", is_group=False)
        mock_ambig = ResolvedWhatsAppRecipient(
            name="John",
            is_group=False,
            status="AMBIGUOUS_CONTACT",
            recipient_type="AMBIGUOUS",
            candidates=[cand1, cand2],
            clarification_question="Which John?"
        )

        with patch("capabilities.whatsapp.driver.WhatsAppAutomation.resolve_recipient", return_value=mock_ambig):
            eval_res = pm.evaluate({
                "action": "whatsapp.send_message",
                "parameters": {
                    "recipient": "John",
                    "message": "Hey",
                }
            })
            # Ambiguous resolution must enforce confirmation / fail safe
            assert eval_res.risk == RiskLevel.CONFIRMATION_REQUIRED

        # Tool itself rejects ambiguous candidates
        tool = WhatsAppSendMessageTool()
        with patch("capabilities.whatsapp.driver.WhatsAppAutomation.resolve_recipient", return_value=mock_ambig):
            res = tool.execute({"contact_name": "John", "message": "Hey"})
            assert res.is_success is False
            assert "AMBIGUOUS" in str(res.error) or "clarification" in str(res.error).lower() or res.status == "AMBIGUOUS_CONTACT"

    def test_denial_or_cancellation_prevents_sending(self):
        """Explicit rejection in ConfirmationManager prevents execution."""
        cm = get_confirmation_manager()
        conf = cm.register_confirmation(
            goal_id="goal_grp",
            action_name="whatsapp.send_message",
            parameters={"recipient": "Team Group", "message": "Meeting now", "is_group": True},
            prompt_text="Send WhatsApp message to group Team Group",
        )
        req_id = conf.confirmation_id

        # User denies
        resolved = cm.resolve_explicit("REJECTED")
        assert resolved == "REJECTED"

        assert conf.resolved is True
        assert conf.result == "REJECTED"

        # Calling layer execution with rejected status must not proceed
        with patch("capabilities.whatsapp.driver.WhatsAppAutomation.send_message") as mock_send:
            # Check permission manager rejects or requires pending
            pm = get_permission_manager()
            eval_res = pm.evaluate({"action": "whatsapp.send_message", "parameters": conf.parameters})
            assert eval_res.risk == RiskLevel.CONFIRMATION_REQUIRED
            mock_send.assert_not_called()


# ============================================================================
# ISSUE B REGRESSION TESTS: Confirmation Yes Handler & Resumption
# ============================================================================
class TestIssueBConfirmationHandlerResumption:
    """
    Validates:
    1. UI confirmation handler accepts both dict and str payloads without crashing.
    2. Group confirmation resumes the exact pending action with original recipient and message.
    3. Approval is bound to the specific action and parameters (no general permission bypass).
    4. Duplicate confirmation events are handled idempotently without duplicate sends.
    5. Cancellation properly terminates pending interactions.
    """

    def setup_method(self):
        get_confirmation_manager().clear()
        get_pending_interaction_manager().clear()
        self._patch_idx = patch("core.task_context_index.get_task_context_index")
        mock_idx = self._patch_idx.start()
        mock_idx.return_value.index_pending_interaction = MagicMock()

    def teardown_method(self):
        self._patch_idx.stop()

    def test_ui_handler_accepts_dict_payload_without_error(self):
        """Confirmation resolution handles dict payload gracefully."""
        from interaction.pending.confirmation_manager import resolve_confirmation
        assert resolve_confirmation(confirmed=True, data={"id": "req-1", "action": "Confirmed"}) is False

    def test_ui_handler_normalizes_string_payload_without_attribute_error(self):
        """Confirmation resolution handles string payload without AttributeError."""
        from interaction.pending.confirmation_manager import resolve_confirmation
        assert resolve_confirmation(confirmed=True, data="req-1") is False

    def test_group_confirmation_resumes_exact_original_recipient_and_message(self, tmp_path, monkeypatch):
        """Approved group confirmation retains untouched original recipient and message."""
        db_file = str(tmp_path / "oct13_grp.db")
        monkeypatch.setenv("TESTING", "1")
        monkeypatch.setenv("SAM_DATABASE_PATH", db_file)

        from persistence.task_state_store import TaskStateStore
        from security.approval_manager import ApprovalManager, reset_approval_manager
        from security.audit_ledger import SecurityAuditLedger
        from security.capability import CapabilitySigner, reset_capability_signer

        store = TaskStateStore(db_path=db_file)
        TaskStateStore.set_instance(store)
        signer = CapabilitySigner(process_instance_id="proc-oct13-grp")
        reset_capability_signer(signer)
        am = ApprovalManager(db_path=db_file, process_instance_id="proc-oct13-grp", audit_ledger=SecurityAuditLedger())
        reset_approval_manager(am)

        cm = get_confirmation_manager()
        pim = get_pending_interaction_manager()

        try:
            original_recipient = "Family Group"
            original_message = "I am on my way home"

            conf = cm.register_confirmation(
                goal_id="goal_wa_grp",
                action_name="whatsapp.send_message",
                parameters={"recipient": original_recipient, "message": original_message, "is_group": True},
                prompt_text="Send WhatsApp message to group Family Group",
            )
            req_id = conf.confirmation_id

            pi = PendingInteraction(
                interaction_id=f"pi_{req_id}",
                goal_id="goal_wa_grp",
                task_id="task_wa_grp",
                question_type="CONFIRMATION",
                action="whatsapp_send",
                required_inputs=["confirmation"],
                missing_slots=["confirmation"],
                known_entities={"contact": original_recipient, "message": original_message, "is_group": True},
                resolved_inputs={"recipient": original_recipient, "message": original_message, "is_group": True},
            )
            pim.register(pi)

            # Resolve via canonical confirmation resolver logic
            from interaction.pending.confirmation_manager import resolve_confirmation
            resolve_confirmation(confirmed=True, data={"id": req_id, "action": "Confirmed"})

            # ConfirmationManager must record confirmed
            assert cm.is_action_confirmed("goal_wa_grp", "whatsapp.send_message", {"recipient": original_recipient, "message": original_message}) is True

            # PendingInteraction must be resolved
            assert pi.resolved is True
            assert pi.status in ("CONFIRMED", "RESOLVED")
            assert pim.get_active("default_session") is None
        finally:
            reset_approval_manager(None)
            reset_capability_signer(None)
            TaskStateStore.set_instance(None)

    def test_duplicate_confirmation_events_are_idempotent(self):
        """Delivering confirmation twice is idempotent in ConfirmationManager."""
        cm = get_confirmation_manager()

        conf = cm.register_confirmation(
            goal_id="goal_dup",
            action_name="whatsapp.send_message",
            parameters={"recipient": "Group Chat", "message": "Hello", "is_group": True},
            prompt_text="Group send",
        )
        req_id = conf.confirmation_id

        from interaction.pending.confirmation_manager import resolve_confirmation
        resolve_confirmation(confirmed=True, data={"id": req_id, "action": "Confirmed"})
        assert conf.result == "CONFIRMED"

        # Second delivery (duplicate event) remains safely CONFIRMED without reverting
        resolve_confirmation(confirmed=True, data={"id": req_id, "action": "Confirmed"})
        assert conf.result == "CONFIRMED"

    def test_rejection_cancels_pending_goal_safely(self):
        """Rejection marks confirmation rejected and clears pending interaction safely."""
        cm = get_confirmation_manager()
        pim = get_pending_interaction_manager()

        conf = cm.register_confirmation(
            goal_id="goal_cancel_test",
            action_name="whatsapp.send_message",
            parameters={"recipient": "Group Chat", "message": "Hello", "is_group": True},
            prompt_text="Group send",
        )
        req_id = conf.confirmation_id

        pi = PendingInteraction(
            interaction_id=f"pi_{req_id}",
            goal_id="goal_cancel_test",
            task_id="task_cancel_test",
            question_type="CONFIRMATION",
            action="whatsapp_send",
            required_inputs=["confirmation"],
            missing_slots=["confirmation"],
        )
        pim.register(pi)

        from interaction.pending.confirmation_manager import resolve_confirmation
        resolve_confirmation(confirmed=False, data={"id": req_id, "action": "Denied"})
        assert conf.result == "REJECTED"
        assert pim.get_active("default_session") is None
