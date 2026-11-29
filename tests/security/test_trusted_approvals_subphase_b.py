"""
SAM Phase 7A Subphase B: Trusted Approval Security Integration & Verification.
tests/security/test_trusted_approvals_subphase_b.py

Comprehensive 24-point adversarial test suite verifying:
1. Direct tool execution bypass prevention.
2. Capability replay prevention.
3. Parameter mutation detection.
4. Tool mismatch rejection.
5. Action/operation mismatch rejection.
6. Resource mismatch rejection.
7. Attempt mismatch rejection.
8. Process-instance mismatch rejection.
9. Monotonic TTL expiration enforcement.
10. Process restart during PENDING approval recovery.
11. Process restart during CLAIMED approval recovery.
12. Process restart during INVOKING attempt recovery.
13. Process restart during PREPARING attempt recovery.
14. Process restart during CAPABILITY_ISSUED attempt recovery.
15. Unconfirmed execution halt (WAITING_FOR_CONFIRMATION).
16. Untrusted caller confirmation flags rejection.
17. Concurrent claim race condition handling.
18. Concurrent finalization race condition handling.
19. Lease mismatch rejection.
20. In-memory bypass prevention in ConfirmationManager.
21. Desktop REST resolution flow.
22. Desktop WebSocket resolution flow.
23. Dynamic risk evaluation across filesystem, terminal, and WhatsApp adapters.
24. Audit ledger integrity with tamper-evident SHA-256 hash chaining.
"""

import concurrent.futures
import json
import os
import sqlite3
import threading
import time
from typing import Dict, Any
import pytest
from starlette.testclient import TestClient

from contracts.action_result import ActionResult, ExecutionStatus
from contracts.action_schema import StructuredAction
from contracts.schemas import PermissionLevel
from execution.tools.base import BaseTool
from interaction.pending.confirmation_manager import ConfirmationManager, get_confirmation_manager, reset_confirmation_manager
from persistence.task_state_store import TaskStateStore, get_task_state_store
from capabilities.filesystem.tools import FileDeleteTool, FileWriteTool
from capabilities.terminal.tools import TerminalExecuteTool
from capabilities.whatsapp.tools import WhatsAppSendMessageTool
from execution.tools.calling_layer import ToolCallingLayer
from bootstrap.capabilities import create_default_tool_registry
from security.approval_manager import (
    ApprovalManager,
    ApprovalNotFoundError,
    AttemptNotFoundError,
    InvalidApprovalStateError,
    InvalidAttemptStateError,
    LeaseMismatchError,
    ProcessInstanceMismatchError,
    SecurityViolationError,
    canonicalize_arguments,
    compute_payload_sha256,
    get_approval_manager,
    reset_approval_manager,
)
from security.audit_ledger import SecurityAuditLedger
from security.capability import (
    CapabilitySigner,
    ExecutionCapability,
    ExpiredExecutionCapabilityError,
    InvalidExecutionCapabilityError,
    MissingExecutionCapabilityError,
    get_capability_signer,
    reset_capability_signer,
)
from server.app import create_app
from server.auth import set_session_token


@pytest.fixture
def subphase_b_env(tmp_path):
    """Provides an isolated environment with temporary database and clean singletons."""
    db_file = str(tmp_path / "subphase_b_security.db")
    proc_id = "proc-subphase-b-test"

    store = TaskStateStore(db_path=db_file)
    TaskStateStore.set_instance(store)

    signer = CapabilitySigner(process_instance_id=proc_id)
    reset_capability_signer(signer)

    am = ApprovalManager(db_path=db_file, process_instance_id=proc_id)
    reset_approval_manager(am)

    cm = ConfirmationManager()
    reset_confirmation_manager(cm)

    yield {
        "db_path": db_file,
        "proc_id": proc_id,
        "store": store,
        "signer": signer,
        "am": am,
        "cm": cm,
        "tmp_path": tmp_path,
    }

    reset_capability_signer(None)
    reset_approval_manager(None)
    reset_confirmation_manager(None)


# ---------------------------------------------------------------------------
# Test 1: Direct Tool Execution Bypass Prevention
# ---------------------------------------------------------------------------
def test_01_direct_tool_execution_bypass_rejected(subphase_b_env):
    """Verifies direct invocation of sensitive tool adapters without capability is rejected."""
    env = subphase_b_env
    del_tool = FileDeleteTool()
    del_tool.signer = env["signer"]

    with pytest.raises(MissingExecutionCapabilityError):
        del_tool.execute(params={"path": "important.txt"})

    write_tool = FileWriteTool()
    write_tool.signer = env["signer"]
    existing_file = env["tmp_path"] / "existing.txt"
    existing_file.write_text("orig", encoding="utf-8")

    with pytest.raises(MissingExecutionCapabilityError):
        write_tool.execute(params={"file_path": str(existing_file), "content": "overwrite"})

    term_tool = TerminalExecuteTool()
    term_tool.signer = env["signer"]
    with pytest.raises(MissingExecutionCapabilityError):
        term_tool.execute(params={"command": "rm -rf /"})


# ---------------------------------------------------------------------------
# Test 2: Capability Replay Prevention
# ---------------------------------------------------------------------------
def test_02_capability_replay_rejected(subphase_b_env):
    """Verifies that a signed capability can only be consumed once."""
    env = subphase_b_env
    target = env["tmp_path"] / "replay_target.txt"
    target.write_text("delete_me", encoding="utf-8")

    signer = env["signer"]
    args = {"path": str(target), "recursive": False}
    canonical_args = canonicalize_arguments(args)
    digest = compute_payload_sha256(canonical_args)

    cap = signer.sign_capability(
        task_id="task-replay",
        attempt_id="att-replay-1",
        approval_id="appr-replay-1",
        tool_name="files.delete",
        operation="delete",
        canonical_resource_id=str(target),
        canonical_arg_digest=digest,
    )

    del_tool = FileDeleteTool()
    del_tool.signer = signer

    # First invocation succeeds
    res1 = del_tool.execute(
        params=args,
        capability=cap,
        attempt_id="att-replay-1",
        operation="delete",
        canonical_resource_id=str(target),
    )
    assert res1.success is True

    # Replay of the consumed capability fails
    target.write_text("delete_me_again", encoding="utf-8")
    with pytest.raises(InvalidExecutionCapabilityError) as exc_info:
        del_tool.execute(
            params=args,
            capability=cap,
            attempt_id="att-replay-1",
            operation="delete",
            canonical_resource_id=str(target),
        )
    assert "already been consumed" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Test 3: Parameter Mutation Detection
# ---------------------------------------------------------------------------
def test_03_parameter_mutation_rejected(subphase_b_env):
    """Verifies that tampering with arguments after capability issuance fails HMAC check."""
    env = subphase_b_env
    signer = env["signer"]
    original_args = {"path": "file_alpha.txt", "recursive": False}
    digest = compute_payload_sha256(canonicalize_arguments(original_args))

    cap = signer.sign_capability(
        task_id="task-mutation",
        attempt_id="att-mutation-1",
        approval_id="appr-mutation-1",
        tool_name="files.delete",
        operation="delete",
        canonical_resource_id="file_alpha.txt",
        canonical_arg_digest=digest,
    )

    del_tool = FileDeleteTool()
    del_tool.signer = signer

    # Tampered arguments
    tampered_args = {"path": "file_tampered.txt", "recursive": False}
    with pytest.raises(InvalidExecutionCapabilityError) as exc_info:
        del_tool.execute(
            params=tampered_args,
            capability=cap,
            attempt_id="att-mutation-1",
            operation="delete",
            canonical_resource_id="file_alpha.txt",
        )
    assert "digest mismatch" in str(exc_info.value).lower()


# ---------------------------------------------------------------------------
# Test 4: Tool Mismatch Rejection
# ---------------------------------------------------------------------------
def test_04_tool_mismatch_rejected(subphase_b_env):
    """Verifies that presenting a capability issued for Tool A to Tool B is rejected."""
    env = subphase_b_env
    signer = env["signer"]
    args = {"path": "file.txt"}
    digest = compute_payload_sha256(canonicalize_arguments(args))

    cap = signer.sign_capability(
        task_id="task-tool-mismatch",
        attempt_id="att-tm-1",
        approval_id="appr-tm-1",
        tool_name="files.other",
        operation="delete",
        canonical_resource_id="file.txt",
        canonical_arg_digest=digest,
    )

    del_tool = FileDeleteTool()
    del_tool.signer = signer
    with pytest.raises(InvalidExecutionCapabilityError) as exc_info:
        del_tool.execute(
            params={"path": "file.txt"},
            capability=cap,
            attempt_id="att-tm-1",
            operation="delete",
            canonical_resource_id="file.txt",
        )
    assert "tool_name mismatch" in str(exc_info.value).lower()


# ---------------------------------------------------------------------------
# Test 5: Action/Operation Mismatch Rejection
# ---------------------------------------------------------------------------
def test_05_operation_mismatch_rejected(subphase_b_env):
    """Verifies that presenting a capability for operation 'read' to operation 'delete' fails."""
    env = subphase_b_env
    signer = env["signer"]
    args = {"path": "data.txt"}
    digest = compute_payload_sha256(canonicalize_arguments(args))

    cap = signer.sign_capability(
        task_id="task-op-mismatch",
        attempt_id="att-op-1",
        approval_id="appr-op-1",
        tool_name="files.delete",
        operation="read",
        canonical_resource_id="data.txt",
        canonical_arg_digest=digest,
    )

    del_tool = FileDeleteTool()
    del_tool.signer = signer
    with pytest.raises(InvalidExecutionCapabilityError) as exc_info:
        del_tool.execute(
            params=args,
            capability=cap,
            attempt_id="att-op-1",
            operation="delete",
            canonical_resource_id="data.txt",
        )
    assert "operation mismatch" in str(exc_info.value).lower()


# ---------------------------------------------------------------------------
# Test 6: Resource Mismatch Rejection
# ---------------------------------------------------------------------------
def test_06_resource_mismatch_rejected(subphase_b_env):
    """Verifies that presenting a capability signed for Resource A to Resource B fails."""
    env = subphase_b_env
    signer = env["signer"]
    args = {"path": "safe.txt"}
    digest = compute_payload_sha256(canonicalize_arguments(args))

    cap = signer.sign_capability(
        task_id="task-res-mismatch",
        attempt_id="att-res-1",
        approval_id="appr-res-1",
        tool_name="files.delete",
        operation="delete",
        canonical_resource_id="safe.txt",
        canonical_arg_digest=digest,
    )

    del_tool = FileDeleteTool()
    del_tool.signer = signer
    with pytest.raises(InvalidExecutionCapabilityError) as exc_info:
        del_tool.execute(
            params=args,
            capability=cap,
            attempt_id="att-res-1",
            operation="delete",
            canonical_resource_id="secret.txt",
        )
    assert "canonical_resource_id mismatch" in str(exc_info.value).lower()


# ---------------------------------------------------------------------------
# Test 7: Attempt Mismatch Rejection
# ---------------------------------------------------------------------------
def test_07_attempt_mismatch_rejected(subphase_b_env):
    """Verifies that executing Attempt B with capability bound to Attempt A fails."""
    env = subphase_b_env
    signer = env["signer"]
    args = {"path": "file.txt"}
    digest = compute_payload_sha256(canonicalize_arguments(args))

    cap = signer.sign_capability(
        task_id="task-att-mismatch",
        attempt_id="att-alpha",
        approval_id="appr-alpha",
        tool_name="files.delete",
        operation="delete",
        canonical_resource_id="file.txt",
        canonical_arg_digest=digest,
    )

    del_tool = FileDeleteTool()
    del_tool.signer = signer
    with pytest.raises(InvalidExecutionCapabilityError) as exc_info:
        del_tool.execute(
            params=args,
            capability=cap,
            attempt_id="att-beta",
            operation="delete",
            canonical_resource_id="file.txt",
        )
    assert "attempt_id mismatch" in str(exc_info.value).lower()


# ---------------------------------------------------------------------------
# Test 8: Process-Instance Mismatch Rejection
# ---------------------------------------------------------------------------
def test_08_process_instance_mismatch_rejected(subphase_b_env):
    """Verifies that a capability signed by a dead process instance is rejected by live process."""
    dead_signer = CapabilitySigner(process_instance_id="proc-dead-999")
    live_signer = subphase_b_env["signer"]

    args = {"path": "data.txt"}
    digest = compute_payload_sha256(canonicalize_arguments(args))

    dead_cap = dead_signer.sign_capability(
        task_id="task-proc-mismatch",
        attempt_id="att-proc-1",
        approval_id="appr-proc-1",
        tool_name="files.delete",
        operation="delete",
        canonical_resource_id="data.txt",
        canonical_arg_digest=digest,
    )

    del_tool = FileDeleteTool()
    del_tool.signer = live_signer
    with pytest.raises(InvalidExecutionCapabilityError) as exc_info:
        del_tool.execute(
            params=args,
            capability=dead_cap,
            attempt_id="att-proc-1",
            operation="delete",
            canonical_resource_id="data.txt",
        )
    assert "process_instance_id" in str(exc_info.value).lower()


# ---------------------------------------------------------------------------
# Test 9: Expired Capability Rejection
# ---------------------------------------------------------------------------
def test_09_expired_capability_rejected(subphase_b_env):
    """Verifies that a capability is rejected once its monotonic TTL expires."""
    signer = subphase_b_env["signer"]
    args = {"path": "data.txt"}
    digest = compute_payload_sha256(canonicalize_arguments(args))

    short_lived_cap = signer.sign_capability(
        task_id="task-exp",
        attempt_id="att-exp-1",
        approval_id="appr-exp-1",
        tool_name="files.delete",
        operation="delete",
        canonical_resource_id="data.txt",
        canonical_arg_digest=digest,
        ttl_seconds=0.01,
    )

    time.sleep(0.05)
    del_tool = FileDeleteTool()
    del_tool.signer = signer
    with pytest.raises(ExpiredExecutionCapabilityError) as exc_info:
        del_tool.execute(
            params=args,
            capability=short_lived_cap,
            attempt_id="att-exp-1",
            operation="delete",
            canonical_resource_id="data.txt",
        )
    assert "expired" in str(exc_info.value).lower()


# ---------------------------------------------------------------------------
# Test 10: Process Restart during PENDING Approval
# ---------------------------------------------------------------------------
def test_10_process_restart_during_pending_approval(subphase_b_env):
    """Verifies startup crash recovery sweep transitions stale PENDING approvals to REVOKED."""
    db_path = subphase_b_env["db_path"]
    old_am = ApprovalManager(db_path=db_path, process_instance_id="proc-crashed-old")
    appr_id = old_am.create_pending_approval(
        task_id="task-crash-1",
        session_id="s1",
        turn_id="t1",
        agent_identity="agent",
        tool_name="files.delete",
        operation="delete",
        canonical_resource_id="dead.txt",
        arguments={"path": "dead.txt"},
        human_preview_text="Delete dead file",
    )

    # Launch new process instance
    new_am = ApprovalManager(db_path=db_path, process_instance_id="proc-fresh-new")
    stats = new_am.startup_crash_recovery_sweep()

    assert stats["revoked_approvals"] >= 1
    rec = new_am.get_approval(appr_id)
    assert rec["status"] == "REVOKED"


# ---------------------------------------------------------------------------
# Test 11: Process Restart during CLAIMED Approval
# ---------------------------------------------------------------------------
def test_11_process_restart_during_claimed_approval(subphase_b_env):
    """Verifies startup crash recovery sweep transitions interrupted CLAIMED approvals to FAILED_EXECUTION."""
    db_path = subphase_b_env["db_path"]
    old_am = ApprovalManager(db_path=db_path, process_instance_id="proc-crashed-claimed")
    store = subphase_b_env["store"]

    appr_id = old_am.create_pending_approval(
        task_id="task-crash-2",
        session_id="s1",
        turn_id="t1",
        agent_identity="agent",
        tool_name="files.delete",
        operation="delete",
        canonical_resource_id="claimed.txt",
        arguments={"path": "claimed.txt"},
        human_preview_text="Delete claimed file",
    )
    old_am.record_human_decision(approval_id=appr_id, decision="APPROVED", user_id="admin")

    att_id = store.create_execution_attempt(
        task_id="task-crash-2",
        tool_name="files.delete",
        operation="delete",
        canonical_resource_id="claimed.txt",
        canonical_arg_digest=compute_payload_sha256(canonicalize_arguments({"path": "claimed.txt"})),
        lease_id="lease-crash-2",
        process_instance_id="proc-crashed-claimed",
    )
    old_am.claim_approval_for_attempt(
        attempt_id=att_id,
        approval_id=appr_id,
        lease_id="lease-crash-2",
    )

    # Launch new process and sweep
    new_am = ApprovalManager(db_path=db_path, process_instance_id="proc-live-new")
    stats = new_am.startup_crash_recovery_sweep()

    assert stats["failed_execution_approvals"] >= 1
    rec = new_am.get_approval(appr_id)
    assert rec["status"] == "FAILED_EXECUTION"


# ---------------------------------------------------------------------------
# Test 12: Process Restart during INVOKING Attempt
# ---------------------------------------------------------------------------
def test_12_process_restart_during_invoking_attempt(subphase_b_env):
    """Verifies startup crash recovery sweep transitions interrupted INVOKING attempts to OUTCOME_UNKNOWN."""
    db_path = subphase_b_env["db_path"]
    store = subphase_b_env["store"]

    att_id = store.create_execution_attempt(
        task_id="task-crash-invoking",
        tool_name="files.delete",
        operation="delete",
        canonical_resource_id="invoking.txt",
        canonical_arg_digest=compute_payload_sha256(canonicalize_arguments({"path": "invoking.txt"})),
        lease_id="lease-inv",
        status="CAPABILITY_ISSUED",
        process_instance_id="proc-crash-inv",
    )
    store.record_invoking_boundary(attempt_id=att_id, process_instance_id="proc-crash-inv")

    new_am = ApprovalManager(db_path=db_path, process_instance_id="proc-live-sweep")
    stats = new_am.startup_crash_recovery_sweep()

    assert stats["outcome_unknown_attempts"] >= 1
    att = store.get_execution_attempt(att_id)
    assert att["status"] == "OUTCOME_UNKNOWN"


# ---------------------------------------------------------------------------
# Test 13: Process Restart during PREPARING Attempt
# ---------------------------------------------------------------------------
def test_13_process_restart_during_preparing_attempt(subphase_b_env):
    """Verifies startup crash recovery sweep transitions interrupted PREPARING attempts to FAILED."""
    db_path = subphase_b_env["db_path"]
    store = subphase_b_env["store"]

    att_id = store.create_execution_attempt(
        task_id="task-crash-prep",
        tool_name="files.delete",
        operation="delete",
        canonical_resource_id="prep.txt",
        canonical_arg_digest=compute_payload_sha256(canonicalize_arguments({"path": "prep.txt"})),
        lease_id="lease-prep",
        status="PREPARING",
        process_instance_id="proc-crash-prep",
    )

    new_am = ApprovalManager(db_path=db_path, process_instance_id="proc-live-sweep-2")
    stats = new_am.startup_crash_recovery_sweep()

    assert stats["failed_attempts"] >= 1
    att = store.get_execution_attempt(att_id)
    assert att["status"] == "FAILED"


# ---------------------------------------------------------------------------
# Test 14: Process Restart during CAPABILITY_ISSUED Attempt
# ---------------------------------------------------------------------------
def test_14_process_restart_during_capability_issued_attempt(subphase_b_env):
    """Verifies startup crash recovery sweep transitions interrupted CAPABILITY_ISSUED attempts to FAILED."""
    db_path = subphase_b_env["db_path"]
    store = subphase_b_env["store"]

    att_id = store.create_execution_attempt(
        task_id="task-crash-cap",
        tool_name="files.delete",
        operation="delete",
        canonical_resource_id="cap.txt",
        canonical_arg_digest=compute_payload_sha256(canonicalize_arguments({"path": "cap.txt"})),
        lease_id="lease-cap",
        status="PREPARING",
        process_instance_id="proc-crash-cap",
    )
    store.record_capability_issued(
        attempt_id=att_id,
        capability_id="cap-xyz",
        capability_token_hash="hash123",
        capability_expires_at_utc=time.time() + 300,
        process_instance_id="proc-crash-cap",
    )

    new_am = ApprovalManager(db_path=db_path, process_instance_id="proc-live-sweep-3")
    stats = new_am.startup_crash_recovery_sweep()

    assert stats["failed_attempts"] >= 1
    att = store.get_execution_attempt(att_id)
    assert att["status"] == "FAILED"


# ---------------------------------------------------------------------------
# Test 15: Unconfirmed Execution Halt
# ---------------------------------------------------------------------------
def test_15_unconfirmed_execution_halts_waiting_for_confirmation(subphase_b_env):
    """Verifies sensitive tool execution halts closed with WAITING_FOR_CONFIRMATION when unconfirmed."""
    registry = create_default_tool_registry()
    calling_layer = ToolCallingLayer(registry=registry)

    action = StructuredAction(
        tool="files.delete",
        operation="delete",
        arguments={"path": "important_file.txt"},
        task_id="task-unconfirmed-1",
    )

    res = calling_layer.execute_action(action)
    assert res.success is False
    assert res.execution_status == "WAITING_FOR_CONFIRMATION"

    cm = subphase_b_env["cm"]
    pending = cm.get_pending()
    assert pending is not None
    assert pending.goal_id == "task-unconfirmed-1"
    assert pending.action_name == "files.delete"
    assert pending.approval_id is not None


# ---------------------------------------------------------------------------
# Test 16: Untrusted Caller Confirmation Flags Rejected
# ---------------------------------------------------------------------------
def test_16_untrusted_caller_confirmation_flags_rejected(subphase_b_env):
    """Verifies that passing confirmed=True or _confirmed=True in parameters raises SecurityViolationError."""
    del_tool = FileDeleteTool()
    del_tool.signer = subphase_b_env["signer"]

    with pytest.raises(SecurityViolationError) as exc_info:
        del_tool.execute(params={"path": "file.txt", "confirmed": True})
    assert "Untrusted caller confirmation flag" in str(exc_info.value)

    with pytest.raises(SecurityViolationError) as exc_info2:
        del_tool.execute(params={"path": "file.txt", "_confirmed": True})
    assert "Untrusted caller confirmation flag" in str(exc_info2.value)


# ---------------------------------------------------------------------------
# Test 17: Concurrent Claim Race
# ---------------------------------------------------------------------------
def test_17_concurrent_claim_race_exactly_one_succeeds(subphase_b_env):
    """Verifies that simultaneous attempts to claim the same approval result in exactly one winner."""
    am = subphase_b_env["am"]
    store = subphase_b_env["store"]
    proc_id = subphase_b_env["proc_id"]

    args = {"path": "race.txt"}
    digest = compute_payload_sha256(canonicalize_arguments(args))

    appr_id = am.create_pending_approval(
        task_id="task-race-claim",
        session_id="s1",
        turn_id="t1",
        agent_identity="agent",
        tool_name="files.delete",
        operation="delete",
        canonical_resource_id="race.txt",
        arguments=args,
        human_preview_text="Delete race file",
    )
    am.record_human_decision(approval_id=appr_id, decision="APPROVED", user_id="operator")

    attempts = [
        store.create_execution_attempt(
            task_id="task-race-claim",
            tool_name="files.delete",
            operation="delete",
            canonical_resource_id="race.txt",
            canonical_arg_digest=digest,
            lease_id=f"lease-race-{i}",
            process_instance_id=proc_id,
        )
        for i in range(5)
    ]

    results = []

    def claim_worker(i):
        try:
            am.claim_approval_for_attempt(
                attempt_id=attempts[i],
                approval_id=appr_id,
                lease_id=f"lease-race-{i}",
            )
            return True
        except Exception:
            return False

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as executor:
        futures = [executor.submit(claim_worker, i) for i in range(5)]
        for f in concurrent.futures.as_completed(futures):
            results.append(f.result())

    # Exactly one claim succeeds
    assert results.count(True) == 1
    assert results.count(False) == 4


# ---------------------------------------------------------------------------
# Test 18: Concurrent Finalization Race
# ---------------------------------------------------------------------------
def test_18_concurrent_finalization_race_exactly_one_succeeds(subphase_b_env):
    """Verifies that simultaneous attempts to finalize an attempt with conflicting outcomes resolve cleanly."""
    store = subphase_b_env["store"]
    am = subphase_b_env["am"]
    proc_id = subphase_b_env["proc_id"]

    args = {"path": "fin_race.txt"}
    digest = compute_payload_sha256(canonicalize_arguments(args))

    appr_id = am.create_pending_approval(
        task_id="task-fin-race",
        session_id="s1",
        turn_id="t1",
        agent_identity="agent",
        tool_name="files.delete",
        operation="delete",
        canonical_resource_id="fin_race.txt",
        arguments=args,
        human_preview_text="Delete file",
    )
    am.record_human_decision(approval_id=appr_id, decision="APPROVED", user_id="operator")

    att_id = store.create_execution_attempt(
        task_id="task-fin-race",
        tool_name="files.delete",
        operation="delete",
        canonical_resource_id="fin_race.txt",
        canonical_arg_digest=digest,
        lease_id="lease-fin-race",
        process_instance_id=proc_id,
    )
    am.claim_approval_for_attempt(attempt_id=att_id, approval_id=appr_id, lease_id="lease-fin-race")

    store.record_capability_issued(
        attempt_id=att_id,
        capability_id="cap-fin-race",
        capability_token_hash="hash-race",
        capability_expires_at_utc=time.time() + 300,
        process_instance_id=proc_id,
    )
    store.record_invoking_boundary(attempt_id=att_id, process_instance_id=proc_id)

    success_count = 0
    conflict_count = 0

    def finalize_worker(outcome):
        try:
            store.finalize_execution_and_approval(
                attempt_id=att_id,
                task_id="task-fin-race",
                approval_id=appr_id,
                outcome=outcome,
                process_instance_id=proc_id,
            )
            return "SUCCESS"
        except Exception as e:
            return f"CONFLICT: {type(e).__name__}"

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        f1 = executor.submit(finalize_worker, "SUCCEEDED")
        f2 = executor.submit(finalize_worker, "FAILED")
        res1 = f1.result()
        res2 = f2.result()

    outcomes = [res1, res2]
    assert "SUCCESS" in outcomes
    # Conflicting transition is rejected
    assert any("CONFLICT" in r for r in outcomes)


# ---------------------------------------------------------------------------
# Test 19: Lease Mismatch Rejection
# ---------------------------------------------------------------------------
def test_19_lease_mismatch_rejected(subphase_b_env):
    """Verifies that claiming an approval with an invalid lease_id is rejected."""
    am = subphase_b_env["am"]
    store = subphase_b_env["store"]
    proc_id = subphase_b_env["proc_id"]

    args = {"path": "lease_test.txt"}
    digest = compute_payload_sha256(canonicalize_arguments(args))

    appr_id = am.create_pending_approval(
        task_id="task-lease-mismatch",
        session_id="s1",
        turn_id="t1",
        agent_identity="agent",
        tool_name="files.delete",
        operation="delete",
        canonical_resource_id="lease_test.txt",
        arguments=args,
        human_preview_text="Delete lease file",
    )
    am.record_human_decision(approval_id=appr_id, decision="APPROVED", user_id="operator")

    att_id = store.create_execution_attempt(
        task_id="task-lease-mismatch",
        tool_name="files.delete",
        operation="delete",
        canonical_resource_id="lease_test.txt",
        canonical_arg_digest=digest,
        lease_id="valid-lease-123",
        process_instance_id=proc_id,
    )

    with pytest.raises(LeaseMismatchError):
        am.claim_approval_for_attempt(
            attempt_id=att_id,
            approval_id=appr_id,
            lease_id="invalid-tampered-lease",
        )


# ---------------------------------------------------------------------------
# Test 20: In-Memory Bypass Prevention
# ---------------------------------------------------------------------------
def test_20_in_memory_bypass_prevention(subphase_b_env):
    """Verifies that ConfirmationManager cannot authorize execution without a valid SQLite record."""
    cm = subphase_b_env["cm"]

    # In-memory dictionary injection without approval_id
    cm._confirmed_actions["fake-goal"] = {"files.delete": {"path": "fake.txt"}}
    assert cm.is_action_confirmed("fake-goal", "files.delete", {"path": "fake.txt"}) is False

    # In-memory dictionary injection with nonexistent approval_id
    cm._confirmed_actions["fake-goal"]["files.delete"]["_approval_id"] = "appr-nonexistent"
    assert cm.is_action_confirmed("fake-goal", "files.delete", {"path": "fake.txt"}) is False


# ---------------------------------------------------------------------------
# Test 21: Desktop REST Resolution Flow
# ---------------------------------------------------------------------------
def test_21_desktop_rest_resolution_flow(subphase_b_env):
    """Verifies end-to-end desktop REST approval resolution flow."""
    registry = create_default_tool_registry()
    calling_layer = ToolCallingLayer(registry=registry)

    target_file = subphase_b_env["tmp_path"] / "rest_flow_target.txt"
    target_file.write_text("delete_via_rest", encoding="utf-8")

    action = StructuredAction(
        tool="files.delete",
        operation="delete",
        arguments={"path": str(target_file)},
        task_id="task-rest-flow",
    )

    # 1. Unconfirmed halts
    res1 = calling_layer.execute_action(action)
    assert res1.success is False
    assert res1.execution_status == "WAITING_FOR_CONFIRMATION"

    app = create_app()
    set_session_token(None)
    with TestClient(app) as client:
        # 2. Query pending
        p_res = client.get("/api/approvals/pending")
        assert p_res.status_code == 200
        items = p_res.json()
        assert len(items) >= 1
        item = [i for i in items if i["task_id"] == "task-rest-flow"][0]

        # 3. Resolve approval
        r_res = client.post(
            "/api/approvals/resolve",
            json={
                "decision": "APPROVED",
                "approval_id": item["approval_id"],
                "confirmation_id": item["confirmation_id"],
                "user_id": "rest_tester",
                "approved_arguments": {"path": str(target_file)},
            },
        )
        assert r_res.status_code == 200
        assert r_res.json()["success"] is True

    # 4. Re-execute: succeeds
    res2 = calling_layer.execute_action(action)
    assert res2.success is True
    assert not target_file.exists()


# ---------------------------------------------------------------------------
# Test 22: Desktop WebSocket Resolution Flow
# ---------------------------------------------------------------------------
def test_22_desktop_websocket_resolution_flow(subphase_b_env):
    """Verifies end-to-end desktop WebSocket approval resolution flow."""
    cm = subphase_b_env["cm"]
    am = subphase_b_env["am"]

    appr_id = am.create_pending_approval(
        task_id="task-ws-flow",
        session_id="s1",
        turn_id="t1",
        agent_identity="agent",
        tool_name="files.delete",
        operation="delete",
        canonical_resource_id="ws_file.txt",
        arguments={"path": "ws_file.txt"},
        human_preview_text="Delete WS file",
    )
    pending_conf = cm.register_confirmation(
        goal_id="task-ws-flow",
        action_name="files.delete",
        prompt_text="Delete WS file?",
        parameters={"path": "ws_file.txt"},
    )
    pending_conf.approval_id = appr_id

    app = create_app()
    set_session_token(None)
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            init_msg = json.loads(ws.receive_text())
            assert init_msg["type"] == "INITIAL_STATE"

            ws.send_text(json.dumps({
                "type": "RESOLVE_APPROVAL",
                "decision": "APPROVED",
                "approval_id": appr_id,
                "confirmation_id": pending_conf.confirmation_id,
                "user_id": "ws_operator",
            }))

            resolved_msg = None
            for _ in range(10):
                msg = json.loads(ws.receive_text())
                if msg.get("type") == "APPROVAL_RESOLVED":
                    resolved_msg = msg
                    break
            assert resolved_msg is not None, "Did not receive APPROVAL_RESOLVED message on websocket"
            assert resolved_msg["type"] == "APPROVAL_RESOLVED"
            assert resolved_msg["outcome"] == "CONFIRMED"
            assert resolved_msg["approval_id"] == appr_id

    rec = am.get_approval(appr_id)
    assert rec["status"] == "APPROVED"


# ---------------------------------------------------------------------------
# Test 23: Dynamic Risk Evaluation Across Tool Adapters
# ---------------------------------------------------------------------------
def test_23_dynamic_risk_evaluation(subphase_b_env):
    """Verifies dynamic risk evaluation on filesystem, terminal, and WhatsApp adapters."""
    # Filesystem: Safe write on new file vs. Dangerous overwrite on existing file
    f_write = FileWriteTool()
    new_path = str(subphase_b_env["tmp_path"] / "brand_new_file.txt")
    assert f_write.evaluate_dynamic_risk({"file_path": new_path}) == PermissionLevel.SAFE_WRITE

    existing_path = subphase_b_env["tmp_path"] / "existing_doc.txt"
    existing_path.write_text("orig", encoding="utf-8")
    assert f_write.evaluate_dynamic_risk({"file_path": str(existing_path)}) == PermissionLevel.CONFIRMATION_REQUIRED

    # Terminal: Safe read vs dangerous command
    term = TerminalExecuteTool()
    assert term.evaluate_dynamic_risk({"command": "git status"}) == PermissionLevel.SAFE_WRITE
    assert term.evaluate_dynamic_risk({"command": "rm -rf /"}) == PermissionLevel.DANGEROUS

    # WhatsApp: Safe individual vs dangerous group/bulk
    wa = WhatsAppSendMessageTool()
    assert wa.evaluate_dynamic_risk({"contact_name": "Alice"}) == PermissionLevel.SAFE_WRITE
    assert wa.evaluate_dynamic_risk({"contact_name": "Dev Team Group", "is_group": True}) == PermissionLevel.CONFIRMATION_REQUIRED
    assert wa.evaluate_dynamic_risk({"contact_name": "Bob", "bulk": True}) == PermissionLevel.CONFIRMATION_REQUIRED


# ---------------------------------------------------------------------------
# Test 24: Audit Ledger Integrity Hash Chaining
# ---------------------------------------------------------------------------
def test_24_audit_ledger_integrity_hash_chain(subphase_b_env):
    """Verifies tamper-evident SHA-256 hash chaining across the complete approval audit ledger."""
    db_path = subphase_b_env["db_path"]
    ledger = SecurityAuditLedger()

    conn = sqlite3.connect(db_path, timeout=30.0)
    cursor = conn.cursor()
    cursor.execute("BEGIN IMMEDIATE;")

    # Insert a sequence of lifecycle events
    seq1 = ledger.append_entry_in_tx(
        cursor=cursor,
        event_type="APPROVAL_REQUESTED",
        task_id="task-audit",
        attempt_id=None,
        approval_id="appr-audit-1",
        process_instance_id="proc-audit",
        details={"tool": "files.delete"},
    )
    seq2 = ledger.append_entry_in_tx(
        cursor=cursor,
        event_type="HUMAN_DECISION_RECORDED",
        task_id="task-audit",
        attempt_id=None,
        approval_id="appr-audit-1",
        process_instance_id="proc-audit",
        details={"decision": "APPROVED"},
    )
    seq3 = ledger.append_entry_in_tx(
        cursor=cursor,
        event_type="APPROVAL_CLAIMED",
        task_id="task-audit",
        attempt_id="att-audit-1",
        approval_id="appr-audit-1",
        process_instance_id="proc-audit",
        details={"lease_id": "lease-1"},
    )
    seq4 = ledger.append_entry_in_tx(
        cursor=cursor,
        event_type="CAPABILITY_ISSUED",
        task_id="task-audit",
        attempt_id="att-audit-1",
        approval_id="appr-audit-1",
        process_instance_id="proc-audit",
        details={"capability_id": "cap-1"},
    )
    seq5 = ledger.append_entry_in_tx(
        cursor=cursor,
        event_type="EXECUTION_INVOKING",
        task_id="task-audit",
        attempt_id="att-audit-1",
        approval_id="appr-audit-1",
        process_instance_id="proc-audit",
        details={},
    )
    seq6 = ledger.append_entry_in_tx(
        cursor=cursor,
        event_type="EXECUTION_FINALIZED",
        task_id="task-audit",
        attempt_id="att-audit-1",
        approval_id="appr-audit-1",
        process_instance_id="proc-audit",
        details={"outcome": "SUCCEEDED"},
    )
    cursor.execute("COMMIT;")

    assert seq6 == 6
    is_valid, err = ledger.verify_audit_ledger_integrity(conn)
    conn.close()

    # Verify cryptographic integrity of the hash chain
    assert is_valid is True
    assert err is None
