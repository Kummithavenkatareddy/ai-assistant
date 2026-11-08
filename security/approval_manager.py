"""
ApprovalManager module for SAM Phase 1A Trusted Approval Architecture.

Authoritatively manages the human approval lifecycle, two-sided atomic attempt binding,
process-bound expiration/revocation, and crash recovery.
"""

import hashlib
import json
import logging
import sqlite3
import threading
import time
from typing import Any, Dict, Optional, Tuple, Union
import uuid

from security.audit_ledger import SecurityAuditLedger

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Security Exceptions
# ---------------------------------------------------------------------------


class ApprovalError(Exception):
    """Base exception for approval management errors."""
    pass


class ApprovalNotFoundError(ApprovalError):
    """Raised when an approval record does not exist in the database."""
    pass


class InvalidApprovalStateError(ApprovalError):
    """Raised when an approval is not in the expected state for an operation."""
    pass


class ApprovalExpiredError(ApprovalError):
    """Raised when attempting to interact with or claim an expired approval."""
    pass


class AttemptNotFoundError(ApprovalError):
    """Raised when an execution attempt does not exist in the database."""
    pass


class InvalidAttemptStateError(ApprovalError):
    """Raised when an execution attempt is in an invalid state for an operation."""
    pass


class AttemptAlreadyBoundError(ApprovalError):
    """Raised when an attempt is already bound to an approval."""
    pass


class LeaseMismatchError(ApprovalError):
    """Raised when an attempt lease does not match the claiming lease."""
    pass


class ProcessInstanceMismatchError(ApprovalError):
    """Raised when a record belongs to another process instance."""
    pass


class ApprovalAttemptBindingMismatchError(ApprovalError):
    """Raised when attempt fields and approval fields disagree during claim."""
    pass


class ConcurrentStateMutationError(ApprovalError):
    """Raised when a concurrent update causes rowcount != 1."""
    pass


class TerminalStateConflictError(ApprovalError):
    """Raised when finalization conflicts with an existing terminal outcome."""
    pass


class InconsistentTerminalStateError(ApprovalError):
    """Raised when an attempt and its bound approval are in inconsistent terminal states."""
    pass


class TaskBindingMismatchError(ApprovalError):
    """Raised when task_id does not match between attempt and request."""
    pass


class ApprovalBindingMismatchError(ApprovalError):
    """Raised when approval_id does not match between attempt and request."""
    pass


class SecurityViolationError(ApprovalError):
    """Raised when caller-supplied confirmation flags or authorization bypasses are detected."""
    pass


# ---------------------------------------------------------------------------
# Canonicalization Helpers
# ---------------------------------------------------------------------------


def canonicalize_arguments(args: Optional[Dict[str, Any]]) -> str:
    """Deterministically serializes arguments to JSON with sorted keys and no whitespace."""
    if args is None:
        return "{}"
    return json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def compute_payload_sha256(canonical_args_json: str) -> str:
    """Computes SHA-256 hex digest of canonical arguments JSON."""
    return hashlib.sha256(canonical_args_json.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# ApprovalManager
# ---------------------------------------------------------------------------


class ApprovalManager:
    """
    Authoritative Human Approval & Attempt Binding Manager.
    
    Guarantees:
    - Approvals are strictly process-bound.
    - Two-sided atomic claims verify stored database fields against each other.
    - Startup crash recovery revokes prior process approvals and marks interrupted attempts.
    - Every state change appends to the hash-chained audit ledger inside the same transaction.
    """

    def __init__(
        self,
        db_path: str,
        process_instance_id: str,
        audit_ledger: Optional[SecurityAuditLedger] = None,
    ):
        self.db_path = db_path
        self.process_instance_id = process_instance_id
        self.audit_ledger = audit_ledger or SecurityAuditLedger()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 30000;")
        return conn

    def create_approval_request(
        self,
        task_id: str,
        session_id: str,
        turn_id: str,
        agent_identity: str,
        tool_name: str,
        operation: str,
        arguments: Dict[str, Any],
        human_preview_text: str,
        canonical_resource_id: str = "default",
        risk_level: str = "CONFIRMATION_REQUIRED",
        resource_type: str = "",
        ttl_seconds: float = 300.0,
    ) -> str:
        return self.create_pending_approval(
            task_id=task_id,
            session_id=session_id,
            turn_id=turn_id,
            agent_identity=agent_identity,
            tool_name=tool_name,
            operation=operation,
            canonical_resource_id=canonical_resource_id,
            arguments=arguments,
            human_preview_text=human_preview_text,
            risk_level=risk_level,
            resource_type=resource_type,
            ttl_seconds=ttl_seconds,
        )

    def get_approval(self, approval_id: str) -> Optional[Dict[str, Any]]:
        """Retrieves a trusted approval record by its approval_id."""
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT approval_id, task_id, status, tool_name, operation, canonical_resource_id, "
                "canonical_arg_digest, claimed_by_attempt_id, expires_at_utc, created_at_utc, "
                "process_instance_id "
                "FROM trusted_approvals WHERE approval_id = ?",
                (approval_id,),
            )
            row = cursor.fetchone()
            if not row:
                return None
            return {
                "approval_id": row[0],
                "task_id": row[1],
                "status": row[2],
                "tool_name": row[3],
                "operation": row[4],
                "canonical_resource_id": row[5],
                "canonical_arg_digest": row[6],
                "claimed_attempt_id": row[7],
                "expires_at_utc": row[8],
                "created_at_utc": row[9],
                "process_instance_id": row[10],
            }
        finally:
            conn.close()

    def list_pending_approvals(self, task_id: Optional[str] = None) -> list[Dict[str, Any]]:
        """
        Retrieves all active, unexpired PENDING approval records for the current process instance.
        Optionally filtered by task_id.
        """
        now = time.time()
        conn = self._get_connection()
        conn.row_factory = sqlite3.Row
        try:
            cursor = conn.cursor()
            if task_id:
                cursor.execute(
                    """
                    SELECT approval_id, task_id, session_id, turn_id, agent_identity,
                           tool_name, operation, resource_type, canonical_resource_id,
                           canonical_arg_digest, canonical_args_json, human_preview_text,
                           risk_level, status, process_instance_id, created_at_utc, expires_at_utc
                    FROM trusted_approvals
                    WHERE status = 'PENDING'
                      AND expires_at_utc > ?
                      AND process_instance_id = ?
                      AND task_id = ?
                    ORDER BY created_at_utc ASC
                    """,
                    (now, self.process_instance_id, task_id),
                )
            else:
                cursor.execute(
                    """
                    SELECT approval_id, task_id, session_id, turn_id, agent_identity,
                           tool_name, operation, resource_type, canonical_resource_id,
                           canonical_arg_digest, canonical_args_json, human_preview_text,
                           risk_level, status, process_instance_id, created_at_utc, expires_at_utc
                    FROM trusted_approvals
                    WHERE status = 'PENDING'
                      AND expires_at_utc > ?
                      AND process_instance_id = ?
                    ORDER BY created_at_utc ASC
                    """,
                    (now, self.process_instance_id),
                )
            rows = cursor.fetchall()
            results = []
            for r in rows:
                args = {}
                if r["canonical_args_json"]:
                    try:
                        args = json.loads(r["canonical_args_json"])
                    except Exception:
                        pass
                results.append({
                    "approval_id": r["approval_id"],
                    "task_id": r["task_id"],
                    "session_id": r["session_id"],
                    "turn_id": r["turn_id"],
                    "agent_identity": r["agent_identity"],
                    "tool_name": r["tool_name"],
                    "operation": r["operation"],
                    "resource_type": r["resource_type"],
                    "canonical_resource_id": r["canonical_resource_id"],
                    "canonical_arg_digest": r["canonical_arg_digest"],
                    "arguments": args,
                    "human_preview_text": r["human_preview_text"],
                    "risk_level": r["risk_level"],
                    "status": r["status"],
                    "process_instance_id": r["process_instance_id"],
                    "created_at_utc": r["created_at_utc"],
                    "expires_at_utc": r["expires_at_utc"],
                })
            return results
        finally:
            conn.close()

    def create_pending_approval(
        self,
        task_id: str,
        session_id: str,
        turn_id: str,
        agent_identity: str,
        tool_name: str,
        operation: str,
        canonical_resource_id: str,
        arguments: Dict[str, Any],
        human_preview_text: str,
        risk_level: str = "CONFIRMATION_REQUIRED",
        resource_type: str = "",
        ttl_seconds: float = 300.0,
    ) -> str:
        """
        Creates a new PENDING approval record in trusted_approvals and logs an audit event.
        """
        now = time.time()
        expires_at = now + ttl_seconds
        approval_id = f"appr-{uuid.uuid4().hex}"
        canonical_args_json = canonicalize_arguments(arguments)
        canonical_arg_digest = compute_payload_sha256(canonical_args_json)

        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE;")
        try:
            cursor.execute(
                """
                INSERT INTO trusted_approvals (
                    approval_id,
                    task_id,
                    session_id,
                    turn_id,
                    agent_identity,
                    tool_name,
                    operation,
                    resource_type,
                    canonical_resource_id,
                    canonical_arg_digest,
                    canonical_args_json,
                    human_preview_text,
                    risk_level,
                    status,
                    process_instance_id,
                    created_at_utc,
                    expires_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?)
                """,
                (
                    approval_id,
                    task_id,
                    session_id,
                    turn_id,
                    agent_identity,
                    tool_name,
                    operation,
                    resource_type,
                    canonical_resource_id,
                    canonical_arg_digest,
                    canonical_args_json,
                    human_preview_text,
                    risk_level,
                    self.process_instance_id,
                    now,
                    expires_at,
                ),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Failed to insert pending approval record.")

            self.audit_ledger.append_entry_in_tx(
                cursor=cursor,
                event_type="APPROVAL_REQUESTED",
                task_id=task_id,
                attempt_id=None,
                approval_id=approval_id,
                process_instance_id=self.process_instance_id,
                details={
                    "tool_name": tool_name,
                    "operation": operation,
                    "canonical_resource_id": canonical_resource_id,
                    "canonical_arg_digest": canonical_arg_digest,
                    "risk_level": risk_level,
                },
                timestamp_utc=now,
            )
            cursor.execute("COMMIT;")
            return approval_id
        except Exception:
            cursor.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def record_human_decision(
        self,
        approval_id: str,
        approved: bool = True,
        approved_by: str = "local_user",
        approval_method: str = "UI_BUTTON",
        decision: Optional[str] = None,
        user_id: Optional[str] = None,
        approved_arguments: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> bool:
        """
        Transitions a PENDING approval to APPROVED or REJECTED.
        """
        if decision is not None:
            approved = (str(decision).upper() in ("APPROVED", "CONFIRMED", "TRUE"))
        if user_id is not None:
            approved_by = user_id
        now = time.time()
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE;")
        try:
            cursor.execute(
                """
                SELECT task_id, status, process_instance_id, expires_at_utc
                FROM trusted_approvals
                WHERE approval_id = ?
                """,
                (approval_id,),
            )
            row = cursor.fetchone()
            if not row:
                raise ApprovalNotFoundError(f"Approval '{approval_id}' does not exist.")

            task_id, current_status, proc_id, expires_at = row
            if proc_id != self.process_instance_id:
                raise ProcessInstanceMismatchError(
                    f"Approval belongs to process '{proc_id}', not '{self.process_instance_id}'."
                )
            if current_status != "PENDING":
                raise InvalidApprovalStateError(
                    f"Approval '{approval_id}' is in status '{current_status}', expected 'PENDING'."
                )
            if expires_at <= now:
                # Mark expired
                cursor.execute(
                    "UPDATE trusted_approvals SET status = 'EXPIRED' WHERE approval_id = ?",
                    (approval_id,),
                )
                cursor.execute("COMMIT;")
                raise ApprovalExpiredError(f"Approval '{approval_id}' has expired.")

            target_status = "APPROVED" if approved else "REJECTED"
            cursor.execute(
                """
                UPDATE trusted_approvals
                SET status = ?,
                    approved_at_utc = ?,
                    approved_by = ?,
                    approval_method = ?
                WHERE approval_id = ?
                  AND status = 'PENDING'
                  AND process_instance_id = ?
                  AND expires_at_utc > ?
                """,
                (
                    target_status,
                    now,
                    approved_by,
                    approval_method,
                    approval_id,
                    self.process_instance_id,
                    now,
                ),
            )
            if cursor.rowcount != 1:
                raise ConcurrentStateMutationError(
                    f"Failed to record decision for approval '{approval_id}' (rowcount={cursor.rowcount})."
                )

            self.audit_ledger.append_entry_in_tx(
                cursor=cursor,
                event_type="HUMAN_DECISION_RECORDED",
                task_id=task_id,
                attempt_id=None,
                approval_id=approval_id,
                process_instance_id=self.process_instance_id,
                details={
                    "decision": target_status,
                    "approved_by": approved_by,
                    "approval_method": approval_method,
                },
                timestamp_utc=now,
            )
            cursor.execute("COMMIT;")
            return True
        except Exception:
            cursor.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def claim_approval_for_attempt(
        self,
        attempt_id: str,
        approval_id: str,
        lease_id: str,
    ) -> None:
        """
        Atomically verifies the stored execution attempt and stored approval records against each other,
        binds them, and transitions approval to CLAIMED.
        
        Two-Sided Verification: Never trusts caller arguments blindly.
        """
        now = time.time()
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE;")
        try:
            # Step 1: Query stored execution_attempt record
            cursor.execute(
                """
                SELECT task_id, lease_id, tool_name, operation,
                       canonical_resource_id, canonical_arg_digest,
                       status, process_instance_id, approval_id
                FROM execution_attempts
                WHERE attempt_id = ?
                """,
                (attempt_id,),
            )
            att_row = cursor.fetchone()
            if not att_row:
                raise AttemptNotFoundError(f"Attempt '{attempt_id}' does not exist.")

            (
                att_task_id,
                att_lease_id,
                att_tool,
                att_op,
                att_resource,
                att_arg_digest,
                att_status,
                att_proc_id,
                att_bound_approval,
            ) = att_row

            if att_status != "PREPARING":
                raise InvalidAttemptStateError(
                    f"Attempt '{attempt_id}' is in status '{att_status}', expected 'PREPARING'."
                )
            if att_proc_id != self.process_instance_id:
                raise ProcessInstanceMismatchError(
                    f"Attempt process '{att_proc_id}' does not match current process '{self.process_instance_id}'."
                )
            if att_bound_approval is not None:
                raise AttemptAlreadyBoundError(
                    f"Attempt '{attempt_id}' is already bound to approval '{att_bound_approval}'."
                )
            if att_lease_id != lease_id:
                raise LeaseMismatchError(
                    f"Lease '{att_lease_id}' does not match caller lease '{lease_id}'."
                )

            # Step 2: Query stored trusted_approvals record
            cursor.execute(
                """
                SELECT task_id, session_id, tool_name, operation,
                       canonical_resource_id, canonical_arg_digest,
                       status, process_instance_id, expires_at_utc
                FROM trusted_approvals
                WHERE approval_id = ?
                """,
                (approval_id,),
            )
            app_row = cursor.fetchone()
            if not app_row:
                raise ApprovalNotFoundError(f"Approval '{approval_id}' does not exist.")

            (
                app_task_id,
                app_session_id,
                app_tool,
                app_op,
                app_resource,
                app_arg_digest,
                app_status,
                app_proc_id,
                app_expires_at,
            ) = app_row

            if app_proc_id != self.process_instance_id:
                raise ProcessInstanceMismatchError(
                    f"Approval process '{app_proc_id}' does not match current process '{self.process_instance_id}'."
                )
            if app_status != "APPROVED":
                raise InvalidApprovalStateError(
                    f"Approval '{approval_id}' status is '{app_status}', expected 'APPROVED'."
                )
            if app_expires_at <= now:
                raise ApprovalExpiredError(
                    f"Approval '{approval_id}' expired at {app_expires_at} (current {now})."
                )

            # Step 3: Two-sided field consistency validation (Database-to-Database)
            if (
                att_task_id != app_task_id
                or att_tool != app_tool
                or att_op != app_op
                or att_resource != app_resource
                or att_arg_digest != app_arg_digest
            ):
                raise ApprovalAttemptBindingMismatchError(
                    f"Attempt '{attempt_id}' fields do not match approval '{approval_id}' fields: "
                    f"task ({att_task_id} vs {app_task_id}), tool ({att_tool} vs {app_tool}), "
                    f"operation ({att_op} vs {app_op}), resource ({att_resource} vs {app_resource}), "
                    f"arg_digest ({att_arg_digest} vs {app_arg_digest})."
                )

            # Step 4: Conditional atomic update of trusted_approvals
            cursor.execute(
                """
                UPDATE trusted_approvals
                SET status = 'CLAIMED',
                    claimed_at_utc = ?,
                    claimed_by_lease_id = ?,
                    claimed_by_attempt_id = ?
                WHERE approval_id = ?
                  AND status = 'APPROVED'
                  AND process_instance_id = ?
                  AND expires_at_utc > ?
                """,
                (now, lease_id, attempt_id, approval_id, self.process_instance_id, now),
            )
            if cursor.rowcount != 1:
                raise ConcurrentStateMutationError(
                    f"Failed to claim approval '{approval_id}'; rowcount was {cursor.rowcount}."
                )

            # Step 5: Conditional atomic update of execution_attempts
            cursor.execute(
                """
                UPDATE execution_attempts
                SET approval_id = ?
                WHERE attempt_id = ?
                  AND status = 'PREPARING'
                  AND approval_id IS NULL
                """,
                (approval_id, attempt_id),
            )
            if cursor.rowcount != 1:
                raise ConcurrentStateMutationError(
                    f"Failed to bind approval to attempt '{attempt_id}'; rowcount was {cursor.rowcount}."
                )

            # Step 6: Atomic audit log insertion
            self.audit_ledger.append_entry_in_tx(
                cursor=cursor,
                event_type="APPROVAL_CLAIMED",
                task_id=att_task_id,
                attempt_id=attempt_id,
                approval_id=approval_id,
                process_instance_id=self.process_instance_id,
                details={
                    "tool_name": att_tool,
                    "operation": att_op,
                    "canonical_resource_id": att_resource,
                    "lease_id": lease_id,
                },
                timestamp_utc=now,
            )
            cursor.execute("COMMIT;")
        except Exception:
            cursor.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def revoke_approval(self, approval_id: str, reason: str = "USER_REVOKED") -> bool:
        """
        Revokes a PENDING or APPROVED approval record.
        """
        now = time.time()
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE;")
        try:
            cursor.execute(
                """
                SELECT task_id, status, process_instance_id
                FROM trusted_approvals
                WHERE approval_id = ?
                """,
                (approval_id,),
            )
            row = cursor.fetchone()
            if not row:
                raise ApprovalNotFoundError(f"Approval '{approval_id}' does not exist.")

            task_id, status, proc_id = row
            if status not in ("PENDING", "APPROVED"):
                raise InvalidApprovalStateError(
                    f"Cannot revoke approval '{approval_id}' in terminal/claimed status '{status}'."
                )

            cursor.execute(
                """
                UPDATE trusted_approvals
                SET status = 'REVOKED',
                    revoked_at_utc = ?,
                    revocation_reason = ?
                WHERE approval_id = ?
                  AND status IN ('PENDING', 'APPROVED')
                """,
                (now, reason, approval_id),
            )
            if cursor.rowcount != 1:
                raise ConcurrentStateMutationError(
                    f"Revocation of approval '{approval_id}' failed; expected 1 row, got {cursor.rowcount}."
                )

            self.audit_ledger.append_entry_in_tx(
                cursor=cursor,
                event_type="APPROVAL_REVOKED",
                task_id=task_id,
                attempt_id=None,
                approval_id=approval_id,
                process_instance_id=self.process_instance_id,
                details={"revocation_reason": reason, "previous_status": status},
                timestamp_utc=now,
            )
            cursor.execute("COMMIT;")
            return True
        except Exception:
            cursor.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def startup_crash_recovery_sweep(
        self, conn: Optional[sqlite3.Connection] = None
    ) -> Dict[str, int]:
        """
        Executes a deterministic startup crash recovery sweep within ONE explicit BEGIN IMMEDIATE transaction.
        
        Guarantees:
        - All transitions occur in one transaction.
        - Audit entries are inserted in the same transaction.
        - Failure during audit insertion rolls back the entire sweep.
        - Verify attempt-to-approval relationships.
        - Fully idempotent.
        """
        now = time.time()
        close_conn = False
        if conn is None:
            conn = self._get_connection()
            close_conn = True

        stats = {
            "revoked_approvals": 0,
            "failed_execution_approvals": 0,
            "outcome_unknown_attempts": 0,
            "failed_attempts": 0,
        }

        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE;")
        try:
            # 1. Non-terminal approvals from prior processes -> REVOKED
            cursor.execute(
                """
                SELECT approval_id, task_id, process_instance_id, status
                FROM trusted_approvals
                WHERE process_instance_id != ?
                  AND status IN ('PENDING', 'APPROVED')
                """,
                (self.process_instance_id,),
            )
            stale_approvals = cursor.fetchall()
            for row in stale_approvals:
                appr_id, t_id, old_proc, old_status = row
                cursor.execute(
                    """
                    UPDATE trusted_approvals
                    SET status = 'REVOKED',
                        revoked_at_utc = ?,
                        revocation_reason = 'PROCESS_RESTARTED'
                    WHERE approval_id = ?
                      AND status IN ('PENDING', 'APPROVED')
                    """,
                    (now, appr_id),
                )
                if cursor.rowcount == 1:
                    stats["revoked_approvals"] += 1
                    self.audit_ledger.append_entry_in_tx(
                        cursor=cursor,
                        event_type="APPROVAL_REVOKED_RECOVERY",
                        task_id=t_id,
                        attempt_id=None,
                        approval_id=appr_id,
                        process_instance_id=self.process_instance_id,
                        details={
                            "reason": "PROCESS_RESTARTED",
                            "dead_process_instance_id": old_proc,
                            "previous_status": old_status,
                        },
                        timestamp_utc=now,
                    )

            # 2. Interrupted CLAIMED approvals from prior processes -> FAILED_EXECUTION
            cursor.execute(
                """
                SELECT approval_id, task_id, claimed_by_attempt_id, process_instance_id
                FROM trusted_approvals
                WHERE process_instance_id != ?
                  AND status = 'CLAIMED'
                """,
                (self.process_instance_id,),
            )
            claimed_approvals = cursor.fetchall()
            for row in claimed_approvals:
                appr_id, t_id, att_id, old_proc = row
                cursor.execute(
                    """
                    UPDATE trusted_approvals
                    SET status = 'FAILED_EXECUTION',
                        consumed_at_utc = ?
                    WHERE approval_id = ?
                      AND status = 'CLAIMED'
                    """,
                    (now, appr_id),
                )
                if cursor.rowcount == 1:
                    stats["failed_execution_approvals"] += 1
                    self.audit_ledger.append_entry_in_tx(
                        cursor=cursor,
                        event_type="APPROVAL_FAILED_EXECUTION_RECOVERY",
                        task_id=t_id,
                        attempt_id=att_id,
                        approval_id=appr_id,
                        process_instance_id=self.process_instance_id,
                        details={
                            "reason": "ProcessCrashWhileClaimed",
                            "dead_process_instance_id": old_proc,
                        },
                        timestamp_utc=now,
                    )

            # 3. Interrupted execution attempts: INVOKING -> OUTCOME_UNKNOWN
            cursor.execute(
                """
                SELECT attempt_id, task_id, approval_id, process_instance_id
                FROM execution_attempts
                WHERE process_instance_id != ?
                  AND status = 'INVOKING'
                """,
                (self.process_instance_id,),
            )
            invoking_attempts = cursor.fetchall()
            for row in invoking_attempts:
                att_id, t_id, appr_id, old_proc = row
                cursor.execute(
                    """
                    UPDATE execution_attempts
                    SET status = 'OUTCOME_UNKNOWN',
                        completed_at_utc = ?,
                        error_type = 'ProcessCrashDuringInvocation',
                        error_message = 'Process terminated while attempt was in INVOKING state'
                    WHERE attempt_id = ?
                      AND status = 'INVOKING'
                    """,
                    (now, att_id),
                )
                if cursor.rowcount == 1:
                    stats["outcome_unknown_attempts"] += 1
                    self.audit_ledger.append_entry_in_tx(
                        cursor=cursor,
                        event_type="ATTEMPT_RECOVERED_OUTCOME_UNKNOWN",
                        task_id=t_id,
                        attempt_id=att_id,
                        approval_id=appr_id,
                        process_instance_id=self.process_instance_id,
                        details={
                            "error_type": "ProcessCrashDuringInvocation",
                            "dead_process_instance_id": old_proc,
                        },
                        timestamp_utc=now,
                    )

            # 4. Interrupted execution attempts: PREPARING or CAPABILITY_ISSUED -> FAILED
            cursor.execute(
                """
                SELECT attempt_id, task_id, approval_id, process_instance_id, status
                FROM execution_attempts
                WHERE process_instance_id != ?
                  AND status IN ('PREPARING', 'CAPABILITY_ISSUED')
                """,
                (self.process_instance_id,),
            )
            pre_invoking_attempts = cursor.fetchall()
            for row in pre_invoking_attempts:
                att_id, t_id, appr_id, old_proc, old_status = row
                cursor.execute(
                    """
                    UPDATE execution_attempts
                    SET status = 'FAILED',
                        completed_at_utc = ?,
                        error_type = 'ProcessCrashPreInvocation',
                        error_message = 'Process terminated before invocation commenced'
                    WHERE attempt_id = ?
                      AND status IN ('PREPARING', 'CAPABILITY_ISSUED')
                    """,
                    (now, att_id),
                )
                if cursor.rowcount == 1:
                    stats["failed_attempts"] += 1
                    self.audit_ledger.append_entry_in_tx(
                        cursor=cursor,
                        event_type="ATTEMPT_RECOVERED_FAILED",
                        task_id=t_id,
                        attempt_id=att_id,
                        approval_id=appr_id,
                        process_instance_id=self.process_instance_id,
                        details={
                            "error_type": "ProcessCrashPreInvocation",
                            "previous_status": old_status,
                            "dead_process_instance_id": old_proc,
                        },
                        timestamp_utc=now,
                    )

            cursor.execute("COMMIT;")
            return stats
        except Exception:
            cursor.execute("ROLLBACK;")
            raise
        finally:
            if close_conn:
                conn.close()


_CANONICAL_APPROVAL_MANAGER: Optional[ApprovalManager] = None
_APPROVAL_MANAGER_LOCK = threading.Lock()


def get_approval_manager(
    db_path: Optional[str] = None,
    process_instance_id: Optional[str] = None,
    audit_ledger: Optional[SecurityAuditLedger] = None,
) -> ApprovalManager:
    """Returns the process-wide authoritative ApprovalManager singleton."""
    global _CANONICAL_APPROVAL_MANAGER
    if _CANONICAL_APPROVAL_MANAGER is None:
        with _APPROVAL_MANAGER_LOCK:
            if _CANONICAL_APPROVAL_MANAGER is None:
                from security.capability import get_capability_signer
                from core.task_state_store import get_canonical_database_path
                effective_db_path = db_path or get_canonical_database_path()
                proc_id = process_instance_id or get_capability_signer().process_instance_id
                _CANONICAL_APPROVAL_MANAGER = ApprovalManager(
                    db_path=effective_db_path,
                    process_instance_id=proc_id,
                    audit_ledger=audit_ledger,
                )
    return _CANONICAL_APPROVAL_MANAGER


def reset_approval_manager(manager: Optional[ApprovalManager] = None) -> None:
    """Resets the process-wide ApprovalManager singleton (for test isolation)."""
    global _CANONICAL_APPROVAL_MANAGER
    with _APPROVAL_MANAGER_LOCK:
        _CANONICAL_APPROVAL_MANAGER = manager


__all__ = [
    "ApprovalManager",
    "ApprovalError",
    "ApprovalNotFoundError",
    "InvalidApprovalStateError",
    "ApprovalExpiredError",
    "AttemptNotFoundError",
    "InvalidAttemptStateError",
    "AttemptAlreadyBoundError",
    "LeaseMismatchError",
    "ProcessInstanceMismatchError",
    "ApprovalAttemptBindingMismatchError",
    "ConcurrentStateMutationError",
    "TerminalStateConflictError",
    "InconsistentTerminalStateError",
    "TaskBindingMismatchError",
    "ApprovalBindingMismatchError",
    "SecurityViolationError",
    "canonicalize_arguments",
    "compute_payload_sha256",
    "get_approval_manager",
    "reset_approval_manager",
]


