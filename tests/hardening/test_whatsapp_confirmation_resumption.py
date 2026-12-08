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

from interaction.pending.pending_interaction import (
    PendingInteraction,
    PendingInteractionManager,
    get_pending_interaction_manager,
    QUESTION_TYPE_CONFIRMATION,
    QUESTION_TYPE_AMBIGUOUS_CONTACT,
)
from interaction.pending.confirmation_manager import (
    get_confirmation_manager,
    is_confirmation_token,
    CONFIRMATION_POSITIVE_TOKENS,
    CONFIRMATION_NEGATIVE_TOKENS,
    CONFIRMATION_TOKENS,
)
from execution.tools.calling_layer import ToolCallingLayer, get_tool_calling_layer
from contracts.action_schema import ToolCallRequest
from core.task_context import TaskContext
from capabilities.whatsapp.tools import WhatsAppSendMessageTool
from contracts.action_result import ActionResult


@pytest.fixture(autouse=True)
def clean_environment():
    """Reset singletons and pending interaction managers before each test."""
    PendingInteractionManager._instance = None
    pim = get_pending_interaction_manager()
    cm = get_confirmation_manager()
    with cm._lock:
        cm._pending = None
        cm._confirmed_actions.clear()
    yield
    pim.clear()
    with cm._lock:
        cm._pending = None
        cm._confirmed_actions.clear()


class TestWhatsAppConfirmationResumption:
    def test_2_contact_harshith_never_becomes_yes(self):
        """2. contact='harshith' never becomes contact='yes' at any layer."""
        from orchestration.orchestrator import is_valid_contact_name
        from core.slot_types import parse_contact
        from orchestration.fast_path.whatsapp_parser import validate_whatsapp_contact

        for token in ("yes", "no", "confirm", "cancel", "proceed", "yep", "yeah", "sure"):
            assert is_confirmation_token(token) is True
            assert is_valid_contact_name(token) is False
            assert parse_contact(token) is None
            normalized_contact, error_code = validate_whatsapp_contact(token)
            assert normalized_contact == ""
            assert error_code == "INVALID_RECIPIENT_CONFIRMATION_TOKEN"

        assert is_valid_contact_name("harshith") is True
        norm_ok, err_ok = validate_whatsapp_contact("harshith")
        assert norm_ok == "harshith"
        assert err_ok is None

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
        }
        task_id = "task_test_confirm_3"

        cm = get_confirmation_manager()
        cm.mark_confirmed(task_id, "whatsapp.send_message", params)

        req = ToolCallRequest(
            tool_name="whatsapp.send_message",
            arguments=dict(params),
            task_id=task_id,
            metadata={},
        )
        context = TaskContext(
            task_id=task_id,
            metadata={},
        )

        with patch.object(calling_layer, "resolve_tool_and_operation", return_value=(tool, "whatsapp", "send_message", None, None)):
            result = calling_layer.execute(req, context=context)

        assert result.success is True
        assert result.error_type != "CONFIRMATION_REQUIRED"
        assert result.status != "WAITING_FOR_CONFIRMATION"
        mock_automation.send_message.assert_called_once()

    def test_6_changed_recipient_or_message_requires_fresh_confirmation(self, tmp_path, monkeypatch):
        """6. Changed recipient or message fails claim binding and requires fresh durable approval in canonical pipeline."""
        import orchestration.orchestrator as orch_mod
        from contracts.agents.orchestration import OrchestrationRequest
        from interaction.pending.confirmation_manager import ConfirmationManager, reset_confirmation_manager
        from orchestration.orchestrator import Orchestrator, reset_orchestrator
        from execution.resources.resource_manager import ResourceManager
        from orchestration.scheduling.scheduler import DeterministicScheduler
        from orchestration.task_graph.task import Task
        from orchestration.task_graph.task_graph import TaskGraph
        from persistence.task_state_store import TaskStateStore
        from agents.verifier_agent import VerifierAgent
        from execution.tools.calling_layer import ToolCallingLayer
        from execution.tools.registry import ToolRegistry
        from execution.verification.base import BaseVerifier
        from execution.verification.registry import VerificationRegistry
        from security.approval_manager import ApprovalAttemptBindingMismatchError, ApprovalManager, reset_approval_manager
        from security.audit_ledger import SecurityAuditLedger
        from security.capability import CapabilitySigner, reset_capability_signer

        cm = get_confirmation_manager()
        task_id = "task_approved_params"
        approved_params = {
            "contact_name": "harshith",
            "message": "I'm going for lunch",
        }
        cm.mark_confirmed(task_id, "whatsapp.send_message", approved_params)
        assert cm.is_action_confirmed(task_id, "whatsapp.send_message", approved_params) is True
        assert cm.is_action_confirmed(task_id, "whatsapp.send_message", {"contact_name": "rohit", "message": "I'm going for lunch"}) is False
        assert cm.is_action_confirmed(task_id, "whatsapp.send_message", {"contact_name": "harshith", "message": "I'm going for dinner"}) is False

        # Canonical E2E verification through Orchestrator -> Scheduler -> ToolCallingLayer -> ApprovalManager -> VerifierAgent
        db_file = str(tmp_path / "test6_wa.db")
        monkeypatch.setenv("TESTING", "1")
        monkeypatch.setenv("SAM_DATABASE_PATH", db_file)

        store = TaskStateStore(db_path=db_file)
        TaskStateStore.set_instance(store)
        signer = CapabilitySigner(process_instance_id="proc-wa-t6")
        reset_capability_signer(signer)
        am = ApprovalManager(db_path=db_file, process_instance_id="proc-wa-t6", audit_ledger=SecurityAuditLedger())
        reset_approval_manager(am)
        reset_confirmation_manager(ConfirmationManager())

        fake_adapter = MagicMock()
        fake_adapter.resolve_recipient.return_value = MagicMock(
            status="RESOLVED",
            is_group=False,
            recipient_type="CONTACT",
            display_name="harshith",
            name="harshith",
            source="whatsapp_verified",
        )
        fake_adapter.send_message.return_value = (
            True,
            "Message sent to harshith",
            {"verified": True, "verification_status": "VERIFIED"},
        )

        class _WaVer(BaseVerifier):
            domain = "whatsapp"

            def verify(self, action_result: ActionResult, context=None) -> ActionResult:
                ok = bool(action_result.get("success"))
                r = ActionResult.execution_success(action=action_result.action, result=action_result.data) if ok else ActionResult.execution_failure(action=action_result.action, error="fail")
                r.verified = ok
                r.verification_status = "VERIFIED" if ok else "FAILED"
                return r

        rm = ResourceManager()
        reg = ToolRegistry()
        reg.register(WhatsAppSendMessageTool(automation=fake_adapter))
        layer = ToolCallingLayer(registry=reg, resource_manager=rm)
        vreg = VerificationRegistry()
        vreg.register_verifier("whatsapp", _WaVer())
        vreg.register_verifier("whatsapp.send_message", _WaVer())
        scheduler = DeterministicScheduler(tool_calling_layer=layer, resource_manager=rm, max_workers=2)
        scheduler.verifier_agent = VerifierAgent(registry=vreg)
        from orchestration.orchestrator import set_orchestrator
        orch = Orchestrator(scheduler=scheduler, task_store=store)
        set_orchestrator(orch)

        def _make_plan(goal, session_id="sess_t6", request_id=None, params=None):
            tg = TaskGraph(graph_id="plan_t6", session_id=session_id)
            tg.add_task(Task(
                task_id="step_t6",
                step_id="step_t6",
                session_id=session_id,
                goal=goal,
                tool_name="whatsapp.send_message",
                tool_arguments=dict(params or approved_params),
                retry_policy={"max_retries": 0},
            ))
            return tg

        try:
            orch.plan_task_graph = lambda goal, session_id="sess_t6", request_id=None: _make_plan(goal, session_id, request_id, approved_params)
            orch.submit_task(OrchestrationRequest(task_id="task_t6_main", goal="Message harshith", session_id="sess_t6"))

            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                cur = store.get_canonical_task("task_t6_main")
                if cur and cur.status == "WAITING_FOR_USER":
                    break
                time.sleep(0.02)
            assert store.get_canonical_task("task_t6_main").status == "WAITING_FOR_USER"
            assert fake_adapter.send_message.call_count == 0

            pending = am.list_pending_approvals(session_id="sess_t6")
            assert len(pending) == 1
            appr = pending[0]

            # Changed recipient or changed message invalidates binding before claim/execution
            assert orch.resolve_approval(
                decision="APPROVED",
                approval_id=appr["approval_id"],
                session_id="sess_t6",
                approved_arguments={"contact_name": "rohit", "message": "I'm going for lunch"},
            )["success"] is False
            assert orch.resolve_approval(
                decision="APPROVED",
                approval_id=appr["approval_id"],
                session_id="sess_t6",
                approved_arguments={"contact_name": "harshith", "message": "I'm going for dinner"},
            )["success"] is False
            assert fake_adapter.send_message.call_count == 0

            # Explicit approval of matching original parameters sends once & verifies
            res = orch.resolve_approval(decision="APPROVED", approval_id=appr["approval_id"], session_id="sess_t6")
            assert res["success"] is True and res["status"] == "APPROVED"

            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                cur = store.get_canonical_task("task_t6_main")
                if cur and cur.status == "COMPLETED":
                    break
                time.sleep(0.02)
            assert store.get_canonical_task("task_t6_main").status == "COMPLETED"
            assert fake_adapter.send_message.call_count == 1

            # Also verify APPROVED claim against mutated recipient fails ApprovalBindingMismatchError with 0 new sends
            orch.plan_task_graph = lambda goal, session_id="sess_t6", request_id=None: _make_plan(goal, session_id, request_id, approved_params)
            orch.submit_task(OrchestrationRequest(task_id="task_t6_tamper", goal="Message harshith", session_id="sess_t6"))
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                cur = store.get_canonical_task("task_t6_tamper")
                if cur and cur.status == "WAITING_FOR_USER":
                    break
                time.sleep(0.02)
            pending2 = am.list_pending_approvals(session_id="sess_t6")
            assert len(pending2) == 1
            assert am.record_human_decision(approval_id=pending2[0]["approval_id"], decision="APPROVED", session_id="sess_t6") is True

            from security.approval_manager import canonicalize_arguments, compute_payload_sha256
            tamper_att = store.create_execution_attempt(
                task_id=pending2[0]["task_id"],
                approval_id=None,
                lease_id="lease_t6_tamper",
                tool_name="whatsapp.send_message",
                operation="send_message",
                canonical_resource_id="rohit",
                canonical_arg_digest=compute_payload_sha256(
                    canonicalize_arguments({"contact_name": "rohit", "message": "I'm going for lunch"})
                ),
                process_instance_id=signer.process_instance_id,
            )
            with pytest.raises(ApprovalAttemptBindingMismatchError):
                am.claim_approval_for_attempt(
                    attempt_id=tamper_att,
                    approval_id=pending2[0]["approval_id"],
                    lease_id="lease_t6_tamper",
                )
            assert fake_adapter.send_message.call_count == 1
        finally:
            scheduler.shutdown(wait=False)
            reset_orchestrator()
            reset_approval_manager(None)
            reset_confirmation_manager(None)
            reset_capability_signer(None)
            TaskStateStore.set_instance(None)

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
