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
from typing import Any, Callable, Dict, Optional, Tuple, Union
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


_TOOL_DEFAULTS_LOCK = threading.RLock()
_TOOL_DEFAULTS_RESOLVER: Optional[Callable[[str], Dict[str, Any]]] = None


def register_tool_defaults_resolver(
    resolver: Optional[Callable[[str], Dict[str, Any]]],
) -> None:
    """Register a runtime-supplied callable returning default parameter values for a tool name."""
    global _TOOL_DEFAULTS_RESOLVER
    with _TOOL_DEFAULTS_LOCK:
        _TOOL_DEFAULTS_RESOLVER = resolver


def get_tool_defaults_resolver() -> Optional[Callable[[str], Dict[str, Any]]]:
    """Return the registered tool parameter defaults resolver, if any."""
    with _TOOL_DEFAULTS_LOCK:
        return _TOOL_DEFAULTS_RESOLVER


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
        tool_defaults_resolver: Optional[Callable[[str], Dict[str, Any]]] = None,
    ):
        from persistence.database import resolve_task_database_path, ensure_parent_dir
        self.db_path = resolve_task_database_path(db_path)
        ensure_parent_dir(self.db_path)
        self.process_instance_id = process_instance_id
        self.audit_ledger = audit_ledger or SecurityAuditLedger()
        self._tool_defaults_resolver = tool_defaults_resolver
        self._ensure_phase9d_columns()

    def set_tool_defaults_resolver(
        self,
        resolver: Optional[Callable[[str], Dict[str, Any]]],
    ) -> None:
        """Bind a runtime-local parameter defaults resolver without mutating process globals."""
        self._tool_defaults_resolver = resolver

    def _get_connection(self) -> sqlite3.Connection:
        from persistence.database import assert_safe_database_path
        assert_safe_database_path(self.db_path, logical_name="approval")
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
        parent_task_id: str = "",
        step_id: str = "",
        plan_id: str = "",
        plan_version: str = "",
        attempt_id: str = "",
        request_id: str = "",
        confirmation_id: str = "",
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
            parent_task_id=parent_task_id,
            step_id=step_id,
            plan_id=plan_id,
            plan_version=plan_version,
            attempt_id=attempt_id,
            request_id=request_id,
            confirmation_id=confirmation_id,
        )

    def get_approval(self, approval_id: str) -> Optional[Dict[str, Any]]:
        """Retrieves a trusted approval record by its approval_id."""
        conn = self._get_connection()
        conn.row_factory = sqlite3.Row
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT * FROM trusted_approvals WHERE approval_id = ?",
                (approval_id,),
            )
            row = cursor.fetchone()
            if not row:
                return None
            d = self._row_to_dict(row)
            d["claimed_attempt_id"] = d.get("claimed_by_attempt_id")
            return d
        finally:
            conn.close()

    def list_pending_approvals(
        self,
        task_id: Optional[str] = None,
        session_id: Optional[str] = None,
        parent_task_id: Optional[str] = None,
    ) -> list[Dict[str, Any]]:
        """
        Retrieves all active, unexpired PENDING approval records for the current process instance.
        Optionally filtered by task_id, session_id, or parent_task_id.
        """
        now = time.time()
        conn = self._get_connection()
        conn.row_factory = sqlite3.Row
        try:
            clauses = ["status = 'PENDING'", "expires_at_utc > ?", "process_instance_id = ?"]
            params: list[Any] = [now, self.process_instance_id]
            if task_id:
                clauses.append("task_id = ?")
                params.append(task_id)
            if session_id:
                clauses.append("session_id = ?")
                params.append(session_id)
            if parent_task_id:
                clauses.append("parent_task_id = ?")
                params.append(parent_task_id)
            sql = (
                "SELECT * FROM trusted_approvals WHERE "
                + " AND ".join(clauses)
                + " ORDER BY created_at_utc ASC"
            )
            rows = conn.execute(sql, tuple(params)).fetchall()
            return [self._row_to_dict(r) for r in rows]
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
        parent_task_id: str = "",
        step_id: str = "",
        plan_id: str = "",
        plan_version: str = "",
        attempt_id: str = "",
        request_id: str = "",
        confirmation_id: str = "",
    ) -> str:
        """
        Creates a new PENDING approval record in trusted_approvals and logs an audit event,
        deduplicating active unexpired PENDING requests for identical step/payload bindings.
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
            # Idempotent deduplication for active unexpired PENDING approval
            cursor.execute(
                """
                SELECT approval_id FROM trusted_approvals
                WHERE task_id = ?
                  AND tool_name = ?
                  AND operation = ?
                  AND canonical_resource_id = ?
                  AND canonical_arg_digest = ?
                  AND parent_task_id = ?
                  AND step_id = ?
                  AND plan_id = ?
                  AND plan_version = ?
                  AND status = 'PENDING'
                  AND process_instance_id = ?
                  AND expires_at_utc > ?
                LIMIT 1
                """,
                (
                    task_id,
                    tool_name,
                    operation,
                    canonical_resource_id,
                    canonical_arg_digest,
                    parent_task_id or "",
                    step_id or "",
                    plan_id or "",
                    str(plan_version or ""),
                    self.process_instance_id,
                    now,
                ),
            )
            existing = cursor.fetchone()
            if existing:
                existing_id = existing[0] if not isinstance(existing, sqlite3.Row) else existing["approval_id"]
                if confirmation_id or attempt_id:
                    cursor.execute(
                        """
                        UPDATE trusted_approvals
                        SET confirmation_id = COALESCE(NULLIF(?, ''), confirmation_id),
                            attempt_id = COALESCE(NULLIF(?, ''), attempt_id)
                        WHERE approval_id = ?
                        """,
                        (confirmation_id or "", attempt_id or "", existing_id),
                    )
                cursor.execute("COMMIT;")
                return existing_id

            cursor.execute(
                """
                INSERT INTO trusted_approvals (
                    approval_id,
                    task_id,
                    parent_task_id,
                    step_id,
                    plan_id,
                    plan_version,
                    attempt_id,
                    request_id,
                    confirmation_id,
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
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?)
                """,
                (
                    approval_id,
                    task_id,
                    parent_task_id or "",
                    step_id or "",
                    plan_id or "",
                    str(plan_version or ""),
                    attempt_id or "",
                    request_id or "",
                    confirmation_id or "",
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
                attempt_id=attempt_id or None,
                approval_id=approval_id,
                process_instance_id=self.process_instance_id,
                details={
                    "parent_task_id": parent_task_id or "",
                    "step_id": step_id or "",
                    "plan_id": plan_id or "",
                    "plan_version": str(plan_version or ""),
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
        session_id: Optional[str] = None,
        expected_parent_task_id: Optional[str] = None,
        expected_step_id: Optional[str] = None,
        expected_plan_id: Optional[str] = None,
        expected_plan_version: Optional[str] = None,
        reason: str = "",
        **kwargs: Any,
    ) -> bool:
        """
        Transitions a PENDING approval to APPROVED or REJECTED after strict identity
        and payload digest verification.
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
                SELECT task_id, status, process_instance_id, expires_at_utc,
                       session_id, parent_task_id, step_id, plan_id, plan_version,
                       tool_name, canonical_arg_digest
                FROM trusted_approvals
                WHERE approval_id = ?
                """,
                (approval_id,),
            )
            row = cursor.fetchone()
            if not row:
                raise ApprovalNotFoundError(f"Approval '{approval_id}' does not exist.")

            (
                task_id,
                current_status,
                proc_id,
                expires_at,
                row_session_id,
                row_parent_task_id,
                row_step_id,
                row_plan_id,
                row_plan_version,
                row_tool_name,
                row_arg_digest,
            ) = row
            if proc_id != self.process_instance_id:
                raise ProcessInstanceMismatchError(
                    f"Approval belongs to process '{proc_id}', not '{self.process_instance_id}'."
                )
            if session_id and row_session_id and session_id != row_session_id:
                raise ApprovalBindingMismatchError(
                    f"Session mismatch: caller='{session_id}' != bound='{row_session_id}'."
                )
            if expected_parent_task_id and row_parent_task_id and expected_parent_task_id != row_parent_task_id:
                raise ApprovalBindingMismatchError(
                    f"Parent task mismatch: caller='{expected_parent_task_id}' != bound='{row_parent_task_id}'."
                )
            if expected_step_id and row_step_id and expected_step_id != row_step_id:
                raise ApprovalBindingMismatchError(
                    f"Step mismatch: caller='{expected_step_id}' != bound='{row_step_id}'."
                )
            if expected_plan_id and row_plan_id and expected_plan_id != row_plan_id:
                raise ApprovalBindingMismatchError(
                    f"Plan mismatch: caller='{expected_plan_id}' != bound='{row_plan_id}'."
                )
            if expected_plan_version and row_plan_version and str(expected_plan_version) != str(row_plan_version):
                raise ApprovalBindingMismatchError(
                    f"Plan version mismatch: caller='{expected_plan_version}' != bound='{row_plan_version}'."
                )
            if approved_arguments is not None:
                clean_approved_args = {
                    k: v for k, v in approved_arguments.items()
                    if not str(k).startswith("_") and k not in ("capability", "attempt_id")
                }
                caller_digest = compute_payload_sha256(canonicalize_arguments(clean_approved_args))
                if caller_digest != row_arg_digest:
                    # Normalize omitted optional schema defaults (e.g., recursive=False) deterministically
                    normalized_with_defaults = dict(clean_approved_args)
                    try:
                        resolver = self._tool_defaults_resolver or get_tool_defaults_resolver()
                        if resolver is not None:
                            defaults_map = resolver(row_tool_name) or {}
                            for p_name, p_def_val in defaults_map.items():
                                if p_name not in normalized_with_defaults and p_def_val is not None:
                                    normalized_with_defaults[p_name] = p_def_val
                    except Exception:
                        pass
                    norm_digest = compute_payload_sha256(canonicalize_arguments(normalized_with_defaults))
                    if norm_digest != row_arg_digest:
                        raise ApprovalBindingMismatchError(
                            f"Approved arguments SHA-256 mismatch for approval '{approval_id}'."
                        )
            if current_status != "PENDING":
                raise InvalidApprovalStateError(
                    f"Approval '{approval_id}' is in status '{current_status}', expected 'PENDING'."
                )
            if expires_at <= now:
                cursor.execute(
                    "UPDATE trusted_approvals SET status = 'EXPIRED', reason = 'Approval expired' WHERE approval_id = ?",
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
                    approval_method = ?,
                    resolved_by = ?,
                    resolved_at_utc = ?,
                    reason = ?
                WHERE approval_id = ?
                  AND status = 'PENDING'
                  AND process_instance_id = ?
                  AND expires_at_utc > ?
                """,
                (
                    target_status,
                    now if approved else None,
                    approved_by,
                    approval_method,
                    approved_by,
                    now,
                    reason or "",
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
                    "parent_task_id": row_parent_task_id or "",
                    "step_id": row_step_id or "",
                    "reason": reason or "",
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
                SELECT task_id, parent_task_id, plan_id, plan_version, session_id, tool_name, operation,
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
                app_parent_task_id,
                app_plan_id,
                app_plan_version,
                app_session_id,
                app_tool,
                app_op,
                app_resource,
                app_arg_digest,
                app_status,
                app_proc_id,
                app_expires_at,
            ) = app_row

            # Step 2.5: Phase 9E authoritative plan/modification fencing check inside same transaction
            if app_plan_id:
                try:
                    p_row = cursor.execute(
                        "SELECT status, is_active FROM task_plans WHERE plan_id = ? LIMIT 1",
                        (app_plan_id,),
                    ).fetchone()
                    if p_row is not None:
                        p_status, p_active = str(p_row[0] or ""), int(p_row[1] or 0)
                        if p_status in ("FENCED", "SUPERSEDED", "CANCELLED", "REJECTED", "FAILED"):
                            raise InvalidApprovalStateError(
                                f"Approval '{approval_id}' belongs to fenced/superseded plan '{app_plan_id}' ({p_status})."
                            )
                        eff_parent = app_parent_task_id or ""
                        if not eff_parent and ":" in str(app_task_id or ""):
                            eff_parent = str(app_task_id).split(":", 1)[0]
                        if eff_parent:
                            other_active = cursor.execute(
                                "SELECT plan_id FROM task_plans WHERE task_id = ? AND is_active = 1 LIMIT 1",
                                (eff_parent,),
                            ).fetchone()
                            if other_active is not None and str(other_active[0]) != str(app_plan_id):
                                raise InvalidApprovalStateError(
                                    f"Approval '{approval_id}' plan '{app_plan_id}' is superseded by '{other_active[0]}'."
                                )
                            if p_active == 0 and other_active is None:
                                ct_row = cursor.execute(
                                    "SELECT modification_pending FROM canonical_tasks WHERE task_id = ? LIMIT 1",
                                    (eff_parent,),
                                ).fetchone()
                                if ct_row is not None and int(ct_row[0] or 0) == 1:
                                    raise InvalidApprovalStateError(
                                        f"Approval '{approval_id}' is fenced during active task modification."
                                    )
                except sqlite3.OperationalError:
                    pass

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

    def _ensure_phase9d_columns(self) -> None:
        """Ensure approval tables and Phase 9D binding columns via canonical persistence migrations."""
        from persistence.database import get_sqlite_lock
        from persistence.migrations import ensure_task_approval_schema

        conn = self._get_connection()
        try:
            ensure_task_approval_schema(conn, lock=get_sqlite_lock(self.db_path, owner_key="approval"))
        finally:
            conn.close()

    def _row_to_dict(self, row: sqlite3.Row) -> Dict[str, Any]:
        """Normalizes a trusted_approvals SQLite row into a clean dictionary with safe arguments."""
        d = dict(row)
        raw_args = d.get("canonical_args_json") or "{}"
        try:
            parsed = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
        except Exception:
            parsed = {}
        d["arguments"] = {
            k: v for k, v in parsed.items()
            if not str(k).startswith("_") and k not in ("capability", "signature", "secret", "token")
        } if isinstance(parsed, dict) else {}
        return d

    def find_valid_approved_approval(
        self,
        task_id: str,
        tool_name: str,
        operation: str,
        canonical_resource_id: str,
        canonical_arg_digest: str,
        parent_task_id: str = "",
        step_id: str = "",
        plan_id: str = "",
        plan_version: str = "",
        session_id: str = "",
    ) -> Optional[Dict[str, Any]]:
        """
        Finds an unexpired APPROVED record strictly matching task, tool, operation,
        resource, normalized payload SHA-256, and any bound parent/step/plan/session identity.
        """
        now = time.time()
        conn = self._get_connection()
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT * FROM trusted_approvals
                WHERE task_id = ?
                  AND tool_name = ?
                  AND operation = ?
                  AND canonical_resource_id = ?
                  AND canonical_arg_digest = ?
                  AND status = 'APPROVED'
                  AND expires_at_utc >= ?
                ORDER BY approved_at_utc DESC, created_at_utc DESC
                """,
                (task_id, tool_name, operation, canonical_resource_id, canonical_arg_digest, now),
            ).fetchall()
            for r in rows:
                d = self._row_to_dict(r)
                if d.get("parent_task_id") and parent_task_id and d["parent_task_id"] != parent_task_id:
                    continue
                if d.get("step_id") and step_id and d["step_id"] != step_id:
                    continue
                if d.get("plan_id") and plan_id and d["plan_id"] != plan_id:
                    continue
                if d.get("plan_version") and plan_version and str(d["plan_version"]) != str(plan_version):
                    continue
                if d.get("session_id") and session_id and d["session_id"] != session_id:
                    continue
                return d
            return None
        finally:
            conn.close()

    def find_approval_by_confirmation_id(self, confirmation_id: str) -> Optional[Dict[str, Any]]:
        """Looks up an approval record by linked confirmation_id."""
        if not confirmation_id:
            return None
        conn = self._get_connection()
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                "SELECT * FROM trusted_approvals WHERE confirmation_id = ? ORDER BY created_at_utc DESC LIMIT 1",
                (confirmation_id,),
            ).fetchone()
            return self._row_to_dict(row) if row else None
        finally:
            conn.close()

    def expire_overdue_approvals(self, now: Optional[float] = None) -> list[Dict[str, Any]]:
        """Transitions expired PENDING approvals to EXPIRED and returns their records."""
        ts = now if now is not None else time.time()
        expired: list[Dict[str, Any]] = []
        conn = self._get_connection()
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        try:
            cursor.execute("BEGIN IMMEDIATE;")
            rows = cursor.execute(
                """
                SELECT * FROM trusted_approvals
                WHERE status = 'PENDING' AND expires_at_utc < ?
                """,
                (ts,),
            ).fetchall()
            for r in rows:
                d = self._row_to_dict(r)
                cursor.execute(
                    """
                    UPDATE trusted_approvals
                    SET status = 'EXPIRED',
                        revoked_at_utc = ?,
                        revocation_reason = 'APPROVAL_TTL_EXPIRED',
                        reason = 'Approval expired'
                    WHERE approval_id = ? AND status = 'PENDING'
                    """,
                    (ts, d["approval_id"]),
                )
                if cursor.rowcount == 1:
                    d["status"] = "EXPIRED"
                    d["reason"] = "Approval expired"
                    expired.append(d)
                    if self.audit_ledger:
                        self.audit_ledger.append_entry_in_tx(
                            cursor=cursor,
                            event_type="APPROVAL_EXPIRED",
                            task_id=d["task_id"],
                            attempt_id=None,
                            approval_id=d["approval_id"],
                            process_instance_id=self.process_instance_id,
                            details={"expires_at_utc": d.get("expires_at_utc"), "expired_at_utc": ts},
                            timestamp_utc=ts,
                        )
            cursor.execute("COMMIT;")
            return expired
        except Exception:
            cursor.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def revoke_approvals_for_task(self, task_or_parent_id: str, reason: str = "TASK_CANCELLED") -> int:
        """Revokes all PENDING and unclaimed APPROVED approvals belonging to a task or parent task."""
        if not task_or_parent_id:
            return 0
        now = time.time()
        conn = self._get_connection()
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        count = 0
        try:
            cursor.execute("BEGIN IMMEDIATE;")
            rows = cursor.execute(
                """
                SELECT approval_id, task_id, status
                FROM trusted_approvals
                WHERE (task_id = ? OR parent_task_id = ? OR task_id LIKE ?)
                  AND status IN ('PENDING', 'APPROVED')
                """,
                (task_or_parent_id, task_or_parent_id, f"{task_or_parent_id}:%"),
            ).fetchall()
            for r in rows:
                appr_id = r["approval_id"]
                tid = r["task_id"]
                cursor.execute(
                    """
                    UPDATE trusted_approvals
                    SET status = 'REVOKED',
                        revoked_at_utc = ?,
                        revocation_reason = ?,
                        reason = ?
                    WHERE approval_id = ? AND status IN ('PENDING', 'APPROVED')
                    """,
                    (now, reason, reason, appr_id),
                )
                if cursor.rowcount == 1:
                    count += 1
                    if self.audit_ledger:
                        self.audit_ledger.append_entry_in_tx(
                            cursor=cursor,
                            event_type="APPROVAL_REVOKED",
                            task_id=tid,
                            attempt_id=None,
                            approval_id=appr_id,
                            process_instance_id=self.process_instance_id,
                            details={"reason": reason, "previous_status": r["status"]},
                            timestamp_utc=now,
                        )
            cursor.execute("COMMIT;")
            return count
        except Exception:
            cursor.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def revoke_all_active_approvals(self, reason: str = "EMERGENCY_STOP") -> int:
        """Atomically revokes all PENDING and unclaimed APPROVED approvals across tasks."""
        now = time.time()
        conn = self._get_connection()
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        count = 0
        try:
            cursor.execute("BEGIN IMMEDIATE;")
            rows = cursor.execute(
                """
                SELECT approval_id, task_id, status
                FROM trusted_approvals
                WHERE status IN ('PENDING', 'APPROVED')
                """
            ).fetchall()
            for r in rows:
                appr_id = r["approval_id"]
                tid = r["task_id"]
                cursor.execute(
                    """
                    UPDATE trusted_approvals
                    SET status = 'REVOKED',
                        revoked_at_utc = ?,
                        revocation_reason = ?,
                        reason = ?
                    WHERE approval_id = ? AND status IN ('PENDING', 'APPROVED')
                    """,
                    (now, reason, reason, appr_id),
                )
                if cursor.rowcount == 1:
                    count += 1
                    if self.audit_ledger:
                        self.audit_ledger.append_entry_in_tx(
                            cursor=cursor,
                            event_type="APPROVAL_REVOKED",
                            task_id=tid,
                            attempt_id=None,
                            approval_id=appr_id,
                            process_instance_id=self.process_instance_id,
                            details={"reason": reason, "previous_status": r["status"]},
                            timestamp_utc=now,
                        )
            cursor.execute("COMMIT;")
            return count
        except Exception:
            cursor.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def revoke_approvals_for_plan(
        self,
        parent_task_id: str,
        *,
        plan_id: Optional[str] = None,
        obsolete_plan_version: Optional[int] = None,
        step_ids: Optional[List[str]] = None,
        reason: str = "PLAN_SUPERSEDED",
    ) -> list[str]:
        """Atomically revokes PENDING and unclaimed APPROVED approvals for an obsolete plan version."""
        if not parent_task_id:
            return []
        now = time.time()
        revoked_ids: list[str] = []
        step_filter = set(step_ids or [])
        conn = self._get_connection()
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        try:
            cursor.execute("BEGIN IMMEDIATE;")
            rows = cursor.execute(
                """
                SELECT approval_id, task_id, step_id, plan_id, plan_version, status
                FROM trusted_approvals
                WHERE (parent_task_id = ? OR task_id = ? OR task_id LIKE ?)
                  AND status IN ('PENDING', 'APPROVED')
                """,
                (parent_task_id, parent_task_id, f"{parent_task_id}:%"),
            ).fetchall()
            for r in rows:
                r_plan_id = str(r["plan_id"] or "")
                r_plan_ver_raw = str(r["plan_version"] or "").strip()
                r_step_id = str(r["step_id"] or "")
                if plan_id and r_plan_id and r_plan_id != plan_id:
                    continue
                if obsolete_plan_version is not None and r_plan_ver_raw.isdigit():
                    if int(r_plan_ver_raw) > int(obsolete_plan_version):
                        continue
                if step_filter and r_step_id and r_step_id not in step_filter:
                    continue
                appr_id = r["approval_id"]
                tid = r["task_id"]
                cursor.execute(
                    """
                    UPDATE trusted_approvals
                    SET status = 'REVOKED',
                        revoked_at_utc = ?,
                        revocation_reason = ?,
                        reason = ?
                    WHERE approval_id = ? AND status IN ('PENDING', 'APPROVED')
                    """,
                    (now, reason, reason, appr_id),
                )
                if cursor.rowcount == 1:
                    revoked_ids.append(appr_id)
                    if self.audit_ledger:
                        self.audit_ledger.append_entry_in_tx(
                            cursor=cursor,
                            event_type="APPROVAL_REVOKED",
                            task_id=tid,
                            attempt_id=None,
                            approval_id=appr_id,
                            process_instance_id=self.process_instance_id,
                            details={
                                "reason": reason,
                                "previous_status": r["status"],
                                "plan_id": r_plan_id,
                                "plan_version": r_plan_ver_raw,
                                "step_id": r_step_id,
                            },
                            timestamp_utc=now,
                        )
            cursor.execute("COMMIT;")
            return revoked_ids
        except Exception:
            cursor.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def rebind_approved_approval_for_recovery(self, approval_id: str) -> bool:
        """
        Safely rebinds an unclaimed, unexpired APPROVED record from a dead process
        to the current live process_instance_id during durable recovery, writing an
        audit ledger entry. Refuses claimed, consumed, expired, or non-APPROVED rows.
        """
        now = time.time()
        conn = self._get_connection()
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        try:
            cursor.execute("BEGIN IMMEDIATE;")
            row = cursor.execute(
                """
                SELECT task_id, status, process_instance_id, expires_at_utc, claimed_by_attempt_id
                FROM trusted_approvals
                WHERE approval_id = ?
                """,
                (approval_id,),
            ).fetchone()
            if not row:
                cursor.execute("ROLLBACK;")
                return False
            if row["status"] != "APPROVED" or row["claimed_by_attempt_id"] is not None:
                cursor.execute("ROLLBACK;")
                return False
            if row["expires_at_utc"] <= now:
                cursor.execute(
                    "UPDATE trusted_approvals SET status = 'EXPIRED', reason = 'Expired before recovery' WHERE approval_id = ?",
                    (approval_id,),
                )
                cursor.execute("COMMIT;")
                return False
            old_proc = row["process_instance_id"]
            if old_proc == self.process_instance_id:
                cursor.execute("ROLLBACK;")
                return True
            cursor.execute(
                """
                UPDATE trusted_approvals
                SET process_instance_id = ?
                WHERE approval_id = ? AND status = 'APPROVED' AND claimed_by_attempt_id IS NULL AND expires_at_utc > ?
                """,
                (self.process_instance_id, approval_id, now),
            )
            if cursor.rowcount != 1:
                cursor.execute("ROLLBACK;")
                return False
            if self.audit_ledger:
                self.audit_ledger.append_entry_in_tx(
                    cursor=cursor,
                    event_type="APPROVAL_RECOVERED_BINDING",
                    task_id=row["task_id"],
                    attempt_id=None,
                    approval_id=approval_id,
                    process_instance_id=self.process_instance_id,
                    details={"previous_process_instance_id": old_proc},
                    timestamp_utc=now,
                )
            cursor.execute("COMMIT;")
            return True
        except Exception:
            cursor.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def get_approvals_for_parent_or_task(self, task_or_parent_id: str) -> list[Dict[str, Any]]:
        """Returns all approval records associated with a parent_task_id or child task_id."""
        if not task_or_parent_id:
            return []
        conn = self._get_connection()
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT * FROM trusted_approvals
                WHERE task_id = ? OR parent_task_id = ? OR task_id LIKE ?
                ORDER BY created_at_utc ASC
                """,
                (task_or_parent_id, task_or_parent_id, f"{task_or_parent_id}:%"),
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]
        finally:
            conn.close()

    @staticmethod
    def to_public_approval_dict(rec: Dict[str, Any]) -> Dict[str, Any]:
        """Projects an internal approval row into a UI/API-safe dictionary without capabilities or secrets."""
        from datetime import datetime, timezone

        def _iso(val: Any) -> Optional[str]:
            if not val:
                return None
            if isinstance(val, str):
                return val
            try:
                return datetime.fromtimestamp(float(val), tz=timezone.utc).isoformat()
            except Exception:
                return None

        raw_args = rec.get("arguments")
        if not isinstance(raw_args, dict):
            try:
                raw_args = json.loads(rec.get("canonical_args_json") or "{}")
            except Exception:
                raw_args = {}
        safe_args = {
            k: v for k, v in (raw_args or {}).items()
            if not str(k).startswith("_") and k not in ("capability", "signature", "secret", "token", "password", "api_key")
        }
        return {
            "approval_id": rec.get("approval_id", ""),
            "confirmation_id": rec.get("confirmation_id") or None,
            "task_id": rec.get("task_id"),
            "parent_task_id": rec.get("parent_task_id") or None,
            "step_id": rec.get("step_id") or None,
            "plan_id": rec.get("plan_id") or None,
            "plan_version": rec.get("plan_version") or None,
            "session_id": rec.get("session_id") or None,
            "tool_name": rec.get("tool_name", ""),
            "operation": rec.get("operation", ""),
            "arguments": safe_args,
            "canonical_resource_id": rec.get("canonical_resource_id") or None,
            "canonical_arg_digest": rec.get("canonical_arg_digest") or None,
            "human_preview_text": rec.get("human_preview_text", ""),
            "risk_level": rec.get("risk_level", "CONFIRMATION_REQUIRED"),
            "status": rec.get("status", "PENDING"),
            "reason": rec.get("reason") or rec.get("revocation_reason") or None,
            "created_at_utc": _iso(rec.get("created_at_utc")) or "",
            "expires_at_utc": _iso(rec.get("expires_at_utc")),
        }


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
                from persistence.database import resolve_task_database_path
                effective_db_path = resolve_task_database_path(db_path)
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
    "register_tool_defaults_resolver",
    "get_tool_defaults_resolver",
    "get_approval_manager",
    "reset_approval_manager",
]


