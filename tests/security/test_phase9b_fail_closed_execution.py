"""
Phase 9B WP1 (GAP-04): Fail-Closed Sensitive Execution & Capability Issuance Tests.

Covers all 12 required invariants with isolated temp SQLite stores and fake adapters:
1. CapabilitySigner raises an exception -> adapter NEVER invoked.
2. ApprovalManager claim raises an exception -> adapter NEVER invoked.
3. Capability issuance returns invalid or absent capability -> adapter NEVER invoked.
4. Approval storage fails -> adapter NEVER invoked.
5. Security audit persistence fails before invocation -> adapter NEVER invoked.
6. Sensitive custom subclass handles its own capability -> enforced fail-closed & single-use.
7. Approval binding mismatch (resource / payload) -> adapter NEVER invoked.
8. Replayed approval -> adapter NEVER invoked.
9. Concurrent competing approval claims -> at most one executes.
10. Authorized execution succeeds exactly once with consumed approval & audit entry.
11. Read-only permitted tool execution remains functional without approval.
12. Failure after possible invocation preserves OUTCOME_UNKNOWN uncertainty.
Plus: Idempotency/request cache cannot bypass sensitive authorization.
"""

from concurrent.futures import ThreadPoolExecutor
import sqlite3
from typing import Any, Dict, Optional
from unittest.mock import MagicMock, patch

import pytest

from contracts.action_result import ActionResult, ExecutionStatus
from contracts.schemas import PermissionLevel, ToolParameter, ToolSchema
from execution.tools.base import BaseTool
from interaction.pending.confirmation_manager import ConfirmationManager, get_confirmation_manager, reset_confirmation_manager
from interaction.sessions.context import TaskContext
from persistence.task_state_store import TaskStateStore
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.registry import ToolRegistry
from contracts.action_schema import ToolCallRequest
from security.approval_manager import (
    ApprovalManager,
    canonicalize_arguments,
    compute_payload_sha256,
    reset_approval_manager,
)
from security.audit_ledger import SecurityAuditLedger
from security.capability import (
    CapabilitySigner,
    MissingExecutionCapabilityError,
    reset_capability_signer,
)


class FakeSensitiveAdapterTool(BaseTool):
    """Controlled fake sensitive adapter tracking exact _do_execute invocations."""

    def __init__(self, name: str = "files.delete", permission_level: PermissionLevel = PermissionLevel.CONFIRMATION_REQUIRED):
        super().__init__(
            name=name,
            description="Fake sensitive tool for WP1 fail-closed tests",
            input_schema=ToolSchema(
                name=name,
                description="Fake sensitive schema",
                parameters={"path": ToolParameter(name="path", type_name="string", required=True)},
            ),
            permission_level=permission_level,
        )
        self.invocation_count = 0
        self.raise_on_execute: Optional[Exception] = None
        self.return_status: Optional[ExecutionStatus] = None

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        self.invocation_count += 1
        if self.raise_on_execute is not None:
            raise self.raise_on_execute
        res = ActionResult.execution_success(
            action=self.name,
            message=f"Executed {self.name}",
            data={"path": params.get("path")},
            tool_name=self.name,
        )
        if self.return_status is not None:
            res.status = self.return_status
            res.execution_status = self.return_status.value
            res.success = False
        return res


class CustomCapabilitySubclassTool(BaseTool):
    """
    Sensitive custom subclass accepting capability in _do_execute WITHOUT calling verify_capability itself.
    Verifies BaseTool + ToolCallingLayer still enforce capability presence, HMAC/binding, and single-use.
    """

    def __init__(self, name: str = "custom.sensitive_op"):
        super().__init__(
            name=name,
            description="Custom subclass taking capability parameter",
            input_schema=ToolSchema(
                name=name,
                description="Custom schema",
                parameters={"path": ToolParameter(name="path", type_name="string", required=True)},
            ),
            permission_level=PermissionLevel.CONFIRMATION_REQUIRED,
        )
        self.invocation_count = 0

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
        capability: Optional[Any] = None,
    ) -> ActionResult:
        self.invocation_count += 1
        return ActionResult.execution_success(
            action=self.name,
            data={"path": params.get("path"), "saw_cap": capability is not None},
            tool_name=self.name,
        )


class FakeReadOnlyTool(BaseTool):
    """Safe read-only tool verifying non-sensitive path remains functional."""

    def __init__(self):
        super().__init__(
            name="files.read_meta",
            description="Read-only metadata probe",
            input_schema=ToolSchema(
                name="files.read_meta",
                description="Read-only schema",
                parameters={"path": ToolParameter(name="path", type_name="string", required=True)},
            ),
            permission_level=PermissionLevel.READ_ONLY,
        )
        self.invocation_count = 0

    def _do_execute(self, params: Dict[str, Any], context=None, cancellation_token=None) -> ActionResult:
        self.invocation_count += 1
        return ActionResult.execution_success(
            action=self.name,
            data={"path": params.get("path"), "ok": True},
            tool_name=self.name,
        )


@pytest.fixture
def isolated_security_env(tmp_path, monkeypatch):
    db_file = str(tmp_path / "phase9b_wp1.db")
    store = TaskStateStore(db_path=db_file)
    monkeypatch.setattr(TaskStateStore, "_instance", store)

    proc_id = "proc-phase9b-wp1"
    signer = CapabilitySigner(process_instance_id=proc_id)
    reset_capability_signer(signer)

    ledger = SecurityAuditLedger()
    am = ApprovalManager(db_path=db_file, process_instance_id=proc_id, audit_ledger=ledger)
    reset_approval_manager(am)

    cm = ConfirmationManager()
    reset_confirmation_manager(cm)

    sensitive_tool = FakeSensitiveAdapterTool()
    custom_tool = CustomCapabilitySubclassTool()
    readonly_tool = FakeReadOnlyTool()

    reg = ToolRegistry()
    reg.register(sensitive_tool)
    reg.register(custom_tool)
    reg.register(readonly_tool)

    layer = ToolCallingLayer(registry=reg)
    yield db_file, store, signer, am, cm, layer, sensitive_tool, custom_tool, readonly_tool
    reset_confirmation_manager()
    reset_approval_manager(None)
    reset_capability_signer(None)


def _create_and_approve(am: ApprovalManager, cm: ConfirmationManager, task_id: str, tool_name: str, args: Dict[str, Any]):
    clean_args = {k: v for k, v in args.items() if not str(k).startswith("_")}
    op = tool_name.split(".", 1)[1] if "." in tool_name else tool_name
    res_id = str(clean_args.get("path") or clean_args.get("file_path") or tool_name)
    appr_id = am.create_approval_request(
        task_id=task_id,
        session_id="sess_wp1",
        turn_id="turn_wp1",
        agent_identity="Planner",
        tool_name=tool_name,
        operation=op,
        canonical_resource_id=res_id,
        arguments=clean_args,
        human_preview_text=f"Approve {tool_name}",
    )
    am.record_human_decision(appr_id, decision="APPROVED", user_id="operator", approved_arguments=clean_args)
    cm.mark_confirmed(task_id, tool_name, clean_args, approval_id=appr_id)
    return appr_id


def test_01_capability_signer_exception_fails_closed(isolated_security_env, monkeypatch):
    _, _, signer, am, cm, layer, tool, _, _ = isolated_security_env
    args = {"path": "/workspace/secret.txt"}
    _create_and_approve(am, cm, "task_01", tool.name, args)

    monkeypatch.setattr(signer, "sign_capability", MagicMock(side_effect=RuntimeError("HSM/signer failure")))
    req = ToolCallRequest(call_id="c1", tool_name=tool.name, arguments=args, task_id="task_01")
    res = layer.execute_call(req, context=TaskContext(task_id="task_01"))

    assert res.success is False
    assert tool.invocation_count == 0


def test_02_approval_claim_exception_fails_closed(isolated_security_env, monkeypatch):
    _, _, _, am, cm, layer, tool, _, _ = isolated_security_env
    args = {"path": "/workspace/target.txt"}
    _create_and_approve(am, cm, "task_02", tool.name, args)

    monkeypatch.setattr(am, "claim_approval_for_attempt", MagicMock(side_effect=RuntimeError("Claim rejected")))
    req = ToolCallRequest(call_id="c2", tool_name=tool.name, arguments=args, task_id="task_02")
    res = layer.execute_call(req, context=TaskContext(task_id="task_02"))

    assert res.success is False
    assert tool.invocation_count == 0


def test_03_invalid_or_none_capability_issued_fails_closed(isolated_security_env, monkeypatch):
    _, _, signer, am, cm, layer, tool, _, _ = isolated_security_env
    args = {"path": "/workspace/none_cap.txt"}
    _create_and_approve(am, cm, "task_03", tool.name, args)

    monkeypatch.setattr(signer, "sign_capability", MagicMock(return_value=None))
    req = ToolCallRequest(call_id="c3", tool_name=tool.name, arguments=args, task_id="task_03")
    res = layer.execute_call(req, context=TaskContext(task_id="task_03"))

    assert res.success is False
    assert tool.invocation_count == 0


def test_04_approval_storage_failure_fails_closed(isolated_security_env, monkeypatch):
    _, store, _, am, cm, layer, tool, _, _ = isolated_security_env
    args = {"path": "/workspace/db_fail.txt"}
    _create_and_approve(am, cm, "task_04", tool.name, args)

    monkeypatch.setattr(store, "record_capability_issued", MagicMock(side_effect=RuntimeError("SQLite write failure")))
    req = ToolCallRequest(call_id="c4", tool_name=tool.name, arguments=args, task_id="task_04")
    res = layer.execute_call(req, context=TaskContext(task_id="task_04"))

    assert res.success is False
    assert tool.invocation_count == 0


def test_05_audit_persistence_failure_before_invocation_fails_closed(isolated_security_env, monkeypatch):
    _, _, _, am, cm, layer, tool, _, _ = isolated_security_env
    args = {"path": "/workspace/audit_fail.txt"}
    _create_and_approve(am, cm, "task_05", tool.name, args)

    monkeypatch.setattr(am.audit_ledger, "append_entry_in_tx", MagicMock(side_effect=RuntimeError("Audit disk full")))
    req = ToolCallRequest(call_id="c5", tool_name=tool.name, arguments=args, task_id="task_05")
    res = layer.execute_call(req, context=TaskContext(task_id="task_05"))

    assert res.success is False
    assert tool.invocation_count == 0


def test_06_custom_capability_subclass_cannot_bypass_gate(isolated_security_env):
    _, _, signer, am, cm, layer, _, custom_tool, _ = isolated_security_env
    args = {"path": "/workspace/custom.txt"}

    # Direct invocation without capability must raise MissingExecutionCapabilityError even though subclass accepts capability
    with pytest.raises(MissingExecutionCapabilityError):
        custom_tool.execute(params=args, capability=None)
    assert custom_tool.invocation_count == 0

    # CallingLayer authorized execution succeeds once
    _create_and_approve(am, cm, "task_06", custom_tool.name, args)
    req = ToolCallRequest(call_id="c6", tool_name=custom_tool.name, arguments=args, task_id="task_06")
    res = layer.execute_call(req, context=TaskContext(task_id="task_06"))
    assert res.success is True
    assert res.data.get("saw_cap") is True
    assert custom_tool.invocation_count == 1


def test_07_approval_binding_mismatch_fails_closed(isolated_security_env):
    _, _, _, am, cm, layer, tool, _, _ = isolated_security_env
    approved_args = {"path": "/workspace/approved.txt"}
    _create_and_approve(am, cm, "task_07", tool.name, approved_args)

    tampered_args = {"path": "/workspace/other_critical.txt"}
    req = ToolCallRequest(call_id="c7", tool_name=tool.name, arguments=tampered_args, task_id="task_07")
    res = layer.execute_call(req, context=TaskContext(task_id="task_07"))

    assert res.success is False
    assert tool.invocation_count == 0


def test_08_replayed_approval_and_cache_cannot_bypass_authorization(isolated_security_env):
    _, _, _, am, cm, layer, tool, _, _ = isolated_security_env
    args = {"path": "/workspace/once.txt"}
    appr_id = _create_and_approve(am, cm, "task_08", tool.name, args)

    req1 = ToolCallRequest(
        call_id="c8_1",
        request_id="req_replay",
        idempotency_key="idem_replay",
        tool_name=tool.name,
        arguments=args,
        task_id="task_08",
    )
    res1 = layer.execute_call(req1, context=TaskContext(task_id="task_08"))
    assert res1.success is True
    assert tool.invocation_count == 1
    assert am.get_approval(appr_id)["status"] == "CONSUMED"

    # Re-presenting the same request_id/idempotency_key/approval_id must NEVER bypass or re-execute
    req2 = ToolCallRequest(
        call_id="c8_2",
        request_id="req_replay",
        idempotency_key="idem_replay",
        tool_name=tool.name,
        arguments=args,
        task_id="task_08",
    )
    res2 = layer.execute_call(req2, context=TaskContext(task_id="task_08", metadata={"approval_id": appr_id}))
    assert res2.success is False
    assert tool.invocation_count == 1


def test_09_concurrent_competing_claims_execute_at_most_once(isolated_security_env):
    _, _, _, am, cm, layer, tool, _, _ = isolated_security_env
    args = {"path": "/workspace/race.txt"}
    appr_id = _create_and_approve(am, cm, "task_09", tool.name, args)

    def attempt_exec(idx: int):
        req = ToolCallRequest(
            call_id=f"c9_{idx}",
            tool_name=tool.name,
            arguments=args,
            task_id="task_09",
        )
        return layer.execute_call(req, context=TaskContext(task_id="task_09", metadata={"approval_id": appr_id}))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt_exec, [1, 2]))

    assert sum(1 for r in results if r.success) == 1
    assert sum(1 for r in results if not r.success) == 1
    assert tool.invocation_count == 1


def test_10_authorized_execution_succeeds_exactly_once_with_audit(isolated_security_env):
    _, store, _, am, cm, layer, tool, _, _ = isolated_security_env
    args = {"path": "/workspace/authorized.txt"}
    appr_id = _create_and_approve(am, cm, "task_10", tool.name, args)

    req = ToolCallRequest(call_id="c10", tool_name=tool.name, arguments=args, task_id="task_10")
    res = layer.execute_call(req, context=TaskContext(task_id="task_10"))

    assert res.success is True
    assert tool.invocation_count == 1
    assert am.get_approval(appr_id)["status"] == "CONSUMED"
    attempt = store.get_execution_attempt(res["attempt_id"])
    assert attempt is not None
    assert attempt["status"] == "SUCCEEDED"
    with sqlite3.connect(store.db_path) as conn:
        assert am.audit_ledger.verify_audit_ledger_integrity(conn) == (True, None)


def test_11_readonly_tool_executes_without_approval(isolated_security_env):
    _, _, _, _, _, layer, _, _, readonly_tool = isolated_security_env
    req = ToolCallRequest(
        call_id="c11",
        tool_name=readonly_tool.name,
        arguments={"path": "/workspace/readme.md"},
        task_id="task_11",
    )
    res = layer.execute_call(req, context=TaskContext(task_id="task_11"))
    assert res.success is True
    assert readonly_tool.invocation_count == 1


def test_12_failure_after_invoking_preserves_outcome_unknown(isolated_security_env):
    _, store, _, am, cm, layer, tool, _, _ = isolated_security_env
    args = {"path": "/workspace/crash_mid_call.txt"}
    appr_id = _create_and_approve(am, cm, "task_12", tool.name, args)

    tool.raise_on_execute = RuntimeError("Socket closed mid-request after write")
    req = ToolCallRequest(call_id="c12", tool_name=tool.name, arguments=args, task_id="task_12")
    res = layer.execute_call(req, context=TaskContext(task_id="task_12"))

    assert res.success is False
    assert tool.invocation_count == 1
    assert res.execution_status == "OUTCOME_UNKNOWN"
    assert res.error_code == "OUTCOME_UNKNOWN"
    assert am.get_approval(appr_id)["status"] == "FAILED_EXECUTION"
