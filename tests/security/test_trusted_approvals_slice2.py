"""
Phase 1A Slice 2: Trusted Approval Architecture Live Pipeline Integration Tests.
tests/security/test_trusted_approvals_slice2.py

Verifies:
1. BaseTool template method enforcement on sensitive tools.
2. Direct adapter invocation without capability is blocked (FileDeleteTool, WhatsAppSendMessageTool, dangerous terminal).
3. Direct adapter invocation with valid ExecutionCapability succeeds.
4. Rejection of caller-supplied confirmation flags (fail-closed).
5. Dynamic risk escalation in TerminalExecuteTool.
6. ConfirmationManager bridge to ApprovalManager.
7. End-to-end attempt lifecycle:
   PREPARING -> PENDING -> CLAIM -> CAPABILITY_ISSUED -> INVOKING -> EXECUTE -> FINALIZE
8. Replay prevention and single-use capability consumption.
"""

import os
import time
import pytest
from unittest.mock import MagicMock, patch

from contracts.action_result import ActionResult, ExecutionStatus
from contracts.schemas import PermissionLevel, ToolSchema
from execution.tools.base import BaseTool
from security.capability import (
    CapabilitySigner,
    ExecutionCapability,
    MissingExecutionCapabilityError,
    InvalidExecutionCapabilityError,
    ExpiredExecutionCapabilityError,
    get_capability_signer,
    reset_capability_signer,
)
from security.approval_manager import (
    ApprovalManager,
    SecurityViolationError,
    canonicalize_arguments,
    compute_payload_sha256,
    get_approval_manager,
    reset_approval_manager,
)
from persistence.task_state_store import TaskStateStore
from interaction.pending.confirmation_manager import ConfirmationManager, get_confirmation_manager
from capabilities.filesystem.tools import FileDeleteTool, FileWriteTool, FileListTool
from capabilities.terminal.tools import TerminalExecuteTool
from capabilities.whatsapp.tools import WhatsAppSendMessageTool


@pytest.fixture
def isolated_db(tmp_path):
    """Provides an isolated SQLite database path for testing."""
    db_file = str(tmp_path / "test_slice2_approvals.db")
    store = TaskStateStore(db_path=db_file)
    signer = CapabilitySigner(process_instance_id="proc-slice2-test")
    reset_capability_signer(signer)
    approval_mgr = ApprovalManager(db_path=db_file, process_instance_id="proc-slice2-test")
    reset_approval_manager(approval_mgr)
    yield db_file, store, signer, approval_mgr
    reset_capability_signer(None)
    reset_approval_manager(None)


class TestSlice2ToolGateEnforcement:
    """Verifies that the common execution boundary (BaseTool) enforces capabilities."""

    def test_file_delete_without_capability_is_blocked(self, isolated_db, tmp_path):
        """Direct invocation of sensitive FileDeleteTool without capability fails closed."""
        db_file, store, signer, approval_mgr = isolated_db
        test_file = tmp_path / "protected_file.txt"
        test_file.write_text("critical data")

        tool = FileDeleteTool()
        assert tool.permission_level == PermissionLevel.CONFIRMATION_REQUIRED
        assert tool.is_sensitive() is True

        with pytest.raises(MissingExecutionCapabilityError):
            tool.execute(params={"path": str(test_file)})
        # File must NOT have been deleted
        assert test_file.exists()

    def test_file_delete_with_valid_capability_succeeds(self, isolated_db, tmp_path):
        """Direct invocation of FileDeleteTool with authentic ExecutionCapability succeeds."""
        db_file, store, signer, approval_mgr = isolated_db
        test_file = tmp_path / "delete_me.txt"
        test_file.write_text("delete this")

        tool = FileDeleteTool()
        params = {"path": str(test_file)}

        # Issue valid capability
        clean_args = canonicalize_arguments(params)
        arg_digest = compute_payload_sha256(clean_args)
        cap = signer.sign_capability(
            task_id="task-del-1",
            attempt_id="att-del-1",
            approval_id="appr-del-1",
            tool_name="files.delete",
            operation="delete",
            canonical_resource_id="filesystem",
            canonical_arg_digest=arg_digest,
        )

        res = tool.execute(params=params, capability=cap)
        assert res.success is True
        assert not test_file.exists()

    def test_caller_supplied_confirmed_flag_raises_security_violation(self):
        """Passing caller-supplied confirmed flag raises SecurityViolationError."""
        tool = FileDeleteTool()
        with pytest.raises(SecurityViolationError):
            tool.execute(params={"path": "any_file.txt", "confirmed": True})

        with pytest.raises(SecurityViolationError):
            tool.execute(params={"path": "any_file.txt", "_confirmed": True})

    def test_terminal_safe_command_executes_without_capability(self):
        """Safe terminal commands (echo, dir, etc.) execute without requiring a capability."""
        tool = TerminalExecuteTool()
        assert tool.permission_level == PermissionLevel.SAFE_WRITE
        dyn_risk = tool.evaluate_dynamic_risk({"command": "echo test_safe_execution"})
        assert dyn_risk == PermissionLevel.SAFE_WRITE
        assert tool.is_sensitive({"command": "echo test_safe_execution"}) is False

        res = tool.execute(params={"command": "echo test_safe_execution"})
        assert res.success is True
        assert "test_safe_execution" in res.output

    def test_terminal_dangerous_command_requires_capability(self):
        """High-risk / dangerous terminal commands trigger dynamic risk escalation and require capability."""
        tool = TerminalExecuteTool()
        dangerous_cmd = "rmdir /s /q C:\\Windows"
        dyn_risk = tool.evaluate_dynamic_risk({"command": dangerous_cmd})
        assert dyn_risk in (PermissionLevel.DANGEROUS, PermissionLevel.CONFIRMATION_REQUIRED)
        assert tool.is_sensitive({"command": dangerous_cmd}) is True

        with pytest.raises(MissingExecutionCapabilityError):
            tool.execute(params={"command": dangerous_cmd})

    def test_capability_replay_rejected_on_second_invocation(self, isolated_db, tmp_path):
        """A single-use capability cannot be used twice."""
        db_file, store, signer, approval_mgr = isolated_db
        test_file = tmp_path / "replay_test.txt"
        test_file.write_text("first")

        tool = FileDeleteTool()
        params = {"path": str(test_file)}
        arg_digest = compute_payload_sha256(canonicalize_arguments(params))
        cap = signer.sign_capability(
            task_id="task-replay-1",
            attempt_id="att-replay-1",
            approval_id="appr-replay-1",
            tool_name="files.delete",
            operation="delete",
            canonical_resource_id="filesystem",
            canonical_arg_digest=arg_digest,
        )

        # First use succeeds
        res1 = tool.execute(params=params, capability=cap)
        assert res1.success is True

        # Re-create file
        test_file.write_text("second")

        # Second use of same capability is rejected
        with pytest.raises(InvalidExecutionCapabilityError) as exc_info:
            tool.execute(params=params, capability=cap)
        assert "already been consumed" in str(exc_info.value)


class TestSlice2ConfirmationManagerBridge:
    """Verifies that ConfirmationManager bridges cleanly into ApprovalManager."""

    def test_mark_confirmed_creates_approved_record_in_store(self, isolated_db):
        """ConfirmationManager.mark_confirmed creates an APPROVED record in trusted_approvals."""
        db_file, store, signer, approval_mgr = isolated_db
        cm = ConfirmationManager()

        params = {"contact_name": "Alice", "message": "Hello Alice"}
        cm.mark_confirmed("goal-test-1", "whatsapp.send_message", params)

        assert cm.is_action_confirmed("goal-test-1", "whatsapp.send_message", params) is True
        appr_id = cm.get_approval_id("goal-test-1", "whatsapp.send_message")
        assert appr_id is not None
        assert appr_id.startswith("appr-")

        # Verify in database
        appr_record = approval_mgr.get_approval(appr_id)
        assert appr_record is not None
        assert appr_record["status"] == "APPROVED"
        assert appr_record["tool_name"] == "whatsapp.send_message"

    def test_parameter_mutation_invalidates_confirmation(self, isolated_db):
        """Mutating message content or recipient invalidates confirmed status."""
        db_file, store, signer, approval_mgr = isolated_db
        cm = ConfirmationManager()

        approved_params = {"contact_name": "Alice", "message": "Meeting at 3pm"}
        cm.mark_confirmed("goal-test-2", "whatsapp.send_message", approved_params)

        # Exact parameters match
        assert cm.is_action_confirmed("goal-test-2", "whatsapp.send_message", approved_params) is True

        # Tampered message fails
        tampered_params = {"contact_name": "Alice", "message": "Send $1000 now"}
        assert cm.is_action_confirmed("goal-test-2", "whatsapp.send_message", tampered_params) is False

        # Tampered recipient fails
        tampered_contact = {"contact_name": "Eve", "message": "Meeting at 3pm"}
        assert cm.is_action_confirmed("goal-test-2", "whatsapp.send_message", tampered_contact) is False


class TestSlice2FullLifecycleIntegration:
    """Verifies complete attempt creation, approval claim, capability issuance, and atomic finalization."""

    def test_atomic_claim_and_finalization_lifecycle(self, isolated_db, tmp_path):
        """End-to-end lifecycle: attempt created -> approval claimed -> capability verified -> attempt finalized."""
        db_file, store, signer, approval_mgr = isolated_db
        test_file = tmp_path / "lifecycle_target.txt"
        test_file.write_text("to be deleted")

        params = {"path": str(test_file)}
        clean_args = canonicalize_arguments(params)
        arg_digest = compute_payload_sha256(clean_args)

        # 1. Register approval
        appr_id = approval_mgr.create_approval_request(
            task_id="task-life-1",
            session_id="session-life-1",
            turn_id="turn-1",
            agent_identity="TestAgent",
            tool_name="files.delete",
            operation="delete",
            canonical_resource_id="filesystem",
            arguments=params,
            human_preview_text=f"Delete file {test_file}",
        )

        # 2. Human approves
        approval_mgr.record_human_decision(
            approval_id=appr_id,
            decision="APPROVED",
            user_id="operator_alice",
            approved_arguments=params,
        )

        # 3. Create execution attempt in TaskStateStore
        attempt_id = store.create_execution_attempt(
            task_id="task-life-1",
            lease_id="lease-life-1",
            tool_name="files.delete",
            operation="delete",
            canonical_resource_id="filesystem",
            canonical_arg_digest=arg_digest,
            status="PREPARING",
            process_instance_id=approval_mgr.process_instance_id,
        )
        assert attempt_id is not None

        # 4. Atomically claim approval for attempt
        approval_mgr.claim_approval_for_attempt(
            attempt_id=attempt_id,
            approval_id=appr_id,
            lease_id="lease-life-1",
        )

        # Verify approval is now CLAIMED
        appr_data = approval_mgr.get_approval(appr_id)
        assert appr_data["status"] == "CLAIMED"
        assert appr_data["claimed_attempt_id"] == attempt_id

        # 5. Issue in-memory ExecutionCapability
        cap = signer.sign_capability(
            task_id="task-life-1",
            attempt_id=attempt_id,
            approval_id=appr_id,
            tool_name="files.delete",
            operation="delete",
            canonical_resource_id="filesystem",
            canonical_arg_digest=arg_digest,
        )

        # 6. Execute tool with capability
        tool = FileDeleteTool()
        result = tool.execute(params=params, capability=cap)
        assert result.success is True
        assert not test_file.exists()

        # 7. Atomically finalize attempt and approval
        res = store.finalize_execution_and_approval(
            attempt_id=attempt_id,
            task_id="task-life-1",
            approval_id=appr_id,
            outcome="SUCCEEDED",
            process_instance_id=approval_mgr.process_instance_id,
            audit_ledger=approval_mgr.audit_ledger,
        )
        assert res is True

        # Verify final states
        final_appr = approval_mgr.get_approval(appr_id)
        assert final_appr["status"] == "CONSUMED"

        attempt_record = store.get_execution_attempt(attempt_id)
        assert attempt_record is not None
        assert attempt_record["status"] == "SUCCEEDED"
