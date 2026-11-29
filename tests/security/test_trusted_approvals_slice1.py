"""
SAM Phase 1A Slice 1 Comprehensive Security Test Suite.

Validates the foundational Trusted Approval Architecture:
- Approval Claim and Two-Sided Attempt Binding (AP-01 to AP-15)
- Atomic Finalization and Rollback Safety (FN-01 to FN-09)
- Process Lifecycle and Startup Crash Recovery (PR-01 to PR-08)
- Audit Ledger Hash Chaining and Cryptographic Verification (AU-01 to AU-07)
- ExecutionCapability Security and MockSensitiveTool Enforcement (CP-01 to CP-08)
- Fail-Closed Caller-Controlled Flag Rejection (FR-01 to FR-06)

Total: 53 Automated Tests.
"""

import concurrent.futures
import json
import os
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional
import uuid

import pytest

from contracts.action_result import ActionResult, ExecutionStatus
from execution.tools.base import BaseTool
from persistence.task_state_store import TaskStateStore
from execution.tools.calling_layer import (
    ToolCallingLayer,
    validate_caller_security,
    _scan_for_forbidden_flags,
)
from security.approval_manager import (
    ApprovalManager,
    ApprovalNotFoundError,
    InvalidApprovalStateError,
    ApprovalExpiredError,
    AttemptNotFoundError,
    InvalidAttemptStateError,
    AttemptAlreadyBoundError,
    LeaseMismatchError,
    ProcessInstanceMismatchError,
    ApprovalAttemptBindingMismatchError,
    ConcurrentStateMutationError,
    TerminalStateConflictError,
    InconsistentTerminalStateError,
    TaskBindingMismatchError,
    ApprovalBindingMismatchError,
    SecurityViolationError,
    canonicalize_arguments,
    compute_payload_sha256,
)
from security.audit_ledger import SecurityAuditLedger, GENESIS_HASH
from security.capability import (
    ExecutionCapability,
    CapabilitySigner,
    MissingExecutionCapabilityError,
    InvalidExecutionCapabilityError,
    ExpiredExecutionCapabilityError,
)


# ---------------------------------------------------------------------------
# MockSensitiveTool Definition
# ---------------------------------------------------------------------------


class MockSensitiveTool(BaseTool):
    """
    Mock sensitive tool enforcing ExecutionCapability verification in isolation.
    """

    def __init__(self, signer: CapabilitySigner, name: str = "mock_sensitive_tool"):
        from contracts.schemas import ToolSchema
        super().__init__(
            name=name,
            description="Protected sensitive tool used to verify capability enforcement.",
            input_schema=ToolSchema(name=name, description="desc", parameters={}),
        )
        self.signer = signer
        self.execution_count = 0


    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        capability: Optional[ExecutionCapability] = None,
        attempt_id: str = "att-test",
        operation: str = "execute",
        canonical_resource_id: str = "res-test",
    ) -> ActionResult:
        """
        Enforces execution capability verification before dispatching.
        """
        if capability is None:
            raise MissingExecutionCapabilityError("MockSensitiveTool requires an ExecutionCapability.")

        # Compute arg digest from provided params (excluding meta keys)
        clean_args = {k: v for k, v in params.items() if k not in ("capability", "attempt_id")}
        arg_digest = compute_payload_sha256(canonicalize_arguments(clean_args))

        self.signer.verify_capability(
            capability=capability,
            attempt_id=attempt_id,
            tool_name=self.name,
            operation=operation,
            canonical_resource_id=canonical_resource_id,
            canonical_arg_digest=arg_digest,
            consume=True,
        )

        self.execution_count += 1
        return ActionResult.execution_success(
            action=f"{self.name}.{operation}",
            data={"result": "sensitive_data_accessed", "target": params.get("target")},
        )


# ---------------------------------------------------------------------------
# Test Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def temp_db(tmp_path):
    """Provides an isolated SQLite database path initialized with schema."""
    db_file = str(tmp_path / "test_slice1.db")
    store = TaskStateStore(db_path=db_file)
    return db_file


@pytest.fixture
def proc_id():
    """Generates a unique process instance ID for the test session."""
    return f"proc-test-{uuid.uuid4().hex[:8]}"


@pytest.fixture
def audit_ledger():
    return SecurityAuditLedger()


@pytest.fixture
def approval_mgr(temp_db, proc_id, audit_ledger):
    return ApprovalManager(
        db_path=temp_db, process_instance_id=proc_id, audit_ledger=audit_ledger
    )


@pytest.fixture
def signer(proc_id):
    return CapabilitySigner(process_instance_id=proc_id)


@pytest.fixture
def mock_tool(signer):
    return MockSensitiveTool(signer=signer)


def _insert_attempt(
    db_path: str,
    attempt_id: str,
    task_id: str,
    lease_id: str,
    tool_name: str,
    operation: str,
    resource_id: str,
    arg_digest: str,
    proc_id: str,
    status: str = "PREPARING",
    approval_id: Optional[str] = None,
):
    """Helper to insert an execution attempt row into SQLite."""
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute(
        """
        INSERT INTO execution_attempts (
            attempt_id, task_id, lease_id, approval_id, tool_name, operation,
            canonical_resource_id, canonical_arg_digest, status, process_instance_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            attempt_id,
            task_id,
            lease_id,
            approval_id,
            tool_name,
            operation,
            resource_id,
            arg_digest,
            status,
            proc_id,
        ),
    )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Category 1: Approval Claim & Two-Sided Binding (AP-01 to AP-15)
# ---------------------------------------------------------------------------


class TestApprovalClaimAndTwoSidedBinding:
    """Verifies that approval claiming enforces strict two-sided database validation."""

    def test_approval_concurrent_claims_single_winner(self, temp_db, proc_id, approval_mgr):
        """AP-01: 10 concurrent threads attempt claim on same approval; exactly 1 wins."""
        task_id = "task-c-1"
        args = {"command": "format c:"}
        appr_id = approval_mgr.create_pending_approval(
            task_id=task_id,
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="terminal",
            operation="exec",
            canonical_resource_id="res-cmd",
            arguments=args,
            human_preview_text="Run command",
        )
        approval_mgr.record_human_decision(appr_id, approved=True, approved_by="user1")

        arg_digest = compute_payload_sha256(canonicalize_arguments(args))

        # Insert 10 distinct attempts
        for i in range(10):
            _insert_attempt(
                temp_db,
                attempt_id=f"att-{i}",
                task_id=task_id,
                lease_id=f"lease-{i}",
                tool_name="terminal",
                operation="exec",
                resource_id="res-cmd",
                arg_digest=arg_digest,
                proc_id=proc_id,
            )

        successes = []
        failures = []

        def worker(idx):
            mgr = ApprovalManager(db_path=temp_db, process_instance_id=proc_id)
            try:
                mgr.claim_approval_for_attempt(
                    attempt_id=f"att-{idx}",
                    approval_id=appr_id,
                    lease_id=f"lease-{idx}",
                )
                successes.append(idx)
            except Exception as e:
                failures.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(successes) == 1, f"Expected exactly 1 claim winner, got {len(successes)}"
        assert len(failures) == 9

        conn = sqlite3.connect(temp_db)
        cur = conn.cursor()
        cur.execute("SELECT status, claimed_by_attempt_id FROM trusted_approvals WHERE approval_id = ?", (appr_id,))
        row = cur.fetchone()
        assert row[0] == "CLAIMED"
        assert row[1] == f"att-{successes[0]}"
        conn.close()

    def test_approval_claim_expired_rejected(self, temp_db, proc_id, approval_mgr):
        """AP-02: Claim with now_utc > expires_at_utc raises ApprovalExpiredError."""
        appr_id = approval_mgr.create_pending_approval(
            task_id="task-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="terminal",
            operation="run",
            canonical_resource_id="res-1",
            arguments={},
            human_preview_text="preview",
            ttl_seconds=-10.0,  # Expired
        )
        # Force status to APPROVED in DB to test expiry during claim
        conn = sqlite3.connect(temp_db)
        conn.execute("UPDATE trusted_approvals SET status = 'APPROVED' WHERE approval_id = ?", (appr_id,))
        conn.commit()
        conn.close()

        _insert_attempt(
            temp_db,
            attempt_id="att-1",
            task_id="task-1",
            lease_id="l-1",
            tool_name="terminal",
            operation="run",
            resource_id="res-1",
            arg_digest=compute_payload_sha256("{}"),
            proc_id=proc_id,
        )

        with pytest.raises(ApprovalExpiredError):
            approval_mgr.claim_approval_for_attempt("att-1", appr_id, "l-1")

    def test_approval_claim_revoked_rejected(self, temp_db, proc_id, approval_mgr):
        """AP-03: Claim on status='REVOKED' raises InvalidApprovalStateError."""
        appr_id = approval_mgr.create_pending_approval(
            task_id="task-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="terminal",
            operation="run",
            canonical_resource_id="res-1",
            arguments={},
            human_preview_text="preview",
        )
        approval_mgr.revoke_approval(appr_id, reason="User cancelled")

        _insert_attempt(
            temp_db,
            attempt_id="att-1",
            task_id="task-1",
            lease_id="l-1",
            tool_name="terminal",
            operation="run",
            resource_id="res-1",
            arg_digest=compute_payload_sha256("{}"),
            proc_id=proc_id,
        )

        with pytest.raises(InvalidApprovalStateError):
            approval_mgr.claim_approval_for_attempt("att-1", appr_id, "l-1")

    def test_approval_duplicate_consumption_rejected(self, temp_db, proc_id, approval_mgr):
        """AP-04: Claim on already CONSUMED approval raises InvalidApprovalStateError."""
        appr_id = approval_mgr.create_pending_approval(
            task_id="task-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="terminal",
            operation="run",
            canonical_resource_id="res-1",
            arguments={},
            human_preview_text="preview",
        )
        conn = sqlite3.connect(temp_db)
        conn.execute("UPDATE trusted_approvals SET status = 'CONSUMED' WHERE approval_id = ?", (appr_id,))
        conn.commit()
        conn.close()

        _insert_attempt(
            temp_db,
            attempt_id="att-1",
            task_id="task-1",
            lease_id="l-1",
            tool_name="terminal",
            operation="run",
            resource_id="res-1",
            arg_digest=compute_payload_sha256("{}"),
            proc_id=proc_id,
        )

        with pytest.raises(InvalidApprovalStateError):
            approval_mgr.claim_approval_for_attempt("att-1", appr_id, "l-1")

    def test_approval_cross_task_claim_rejected(self, temp_db, proc_id, approval_mgr):
        """AP-05: Stored attempt task_id != approval task_id raises ApprovalAttemptBindingMismatchError."""
        appr_id = approval_mgr.create_pending_approval(
            task_id="task-A",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="files",
            operation="delete",
            canonical_resource_id="c:/file.txt",
            arguments={"path": "c:/file.txt"},
            human_preview_text="Delete file",
        )
        approval_mgr.record_human_decision(appr_id, approved=True, approved_by="admin")

        _insert_attempt(
            temp_db,
            attempt_id="att-cross-task",
            task_id="task-B",  # Mismatch!
            lease_id="l-1",
            tool_name="files",
            operation="delete",
            resource_id="c:/file.txt",
            arg_digest=compute_payload_sha256(canonicalize_arguments({"path": "c:/file.txt"})),
            proc_id=proc_id,
        )

        with pytest.raises(ApprovalAttemptBindingMismatchError):
            approval_mgr.claim_approval_for_attempt("att-cross-task", appr_id, "l-1")

    def test_approval_cross_session_claim_rejected(self, temp_db, proc_id, approval_mgr):
        """AP-06: Attempt session isolation prevents claiming approval issued for another session."""
        appr_id = approval_mgr.create_pending_approval(
            task_id="task-1",
            session_id="session-user-1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="terminal",
            operation="exec",
            canonical_resource_id="cmd-1",
            arguments={},
            human_preview_text="cmd",
        )
        approval_mgr.record_human_decision(appr_id, approved=True, approved_by="admin")

        # In slice 1, attempt is bound to task_id. If task_id belongs to different session, rejection occurs.
        _insert_attempt(
            temp_db,
            attempt_id="att-cross-session",
            task_id="task-diff-session",
            lease_id="l-1",
            tool_name="terminal",
            operation="exec",
            resource_id="cmd-1",
            arg_digest=compute_payload_sha256("{}"),
            proc_id=proc_id,
        )

        with pytest.raises(ApprovalAttemptBindingMismatchError):
            approval_mgr.claim_approval_for_attempt("att-cross-session", appr_id, "l-1")

    def test_approval_different_tool_claim_rejected(self, temp_db, proc_id, approval_mgr):
        """AP-07: Stored attempt tool_name != approval tool_name raises mismatch."""
        appr_id = approval_mgr.create_pending_approval(
            task_id="task-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="whatsapp",
            operation="send",
            canonical_resource_id="chat-1",
            arguments={"text": "hello"},
            human_preview_text="Send msg",
        )
        approval_mgr.record_human_decision(appr_id, approved=True, approved_by="user")

        _insert_attempt(
            temp_db,
            attempt_id="att-diff-tool",
            task_id="task-1",
            lease_id="l-1",
            tool_name="telegram",  # Tool mismatch!
            operation="send",
            resource_id="chat-1",
            arg_digest=compute_payload_sha256(canonicalize_arguments({"text": "hello"})),
            proc_id=proc_id,
        )

        with pytest.raises(ApprovalAttemptBindingMismatchError):
            approval_mgr.claim_approval_for_attempt("att-diff-tool", appr_id, "l-1")

    def test_approval_different_op_claim_rejected(self, temp_db, proc_id, approval_mgr):
        """AP-08: Stored attempt operation != approval operation raises mismatch."""
        appr_id = approval_mgr.create_pending_approval(
            task_id="task-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="files",
            operation="read",
            canonical_resource_id="c:/doc.txt",
            arguments={"path": "c:/doc.txt"},
            human_preview_text="read doc",
        )
        approval_mgr.record_human_decision(appr_id, approved=True, approved_by="user")

        _insert_attempt(
            temp_db,
            attempt_id="att-diff-op",
            task_id="task-1",
            lease_id="l-1",
            tool_name="files",
            operation="delete",  # Operation mismatch!
            resource_id="c:/doc.txt",
            arg_digest=compute_payload_sha256(canonicalize_arguments({"path": "c:/doc.txt"})),
            proc_id=proc_id,
        )

        with pytest.raises(ApprovalAttemptBindingMismatchError):
            approval_mgr.claim_approval_for_attempt("att-diff-op", appr_id, "l-1")

    def test_approval_modified_arguments_rejected(self, temp_db, proc_id, approval_mgr):
        """AP-09: Modified arguments trigger SHA-256 digest mismatch."""
        appr_id = approval_mgr.create_pending_approval(
            task_id="task-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="files",
            operation="write",
            canonical_resource_id="c:/secret.txt",
            arguments={"content": "original text"},
            human_preview_text="write file",
        )
        approval_mgr.record_human_decision(appr_id, approved=True, approved_by="user")

        _insert_attempt(
            temp_db,
            attempt_id="att-mod-args",
            task_id="task-1",
            lease_id="l-1",
            tool_name="files",
            operation="write",
            resource_id="c:/secret.txt",
            arg_digest=compute_payload_sha256(canonicalize_arguments({"content": "MUTATED MALICIOUS TEXT"})),
            proc_id=proc_id,
        )

        with pytest.raises(ApprovalAttemptBindingMismatchError):
            approval_mgr.claim_approval_for_attempt("att-mod-args", appr_id, "l-1")

    def test_approval_modified_resource_rejected(self, temp_db, proc_id, approval_mgr):
        """AP-10: Stored attempt canonical_resource_id != approval resource raises mismatch."""
        appr_id = approval_mgr.create_pending_approval(
            task_id="task-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="files",
            operation="delete",
            canonical_resource_id="c:/safe/file.txt",
            arguments={},
            human_preview_text="del file",
        )
        approval_mgr.record_human_decision(appr_id, approved=True, approved_by="user")

        _insert_attempt(
            temp_db,
            attempt_id="att-mod-res",
            task_id="task-1",
            lease_id="l-1",
            tool_name="files",
            operation="delete",
            resource_id="c:/windows/system32/cmd.exe",  # Resource mutated!
            arg_digest=compute_payload_sha256("{}"),
            proc_id=proc_id,
        )

        with pytest.raises(ApprovalAttemptBindingMismatchError):
            approval_mgr.claim_approval_for_attempt("att-mod-res", appr_id, "l-1")

    def test_approval_wrong_process_instance_rejected(self, temp_db, proc_id, approval_mgr):
        """AP-11: Attempt belonging to dead process instance cannot claim approval."""
        appr_id = approval_mgr.create_pending_approval(
            task_id="task-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="files",
            operation="read",
            canonical_resource_id="c:/f.txt",
            arguments={},
            human_preview_text="preview",
        )
        approval_mgr.record_human_decision(appr_id, approved=True, approved_by="user")

        _insert_attempt(
            temp_db,
            attempt_id="att-dead-proc",
            task_id="task-1",
            lease_id="l-1",
            tool_name="files",
            operation="read",
            resource_id="c:/f.txt",
            arg_digest=compute_payload_sha256("{}"),
            proc_id="proc-dead-12345",  # Dead process ID!
        )

        with pytest.raises(ProcessInstanceMismatchError):
            approval_mgr.claim_approval_for_attempt("att-dead-proc", appr_id, "l-1")

    def test_approval_wrong_attempt_id_rejected(self, temp_db, proc_id, approval_mgr):
        """AP-12: Non-existent attempt ID raises AttemptNotFoundError."""
        appr_id = approval_mgr.create_pending_approval(
            task_id="task-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="files",
            operation="read",
            canonical_resource_id="c:/f.txt",
            arguments={},
            human_preview_text="preview",
        )
        approval_mgr.record_human_decision(appr_id, approved=True, approved_by="user")

        with pytest.raises(AttemptNotFoundError):
            approval_mgr.claim_approval_for_attempt("nonexistent-att", appr_id, "lease-1")

    def test_approval_claim_attempt_mismatch_rejected(self, temp_db, proc_id, approval_mgr):
        """AP-13: Caller supplying valid params fails if DB record differs."""
        appr_id = approval_mgr.create_pending_approval(
            task_id="task-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="browser",
            operation="click",
            canonical_resource_id="btn-buy",
            arguments={"btn": "buy"},
            human_preview_text="buy",
        )
        approval_mgr.record_human_decision(appr_id, approved=True, approved_by="user")

        # Stored attempt was modified to click btn-cancel
        _insert_attempt(
            temp_db,
            attempt_id="att-db-mismatch",
            task_id="task-1",
            lease_id="l-1",
            tool_name="browser",
            operation="click",
            resource_id="btn-cancel",
            arg_digest=compute_payload_sha256(canonicalize_arguments({"btn": "cancel"})),
            proc_id=proc_id,
        )

        with pytest.raises(ApprovalAttemptBindingMismatchError):
            approval_mgr.claim_approval_for_attempt("att-db-mismatch", appr_id, "l-1")

    def test_approval_claim_nonexistent_attempt_rejected(self, temp_db, proc_id, approval_mgr):
        """AP-14: Attempt ID that is blank or missing fails closed."""
        appr_id = approval_mgr.create_pending_approval(
            task_id="task-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="files",
            operation="read",
            canonical_resource_id="res-1",
            arguments={},
            human_preview_text="preview",
        )
        with pytest.raises(AttemptNotFoundError):
            approval_mgr.claim_approval_for_attempt("", appr_id, "l-1")

    def test_approval_claim_non_preparing_attempt_rejected(self, temp_db, proc_id, approval_mgr):
        """AP-15: Attempt already in INVOKING or SUCCEEDED raises InvalidAttemptStateError."""
        appr_id = approval_mgr.create_pending_approval(
            task_id="task-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="files",
            operation="read",
            canonical_resource_id="res-1",
            arguments={},
            human_preview_text="preview",
        )
        approval_mgr.record_human_decision(appr_id, approved=True, approved_by="user")

        _insert_attempt(
            temp_db,
            attempt_id="att-invoking",
            task_id="task-1",
            lease_id="l-1",
            tool_name="files",
            operation="read",
            resource_id="res-1",
            arg_digest=compute_payload_sha256("{}"),
            proc_id=proc_id,
            status="INVOKING",
        )

        with pytest.raises(InvalidAttemptStateError):
            approval_mgr.claim_approval_for_attempt("att-invoking", appr_id, "l-1")


# ---------------------------------------------------------------------------
# Category 2: Atomic Finalization & Rollback (FN-01 to FN-09)
# ---------------------------------------------------------------------------


class TestAtomicFinalizationAndRollback:
    """Verifies single-transaction atomic finalization and rollback safety."""

    def test_finalization_succeeded_consumes_approval(self, temp_db, proc_id, approval_mgr, audit_ledger):
        """FN-01: SUCCEEDED transitions attempt to SUCCEEDED and approval to CONSUMED."""
        store = TaskStateStore(db_path=temp_db)
        appr_id = approval_mgr.create_pending_approval(
            task_id="t-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="tool",
            operation="op",
            canonical_resource_id="res-1",
            arguments={},
            human_preview_text="preview",
        )
        approval_mgr.record_human_decision(appr_id, approved=True, approved_by="user")
        _insert_attempt(
            temp_db,
            attempt_id="att-fn-1",
            task_id="t-1",
            lease_id="l-1",
            tool_name="tool",
            operation="op",
            resource_id="res-1",
            arg_digest=compute_payload_sha256("{}"),
            proc_id=proc_id,
        )
        approval_mgr.claim_approval_for_attempt("att-fn-1", appr_id, "l-1")

        # Transition attempt to INVOKING
        conn = sqlite3.connect(temp_db)
        conn.execute("UPDATE execution_attempts SET status = 'INVOKING' WHERE attempt_id = 'att-fn-1'")
        conn.commit()
        conn.close()

        res = store.finalize_execution_and_approval(
            attempt_id="att-fn-1",
            task_id="t-1",
            approval_id=appr_id,
            outcome="SUCCEEDED",
            process_instance_id=proc_id,
            audit_ledger=audit_ledger,
        )
        assert res is True

        conn = sqlite3.connect(temp_db)
        c = conn.cursor()
        c.execute("SELECT status FROM execution_attempts WHERE attempt_id = 'att-fn-1'")
        assert c.fetchone()[0] == "SUCCEEDED"
        c.execute("SELECT status FROM trusted_approvals WHERE approval_id = ?", (appr_id,))
        assert c.fetchone()[0] == "CONSUMED"
        conn.close()

    def test_finalization_failed_marks_failed_execution(self, temp_db, proc_id, approval_mgr, audit_ledger):
        """FN-02: FAILED transitions attempt to FAILED and approval to FAILED_EXECUTION."""
        store = TaskStateStore(db_path=temp_db)
        appr_id = approval_mgr.create_pending_approval(
            task_id="t-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="tool",
            operation="op",
            canonical_resource_id="res-1",
            arguments={},
            human_preview_text="preview",
        )
        approval_mgr.record_human_decision(appr_id, approved=True, approved_by="user")
        _insert_attempt(
            temp_db,
            attempt_id="att-fn-2",
            task_id="t-1",
            lease_id="l-1",
            tool_name="tool",
            operation="op",
            resource_id="res-1",
            arg_digest=compute_payload_sha256("{}"),
            proc_id=proc_id,
        )
        approval_mgr.claim_approval_for_attempt("att-fn-2", appr_id, "l-1")

        conn = sqlite3.connect(temp_db)
        conn.execute("UPDATE execution_attempts SET status = 'INVOKING' WHERE attempt_id = 'att-fn-2'")
        conn.commit()
        conn.close()

        store.finalize_execution_and_approval(
            attempt_id="att-fn-2",
            task_id="t-1",
            approval_id=appr_id,
            outcome="FAILED",
            error_type="AdapterError",
            error_message="Adapter failed",
            process_instance_id=proc_id,
            audit_ledger=audit_ledger,
        )

        conn = sqlite3.connect(temp_db)
        c = conn.cursor()
        c.execute("SELECT status FROM execution_attempts WHERE attempt_id = 'att-fn-2'")
        assert c.fetchone()[0] == "FAILED"
        c.execute("SELECT status FROM trusted_approvals WHERE approval_id = ?", (appr_id,))
        assert c.fetchone()[0] == "FAILED_EXECUTION"
        conn.close()

    def test_finalization_outcome_unknown_marks_failed_execution(self, temp_db, proc_id, approval_mgr, audit_ledger):
        """FN-03: OUTCOME_UNKNOWN marks attempt OUTCOME_UNKNOWN and approval FAILED_EXECUTION."""
        store = TaskStateStore(db_path=temp_db)
        appr_id = approval_mgr.create_pending_approval(
            task_id="t-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="tool",
            operation="op",
            canonical_resource_id="res-1",
            arguments={},
            human_preview_text="preview",
        )
        approval_mgr.record_human_decision(appr_id, approved=True, approved_by="user")
        _insert_attempt(
            temp_db,
            attempt_id="att-fn-3",
            task_id="t-1",
            lease_id="l-1",
            tool_name="tool",
            operation="op",
            resource_id="res-1",
            arg_digest=compute_payload_sha256("{}"),
            proc_id=proc_id,
        )
        approval_mgr.claim_approval_for_attempt("att-fn-3", appr_id, "l-1")

        conn = sqlite3.connect(temp_db)
        conn.execute("UPDATE execution_attempts SET status = 'INVOKING' WHERE attempt_id = 'att-fn-3'")
        conn.commit()
        conn.close()

        store.finalize_execution_and_approval(
            attempt_id="att-fn-3",
            task_id="t-1",
            approval_id=appr_id,
            outcome=ExecutionStatus.OUTCOME_UNKNOWN,
            error_type="NetworkTimeout",
            error_message="Socket timeout waiting for delivery tick",
            process_instance_id=proc_id,
            audit_ledger=audit_ledger,
        )

        conn = sqlite3.connect(temp_db)
        c = conn.cursor()
        c.execute("SELECT status FROM execution_attempts WHERE attempt_id = 'att-fn-3'")
        assert c.fetchone()[0] == "OUTCOME_UNKNOWN"
        c.execute("SELECT status FROM trusted_approvals WHERE approval_id = ?", (appr_id,))
        assert c.fetchone()[0] == "FAILED_EXECUTION"
        conn.close()

    def test_finalization_attempt_mismatch_rolls_back(self, temp_db, proc_id, approval_mgr, audit_ledger):
        """FN-04: Mismatched task_id rolls back entire transaction; records remain unmutated."""
        store = TaskStateStore(db_path=temp_db)
        appr_id = approval_mgr.create_pending_approval(
            task_id="t-real",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="tool",
            operation="op",
            canonical_resource_id="res-1",
            arguments={},
            human_preview_text="preview",
        )
        approval_mgr.record_human_decision(appr_id, approved=True, approved_by="user")
        _insert_attempt(
            temp_db,
            attempt_id="att-fn-4",
            task_id="t-real",
            lease_id="l-1",
            tool_name="tool",
            operation="op",
            resource_id="res-1",
            arg_digest=compute_payload_sha256("{}"),
            proc_id=proc_id,
        )
        approval_mgr.claim_approval_for_attempt("att-fn-4", appr_id, "l-1")

        conn = sqlite3.connect(temp_db)
        conn.execute("UPDATE execution_attempts SET status = 'INVOKING' WHERE attempt_id = 'att-fn-4'")
        conn.commit()
        conn.close()

        with pytest.raises(TaskBindingMismatchError):
            store.finalize_execution_and_approval(
                attempt_id="att-fn-4",
                task_id="t-WRONG",
                approval_id=appr_id,
                outcome="SUCCEEDED",
                process_instance_id=proc_id,
            )

        conn = sqlite3.connect(temp_db)
        c = conn.cursor()
        c.execute("SELECT status FROM execution_attempts WHERE attempt_id = 'att-fn-4'")
        assert c.fetchone()[0] == "INVOKING"
        c.execute("SELECT status FROM trusted_approvals WHERE approval_id = ?", (appr_id,))
        assert c.fetchone()[0] == "CLAIMED"
        conn.close()

    def test_finalization_approval_mismatch_rolls_back(self, temp_db, proc_id, approval_mgr):
        """FN-05: Bound approval mismatch rolls back."""
        store = TaskStateStore(db_path=temp_db)
        appr_id = approval_mgr.create_pending_approval(
            task_id="t-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="tool",
            operation="op",
            canonical_resource_id="res-1",
            arguments={},
            human_preview_text="preview",
        )
        approval_mgr.record_human_decision(appr_id, approved=True, approved_by="user")
        _insert_attempt(
            temp_db,
            attempt_id="att-fn-5",
            task_id="t-1",
            lease_id="l-1",
            tool_name="tool",
            operation="op",
            resource_id="res-1",
            arg_digest=compute_payload_sha256("{}"),
            proc_id=proc_id,
        )
        approval_mgr.claim_approval_for_attempt("att-fn-5", appr_id, "l-1")

        with pytest.raises(ApprovalBindingMismatchError):
            store.finalize_execution_and_approval(
                attempt_id="att-fn-5",
                task_id="t-1",
                approval_id="appr-WRONG",
                outcome="SUCCEEDED",
                process_instance_id=proc_id,
            )

    def test_finalization_idempotent_duplicate_handling(self, temp_db, proc_id, approval_mgr, audit_ledger):
        """FN-06: Calling finalization twice with same outcome returns True; conflicting outcome raises."""
        store = TaskStateStore(db_path=temp_db)
        appr_id = approval_mgr.create_pending_approval(
            task_id="t-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="tool",
            operation="op",
            canonical_resource_id="res-1",
            arguments={},
            human_preview_text="preview",
        )
        approval_mgr.record_human_decision(appr_id, approved=True, approved_by="user")
        _insert_attempt(
            temp_db,
            attempt_id="att-fn-6",
            task_id="t-1",
            lease_id="l-1",
            tool_name="tool",
            operation="op",
            resource_id="res-1",
            arg_digest=compute_payload_sha256("{}"),
            proc_id=proc_id,
        )
        approval_mgr.claim_approval_for_attempt("att-fn-6", appr_id, "l-1")

        conn = sqlite3.connect(temp_db)
        conn.execute("UPDATE execution_attempts SET status = 'INVOKING' WHERE attempt_id = 'att-fn-6'")
        conn.commit()
        conn.close()

        res1 = store.finalize_execution_and_approval(
            attempt_id="att-fn-6",
            task_id="t-1",
            approval_id=appr_id,
            outcome="SUCCEEDED",
            process_instance_id=proc_id,
            audit_ledger=audit_ledger,
        )
        assert res1 is True

        # Second identical call: idempotent True
        res2 = store.finalize_execution_and_approval(
            attempt_id="att-fn-6",
            task_id="t-1",
            approval_id=appr_id,
            outcome="SUCCEEDED",
            process_instance_id=proc_id,
            audit_ledger=audit_ledger,
        )
        assert res2 is True

        # Third conflicting call: raises TerminalStateConflictError
        with pytest.raises(TerminalStateConflictError):
            store.finalize_execution_and_approval(
                attempt_id="att-fn-6",
                task_id="t-1",
                approval_id=appr_id,
                outcome="FAILED",
                process_instance_id=proc_id,
            )

    def test_finalization_audit_failure_rolls_back(self, temp_db, proc_id, approval_mgr):
        """FN-07: SQLite failure during audit append triggers rollback."""
        store = TaskStateStore(db_path=temp_db)
        appr_id = approval_mgr.create_pending_approval(
            task_id="t-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="tool",
            operation="op",
            canonical_resource_id="res-1",
            arguments={},
            human_preview_text="preview",
        )
        approval_mgr.record_human_decision(appr_id, approved=True, approved_by="user")
        _insert_attempt(
            temp_db,
            attempt_id="att-fn-7",
            task_id="t-1",
            lease_id="l-1",
            tool_name="tool",
            operation="op",
            resource_id="res-1",
            arg_digest=compute_payload_sha256("{}"),
            proc_id=proc_id,
        )
        approval_mgr.claim_approval_for_attempt("att-fn-7", appr_id, "l-1")

        conn = sqlite3.connect(temp_db)
        conn.execute("UPDATE execution_attempts SET status = 'INVOKING' WHERE attempt_id = 'att-fn-7'")
        conn.commit()
        conn.close()

        class FaultyAuditLedger:
            def append_entry_in_tx(self, *args, **kwargs):
                raise sqlite3.OperationalError("Simulated disk error during audit append")

        with pytest.raises(sqlite3.OperationalError):
            store.finalize_execution_and_approval(
                attempt_id="att-fn-7",
                task_id="t-1",
                approval_id=appr_id,
                outcome="SUCCEEDED",
                process_instance_id=proc_id,
                audit_ledger=FaultyAuditLedger(),
            )

        # Verify rollback: attempt remains INVOKING, approval remains CLAIMED
        conn = sqlite3.connect(temp_db)
        c = conn.cursor()
        c.execute("SELECT status FROM execution_attempts WHERE attempt_id = 'att-fn-7'")
        assert c.fetchone()[0] == "INVOKING"
        c.execute("SELECT status FROM trusted_approvals WHERE approval_id = ?", (appr_id,))
        assert c.fetchone()[0] == "CLAIMED"
        conn.close()

    def test_claim_audit_failure_rolls_back(self, temp_db, proc_id):
        """FN-08: Error during claim audit append rolls back; approval remains APPROVED."""
        class FaultyAuditLedger(SecurityAuditLedger):
            def append_entry_in_tx(self, *args, **kwargs):
                if kwargs.get("event_type") == "APPROVAL_CLAIMED":
                    raise sqlite3.OperationalError("Simulated write error during claim audit")
                return super().append_entry_in_tx(*args, **kwargs)

        mgr = ApprovalManager(db_path=temp_db, process_instance_id=proc_id, audit_ledger=FaultyAuditLedger())
        appr_id = mgr.create_pending_approval(
            task_id="t-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="tool",
            operation="op",
            canonical_resource_id="res-1",
            arguments={},
            human_preview_text="preview",
        )
        mgr.record_human_decision(appr_id, approved=True, approved_by="user")
        _insert_attempt(
            temp_db,
            attempt_id="att-fn-8",
            task_id="t-1",
            lease_id="l-1",
            tool_name="tool",
            operation="op",
            resource_id="res-1",
            arg_digest=compute_payload_sha256("{}"),
            proc_id=proc_id,
        )

        with pytest.raises(sqlite3.OperationalError):
            mgr.claim_approval_for_attempt("att-fn-8", appr_id, "l-1")

        conn = sqlite3.connect(temp_db)
        c = conn.cursor()
        c.execute("SELECT status FROM trusted_approvals WHERE approval_id = ?", (appr_id,))
        assert c.fetchone()[0] == "APPROVED"
        c.execute("SELECT approval_id FROM execution_attempts WHERE attempt_id = 'att-fn-8'")
        assert c.fetchone()[0] is None
        conn.close()

    def test_concurrent_finalization_single_winner(self, temp_db, proc_id, approval_mgr, audit_ledger):
        """FN-09: Racing threads finalize attempt; all leave consistent state without deadlocks."""
        store = TaskStateStore(db_path=temp_db)
        appr_id = approval_mgr.create_pending_approval(
            task_id="t-race",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="tool",
            operation="op",
            canonical_resource_id="res-1",
            arguments={},
            human_preview_text="preview",
        )
        approval_mgr.record_human_decision(appr_id, approved=True, approved_by="user")
        _insert_attempt(
            temp_db,
            attempt_id="att-race-fn",
            task_id="t-race",
            lease_id="l-1",
            tool_name="tool",
            operation="op",
            resource_id="res-1",
            arg_digest=compute_payload_sha256("{}"),
            proc_id=proc_id,
        )
        approval_mgr.claim_approval_for_attempt("att-race-fn", appr_id, "l-1")

        conn = sqlite3.connect(temp_db)
        conn.execute("UPDATE execution_attempts SET status = 'INVOKING' WHERE attempt_id = 'att-race-fn'")
        conn.commit()
        conn.close()

        results = []

        def worker():
            try:
                res = store.finalize_execution_and_approval(
                    attempt_id="att-race-fn",
                    task_id="t-race",
                    approval_id=appr_id,
                    outcome="SUCCEEDED",
                    process_instance_id=proc_id,
                    audit_ledger=audit_ledger,
                )
                results.append(res)
            except Exception as e:
                results.append(e)

        threads = [threading.Thread(target=worker) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        # At least one succeeded, all ended in True or idempotent handling
        assert all(r is True for r in results)


# ---------------------------------------------------------------------------
# Category 3: Process Lifecycle & Crash Recovery (PR-01 to PR-08)
# ---------------------------------------------------------------------------


class TestProcessLifecycleAndCrashRecovery:
    """Verifies crash recovery cleans up dead process records deterministically."""

    def test_startup_recovery_invalidates_old_process_pending(self, temp_db, audit_ledger):
        """PR-01: Startup sweep revokes all PENDING approvals from prior process instances."""
        old_mgr = ApprovalManager(db_path=temp_db, process_instance_id="proc-dead-1", audit_ledger=audit_ledger)
        appr_id = old_mgr.create_pending_approval(
            task_id="t-1",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="t",
            operation="o",
            canonical_resource_id="r",
            arguments={},
            human_preview_text="p",
        )

        new_mgr = ApprovalManager(db_path=temp_db, process_instance_id="proc-new-2", audit_ledger=audit_ledger)
        stats = new_mgr.startup_crash_recovery_sweep()

        assert stats["revoked_approvals"] >= 1
        conn = sqlite3.connect(temp_db)
        c = conn.cursor()
        c.execute("SELECT status, revocation_reason FROM trusted_approvals WHERE approval_id = ?", (appr_id,))
        row = c.fetchone()
        assert row[0] == "REVOKED"
        assert row[1] == "PROCESS_RESTARTED"
        conn.close()

    def test_startup_recovery_invalidates_old_process_approved(self, temp_db, audit_ledger):
        """PR-02: Startup sweep revokes all APPROVED approvals from prior process instances."""
        old_mgr = ApprovalManager(db_path=temp_db, process_instance_id="proc-dead-2", audit_ledger=audit_ledger)
        appr_id = old_mgr.create_pending_approval(
            task_id="t-2",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="t",
            operation="o",
            canonical_resource_id="r",
            arguments={},
            human_preview_text="p",
        )
        old_mgr.record_human_decision(appr_id, approved=True, approved_by="user")

        new_mgr = ApprovalManager(db_path=temp_db, process_instance_id="proc-new-3", audit_ledger=audit_ledger)
        stats = new_mgr.startup_crash_recovery_sweep()

        assert stats["revoked_approvals"] >= 1
        conn = sqlite3.connect(temp_db)
        c = conn.cursor()
        c.execute("SELECT status, revocation_reason FROM trusted_approvals WHERE approval_id = ?", (appr_id,))
        row = c.fetchone()
        assert row[0] == "REVOKED"
        assert row[1] == "PROCESS_RESTARTED"
        conn.close()

    def test_startup_recovery_finalizes_old_process_claimed(self, temp_db, audit_ledger):
        """PR-03: Startup sweep transitions CLAIMED approvals from prior process to FAILED_EXECUTION."""
        old_mgr = ApprovalManager(db_path=temp_db, process_instance_id="proc-dead-3", audit_ledger=audit_ledger)
        appr_id = old_mgr.create_pending_approval(
            task_id="t-3",
            session_id="s1",
            turn_id="t1",
            agent_identity="executor",
            tool_name="t",
            operation="o",
            canonical_resource_id="r",
            arguments={},
            human_preview_text="p",
        )
        old_mgr.record_human_decision(appr_id, approved=True, approved_by="user")
        _insert_attempt(
            temp_db,
            attempt_id="att-dead-3",
            task_id="t-3",
            lease_id="l-3",
            tool_name="t",
            operation="o",
            resource_id="r",
            arg_digest=compute_payload_sha256("{}"),
            proc_id="proc-dead-3",
        )
        old_mgr.claim_approval_for_attempt("att-dead-3", appr_id, "l-3")

        new_mgr = ApprovalManager(db_path=temp_db, process_instance_id="proc-new-4", audit_ledger=audit_ledger)
        stats = new_mgr.startup_crash_recovery_sweep()

        assert stats["failed_execution_approvals"] >= 1
        conn = sqlite3.connect(temp_db)
        c = conn.cursor()
        c.execute("SELECT status FROM trusted_approvals WHERE approval_id = ?", (appr_id,))
        assert c.fetchone()[0] == "FAILED_EXECUTION"
        conn.close()

    def test_startup_recovery_recovers_invoking_to_outcome_unknown(self, temp_db, audit_ledger):
        """PR-04: Attempt in INVOKING from dead process transitions to OUTCOME_UNKNOWN."""
        _insert_attempt(
            temp_db,
            attempt_id="att-inv-dead",
            task_id="t-4",
            lease_id="l-4",
            tool_name="t",
            operation="o",
            resource_id="r",
            arg_digest=compute_payload_sha256("{}"),
            proc_id="proc-dead-4",
            status="INVOKING",
        )

        new_mgr = ApprovalManager(db_path=temp_db, process_instance_id="proc-new-5", audit_ledger=audit_ledger)
        stats = new_mgr.startup_crash_recovery_sweep()

        assert stats["outcome_unknown_attempts"] >= 1
        conn = sqlite3.connect(temp_db)
        c = conn.cursor()
        c.execute("SELECT status, error_type FROM execution_attempts WHERE attempt_id = 'att-inv-dead'")
        row = c.fetchone()
        assert row[0] == "OUTCOME_UNKNOWN"
        assert row[1] == "ProcessCrashDuringInvocation"
        conn.close()

    def test_startup_recovery_recovers_preparing_to_failed(self, temp_db, audit_ledger):
        """PR-05: Attempt in PREPARING from dead process transitions to FAILED."""
        _insert_attempt(
            temp_db,
            attempt_id="att-prep-dead",
            task_id="t-5",
            lease_id="l-5",
            tool_name="t",
            operation="o",
            resource_id="r",
            arg_digest=compute_payload_sha256("{}"),
            proc_id="proc-dead-5",
            status="PREPARING",
        )

        new_mgr = ApprovalManager(db_path=temp_db, process_instance_id="proc-new-6", audit_ledger=audit_ledger)
        stats = new_mgr.startup_crash_recovery_sweep()

        assert stats["failed_attempts"] >= 1
        conn = sqlite3.connect(temp_db)
        c = conn.cursor()
        c.execute("SELECT status, error_type FROM execution_attempts WHERE attempt_id = 'att-prep-dead'")
        row = c.fetchone()
        assert row[0] == "FAILED"
        assert row[1] == "ProcessCrashPreInvocation"
        conn.close()

    def test_startup_recovery_recovers_capability_issued_to_failed(self, temp_db, audit_ledger):
        """PR-06: Attempt in CAPABILITY_ISSUED from dead process transitions to FAILED."""
        _insert_attempt(
            temp_db,
            attempt_id="att-cap-dead",
            task_id="t-6",
            lease_id="l-6",
            tool_name="t",
            operation="o",
            resource_id="r",
            arg_digest=compute_payload_sha256("{}"),
            proc_id="proc-dead-6",
            status="CAPABILITY_ISSUED",
        )

        new_mgr = ApprovalManager(db_path=temp_db, process_instance_id="proc-new-7", audit_ledger=audit_ledger)
        stats = new_mgr.startup_crash_recovery_sweep()

        assert stats["failed_attempts"] >= 1
        conn = sqlite3.connect(temp_db)
        c = conn.cursor()
        c.execute("SELECT status, error_type FROM execution_attempts WHERE attempt_id = 'att-cap-dead'")
        row = c.fetchone()
        assert row[0] == "FAILED"
        assert row[1] == "ProcessCrashPreInvocation"
        conn.close()

    def test_startup_recovery_idempotent_repetition(self, temp_db, audit_ledger):
        """PR-07: Executing recovery sweep 5 consecutive times produces identical state."""
        new_mgr = ApprovalManager(db_path=temp_db, process_instance_id="proc-idemp", audit_ledger=audit_ledger)
        for _ in range(5):
            stats = new_mgr.startup_crash_recovery_sweep()
            assert stats["revoked_approvals"] == 0
            assert stats["failed_execution_approvals"] == 0
            assert stats["outcome_unknown_attempts"] == 0
            assert stats["failed_attempts"] == 0

    def test_startup_recovery_terminal_states_untouched(self, temp_db, audit_ledger):
        """PR-08: Terminal SUCCEEDED and FAILED attempts/approvals are never modified."""
        _insert_attempt(
            temp_db,
            attempt_id="att-succ-dead",
            task_id="t-succ",
            lease_id="l-s",
            tool_name="t",
            operation="o",
            resource_id="r",
            arg_digest=compute_payload_sha256("{}"),
            proc_id="proc-dead-term",
            status="SUCCEEDED",
        )
        new_mgr = ApprovalManager(db_path=temp_db, process_instance_id="proc-new-term", audit_ledger=audit_ledger)
        new_mgr.startup_crash_recovery_sweep()

        conn = sqlite3.connect(temp_db)
        c = conn.cursor()
        c.execute("SELECT status FROM execution_attempts WHERE attempt_id = 'att-succ-dead'")
        assert c.fetchone()[0] == "SUCCEEDED"
        conn.close()


# ---------------------------------------------------------------------------
# Category 4: Audit Ledger Hash Chaining (AU-01 to AU-07)
# ---------------------------------------------------------------------------


class TestAuditLedgerHashChaining:
    """Verifies append-only hash chaining and tamper detection."""

    def test_audit_hash_chain_verification_passes(self, temp_db, proc_id, audit_ledger):
        """AU-01: Clean append-only log passes verification."""
        conn = sqlite3.connect(temp_db)
        for i in range(5):
            audit_ledger.append_entry(
                conn=conn,
                event_type="TEST_EVENT",
                task_id=f"t-{i}",
                attempt_id=f"att-{i}",
                approval_id=None,
                process_instance_id=proc_id,
                details={"step": i},
            )
        ok, err = audit_ledger.verify_audit_ledger_integrity(conn)
        conn.close()
        assert ok is True
        assert err is None

    def test_audit_tampered_details_detected(self, temp_db, proc_id, audit_ledger):
        """AU-02: Mutating details_json directly triggers hash verification failure."""
        conn = sqlite3.connect(temp_db)
        for i in range(3):
            audit_ledger.append_entry(
                conn=conn,
                event_type="EVENT",
                task_id=f"t-{i}",
                attempt_id=None,
                approval_id=None,
                process_instance_id=proc_id,
                details={"count": i},
            )
        # Direct SQLite tampering
        conn.execute("UPDATE approval_audit_log SET details_json = '{\"tampered\":true}' WHERE sequence_number = 2")
        conn.commit()

        ok, err = audit_ledger.verify_audit_ledger_integrity(conn)
        conn.close()
        assert ok is False
        assert "Cryptographic hash mismatch" in err

    def test_audit_deleted_record_detected(self, temp_db, proc_id, audit_ledger):
        """AU-03: Deleting an intermediate row triggers sequence break."""
        conn = sqlite3.connect(temp_db)
        for i in range(3):
            audit_ledger.append_entry(
                conn=conn,
                event_type="EVENT",
                task_id=f"t-{i}",
                attempt_id=None,
                approval_id=None,
                process_instance_id=proc_id,
            )
        conn.execute("DELETE FROM approval_audit_log WHERE sequence_number = 2")
        conn.commit()

        ok, err = audit_ledger.verify_audit_ledger_integrity(conn)
        conn.close()
        assert ok is False
        assert "Sequence break detected" in err

    def test_audit_reordered_records_detected(self, temp_db, proc_id, audit_ledger):
        """AU-04: Swapping two rows triggers sequence break."""
        conn = sqlite3.connect(temp_db)
        for i in range(3):
            audit_ledger.append_entry(
                conn=conn,
                event_type="EVENT",
                task_id=f"t-{i}",
                attempt_id=None,
                approval_id=None,
                process_instance_id=proc_id,
            )
        conn.execute("UPDATE approval_audit_log SET sequence_number = 99 WHERE sequence_number = 2")
        conn.commit()

        ok, err = audit_ledger.verify_audit_ledger_integrity(conn)
        conn.close()
        assert ok is False
        assert "Sequence break detected" in err

    def test_audit_modified_prev_hash_detected(self, temp_db, proc_id, audit_ledger):
        """AU-05: Modifying prev_hash triggers hash chain break."""
        conn = sqlite3.connect(temp_db)
        for i in range(3):
            audit_ledger.append_entry(
                conn=conn,
                event_type="EVENT",
                task_id=f"t-{i}",
                attempt_id=None,
                approval_id=None,
                process_instance_id=proc_id,
            )
        conn.execute("UPDATE approval_audit_log SET prev_hash = 'FORGED_HASH' WHERE sequence_number = 2")
        conn.commit()

        ok, err = audit_ledger.verify_audit_ledger_integrity(conn)
        conn.close()
        assert ok is False
        assert "Hash chain break" in err

    def test_audit_sequence_gap_detected(self, temp_db, proc_id):
        """AU-06: Manually inserting row with skipped sequence_number fails."""
        conn = sqlite3.connect(temp_db)
        conn.execute(
            """
            INSERT INTO approval_audit_log (
                sequence_number, timestamp_utc, event_type, task_id,
                process_instance_id, details_json, prev_hash, entry_hash
            ) VALUES (5, 100.0, 'EV', 't1', 'p1', '{}', 'PREV', 'HASH')
            """
        )
        conn.commit()

        ledger = SecurityAuditLedger()
        ok, err = ledger.verify_audit_ledger_integrity(conn)
        conn.close()
        assert ok is False
        assert "Sequence break detected" in err

    def test_audit_concurrent_writes_ordered(self, temp_db, proc_id, audit_ledger):
        """AU-07: Concurrent audit writes acquire write locks and maintain strict sequence order."""
        def worker(idx):
            conn = sqlite3.connect(temp_db, timeout=30.0)
            audit_ledger.append_entry(
                conn=conn,
                event_type=f"THREAD_{idx}",
                task_id=f"task-{idx}",
                attempt_id=None,
                approval_id=None,
                process_instance_id=proc_id,
            )
            conn.close()

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        conn = sqlite3.connect(temp_db)
        ok, err = audit_ledger.verify_audit_ledger_integrity(conn)
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM approval_audit_log")
        count = c.fetchone()[0]
        conn.close()

        assert count == 10
        assert ok is True


# ---------------------------------------------------------------------------
# Category 5: Capability Security & Tool Enforcement (CP-01 to CP-08)
# ---------------------------------------------------------------------------


class TestCapabilitySecurityAndToolEnforcement:
    """Verifies ExecutionCapability cryptographic security, monotonic expiry, and single-use."""

    def test_tool_direct_invocation_rejected(self, mock_tool):
        """CP-01: Invoking MockSensitiveTool without capability raises MissingExecutionCapabilityError."""
        with pytest.raises(MissingExecutionCapabilityError):
            mock_tool.execute(params={"target": "sensitive_resource"}, capability=None)

    def test_tool_invalid_signature_rejected(self, mock_tool, signer):
        """CP-02: Tampered capability HMAC signature raises InvalidExecutionCapabilityError."""
        cap = signer.sign_capability(
            task_id="t-1",
            attempt_id="att-test",
            approval_id="appr-1",
            tool_name=mock_tool.name,
            operation="execute",
            canonical_resource_id="res-test",
            canonical_arg_digest=compute_payload_sha256(canonicalize_arguments({"target": "resource"})),
        )
        # Mutate signature
        forged_cap = ExecutionCapability(
            capability_id=cap.capability_id,
            task_id=cap.task_id,
            attempt_id=cap.attempt_id,
            approval_id=cap.approval_id,
            tool_name=cap.tool_name,
            operation=cap.operation,
            canonical_resource_id=cap.canonical_resource_id,
            canonical_arg_digest=cap.canonical_arg_digest,
            process_instance_id=cap.process_instance_id,
            valid_until_monotonic=cap.valid_until_monotonic,
            signature="0000000000000000000000000000000000000000000000000000000000000000",
        )
        with pytest.raises(InvalidExecutionCapabilityError):
            mock_tool.execute(params={"target": "resource"}, capability=forged_cap)

    def test_tool_expired_capability_rejected(self, mock_tool, signer):
        """CP-03: Capability past valid_until_monotonic raises ExpiredExecutionCapabilityError."""
        cap = signer.sign_capability(
            task_id="t-1",
            attempt_id="att-test",
            approval_id="appr-1",
            tool_name=mock_tool.name,
            operation="execute",
            canonical_resource_id="res-test",
            canonical_arg_digest=compute_payload_sha256(canonicalize_arguments({"target": "resource"})),
            ttl_seconds=-5.0,  # Monotonically expired
        )
        with pytest.raises(ExpiredExecutionCapabilityError):
            mock_tool.execute(params={"target": "resource"}, capability=cap)

    def test_tool_reused_capability_rejected(self, mock_tool, signer):
        """CP-04: Presenting the same capability twice raises InvalidExecutionCapabilityError (single-use)."""
        cap = signer.sign_capability(
            task_id="t-1",
            attempt_id="att-test",
            approval_id="appr-1",
            tool_name=mock_tool.name,
            operation="execute",
            canonical_resource_id="res-test",
            canonical_arg_digest=compute_payload_sha256(canonicalize_arguments({"target": "resource"})),
        )
        # First call succeeds
        res = mock_tool.execute(params={"target": "resource"}, capability=cap)
        assert res.success is True

        # Second call with same capability fails (replay attack)
        with pytest.raises(InvalidExecutionCapabilityError) as exc_info:
            mock_tool.execute(params={"target": "resource"}, capability=cap)
        assert "already been consumed" in str(exc_info.value)

    def test_capability_cross_attempt_reuse_rejected(self, mock_tool, signer):
        """CP-05: Capability issued for attempt-1 presented during attempt-2 is rejected."""
        cap = signer.sign_capability(
            task_id="t-1",
            attempt_id="att-attempt-1",
            approval_id="appr-1",
            tool_name=mock_tool.name,
            operation="execute",
            canonical_resource_id="res-test",
            canonical_arg_digest=compute_payload_sha256(canonicalize_arguments({"target": "resource"})),
        )
        with pytest.raises(InvalidExecutionCapabilityError) as exc_info:
            mock_tool.execute(
                params={"target": "resource"},
                capability=cap,
                attempt_id="att-attempt-2",  # Mismatch!
            )
        assert "attempt_id mismatch" in str(exc_info.value)

    def test_capability_cross_session_reuse_rejected(self, mock_tool):
        """CP-06: Capability issued for session/process A presented to process B is rejected."""
        foreign_signer = CapabilitySigner(process_instance_id="proc-foreign-process")
        foreign_cap = foreign_signer.sign_capability(
            task_id="t-1",
            attempt_id="att-test",
            approval_id="appr-1",
            tool_name=mock_tool.name,
            operation="execute",
            canonical_resource_id="res-test",
            canonical_arg_digest=compute_payload_sha256(canonicalize_arguments({"target": "resource"})),
        )
        with pytest.raises(InvalidExecutionCapabilityError) as exc_info:
            mock_tool.execute(params={"target": "resource"}, capability=foreign_cap)
        assert "does not match current running process" in str(exc_info.value)

    def test_capability_wrong_operation_rejected(self, mock_tool, signer):
        """CP-07: Capability issued for operation read presented for write is rejected."""
        cap = signer.sign_capability(
            task_id="t-1",
            attempt_id="att-test",
            approval_id="appr-1",
            tool_name=mock_tool.name,
            operation="read",
            canonical_resource_id="res-test",
            canonical_arg_digest=compute_payload_sha256(canonicalize_arguments({"target": "resource"})),
        )
        with pytest.raises(InvalidExecutionCapabilityError) as exc_info:
            mock_tool.execute(
                params={"target": "resource"},
                capability=cap,
                operation="delete",  # Operation mismatch!
            )
        assert "operation mismatch" in str(exc_info.value)

    def test_capability_wrong_tool_rejected(self, signer):
        """CP-08: Capability issued for mock_sensitive_tool presented to another tool is rejected."""
        other_tool = MockSensitiveTool(signer=signer, name="other_tool")
        cap = signer.sign_capability(
            task_id="t-1",
            attempt_id="att-test",
            approval_id="appr-1",
            tool_name="mock_sensitive_tool",
            operation="execute",
            canonical_resource_id="res-test",
            canonical_arg_digest=compute_payload_sha256(canonicalize_arguments({"target": "resource"})),
        )
        with pytest.raises(InvalidExecutionCapabilityError) as exc_info:
            other_tool.execute(params={"target": "resource"}, capability=cap)
        assert "tool_name mismatch" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Category 6: Caller-Supplied Flag Rejection (FR-01 to FR-06)
# ---------------------------------------------------------------------------


class TestCallerSuppliedFlagRejection:
    """Verifies fail-closed rejection of caller-controlled confirmation flags."""

    def test_tool_caller_flag_confirmed_rejected(self):
        """FR-01: confirmed=True in arguments raises SecurityViolationError."""
        args = {"confirmed": True, "target": "data"}
        with pytest.raises(SecurityViolationError):
            validate_caller_security(arguments=args)

    def test_tool_caller_flag_underscore_confirmed_rejected(self):
        """FR-02: _confirmed=True in arguments raises SecurityViolationError."""
        args = {"_confirmed": True, "path": "c:/file"}
        with pytest.raises(SecurityViolationError):
            validate_caller_security(arguments=args)

    def test_tool_caller_flag_approved_rejected(self):
        """FR-03: approved=True in arguments raises SecurityViolationError."""
        args = {"approved": True, "amount": 100}
        with pytest.raises(SecurityViolationError):
            validate_caller_security(arguments=args)

    def test_tool_caller_flag_is_confirmed_rejected(self):
        """FR-04: is_confirmed=True in arguments raises SecurityViolationError."""
        args = {"is_confirmed": True}
        with pytest.raises(SecurityViolationError):
            validate_caller_security(arguments=args)

    def test_tool_caller_flag_bypass_approval_rejected(self):
        """FR-05: bypass_approval=True in arguments raises SecurityViolationError."""
        args = {"bypass_approval": True}
        with pytest.raises(SecurityViolationError):
            validate_caller_security(arguments=args)

    def test_tool_context_metadata_confirmed_rejected(self):
        """FR-06: context.metadata["confirmed"] = True raises SecurityViolationError; legitimate text allowed."""
        # 1. Metadata flag rejected
        with pytest.raises(SecurityViolationError):
            validate_caller_security(context_metadata={"confirmed": True})

        # 2. Nested flag rejected
        nested_args = {"payload": {"security": {"approved": True}}}
        with pytest.raises(SecurityViolationError):
            validate_caller_security(arguments=nested_args)

        # 3. Legitimate business text containing 'confirmed' is NOT rejected
        business_args = {
            "message": "I confirmed the flight ticket yesterday.",
            "status_text": "Booking is confirmed by the airline.",
        }
        # Does not raise!
        validate_caller_security(arguments=business_args)
        assert _scan_for_forbidden_flags(business_args) is None
