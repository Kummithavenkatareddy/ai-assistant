"""
Authoritative Task State and Execution Ownership Persistence for Sam.
core/task_state_store.py

Provides durable, atomic SQLite-backed task state transitions and execution ownership.
Guarantees:
- Single authoritative terminal outcome: COMPLETED, FAILED, or CANCELLED.
- Atomic state transitions using conditional UPDATEs:
    UPDATE tasks SET status = ?, terminal_at = ? WHERE task_id = ? AND status NOT IN ('COMPLETED', 'FAILED', 'CANCELLED', 'SUCCEEDED')
- Execution ownership tracking: prevents foreground timeout from racing with detached tail callbacks.
- Exactly one user-facing response per task lifecycle.
"""

from __future__ import annotations

import os
import sqlite3
import time
import json
import threading
import uuid
from contextlib import contextmanager
from typing import Optional, Dict, Any, Tuple, List, Union
from logs.logger import logger
from contracts.task_state import (
    CanonicalTaskState,
    TaskStateEnum,
    TERMINAL_TASK_STATES,
    VALID_TASK_TRANSITIONS,
)

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DEFAULT_DB_PATH = os.path.join(_REPO_ROOT, "database", "memory.db")


def get_canonical_database_path() -> str:
    """Resolves authoritative database path prioritizing SAM_DATABASE_PATH, SAM_DATA_DIR, and repo root."""
    if os.environ.get("SAM_DATABASE_PATH"):
        return os.path.abspath(os.environ["SAM_DATABASE_PATH"])
    if os.environ.get("SAM_DATA_DIR"):
        return os.path.abspath(os.path.join(os.environ["SAM_DATA_DIR"], "database", "memory.db"))
    return os.path.abspath(_DEFAULT_DB_PATH)

TERMINAL_STATES = frozenset({"COMPLETED", "SUCCEEDED", "FAILED", "CANCELLED"})


class TaskStateStore:
    """
    Authoritative SQLite store for durable task lifecycle and execution ownership.
    Reuses existing database/memory.db.
    """
    _instance: Optional["TaskStateStore"] = None
    _lock = threading.Lock()

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = db_path or get_canonical_database_path()
        db_dir = os.path.dirname(self.db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        self._db_lock = threading.RLock()
        self._bootstrap()

    @classmethod
    def get_instance(cls, db_path: Optional[str] = None) -> "TaskStateStore":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls(db_path)
            return cls._instance

    @classmethod
    def set_instance(cls, instance: Optional["TaskStateStore"]) -> None:
        with cls._lock:
            cls._instance = instance

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _bootstrap(self) -> None:
        """Bootstraps durable task, execution, event, and pending workflow tables."""
        with self._db_lock:
            with self._conn() as conn:
                conn.executescript("""
                    CREATE TABLE IF NOT EXISTS tasks (
                        task_id      TEXT PRIMARY KEY,
                        workflow_id  TEXT NOT NULL DEFAULT '',
                        action       TEXT NOT NULL DEFAULT '',
                        status       TEXT NOT NULL DEFAULT 'RUNNING',
                        created_at   REAL NOT NULL,
                        updated_at   REAL NOT NULL,
                        terminal_at  REAL
                    );

                    CREATE INDEX IF NOT EXISTS idx_tasks_status
                        ON tasks(status);

                    CREATE TABLE IF NOT EXISTS canonical_tasks (
                        task_id             TEXT PRIMARY KEY,
                        session_id          TEXT NOT NULL DEFAULT '',
                        conversation_id     TEXT NOT NULL DEFAULT '',
                        parent_task_id      TEXT,
                        goal                TEXT NOT NULL DEFAULT '',
                        intent              TEXT NOT NULL DEFAULT '',
                        status              TEXT NOT NULL DEFAULT 'CREATED',
                        priority            TEXT NOT NULL DEFAULT 'NORMAL',
                        current_milestone   TEXT,
                        current_state       TEXT NOT NULL DEFAULT 'CREATED',
                        variables           TEXT NOT NULL DEFAULT '{}',
                        constraints         TEXT NOT NULL DEFAULT '[]',
                        required_resources  TEXT NOT NULL DEFAULT '[]',
                        active_agent        TEXT,
                        active_tool         TEXT,
                        pending_question    TEXT,
                        pending_user_input  TEXT,
                        pending_input_schema TEXT NOT NULL DEFAULT '{}',
                        waiting_reason      TEXT,
                        waiting_since       REAL,
                        resumable           INTEGER NOT NULL DEFAULT 1,
                        checkpoints         TEXT NOT NULL DEFAULT '[]',
                        verified_artifacts  TEXT NOT NULL DEFAULT '[]',
                        recovery_state      TEXT NOT NULL DEFAULT '{}',
                        retry_count         INTEGER NOT NULL DEFAULT 0,
                        task_deadline       REAL,
                        context_version     INTEGER NOT NULL DEFAULT 1,
                        task_version        INTEGER NOT NULL DEFAULT 1,
                        created_at          REAL NOT NULL,
                        updated_at          REAL NOT NULL,
                        completed_at        REAL
                    );

                    CREATE INDEX IF NOT EXISTS idx_canonical_tasks_status
                        ON canonical_tasks(status);

                    CREATE INDEX IF NOT EXISTS idx_canonical_tasks_session
                        ON canonical_tasks(session_id);

                    CREATE INDEX IF NOT EXISTS idx_canonical_tasks_conversation
                        ON canonical_tasks(conversation_id);

                    CREATE TABLE IF NOT EXISTS task_executions (
                        execution_id    TEXT PRIMARY KEY,
                        task_id         TEXT NOT NULL,
                        execution_owner TEXT NOT NULL DEFAULT 'FOREGROUND',
                        status          TEXT NOT NULL DEFAULT 'RUNNING',
                        started_at      REAL NOT NULL,
                        finished_at     REAL,
                        FOREIGN KEY(task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
                    );

                    CREATE INDEX IF NOT EXISTS idx_te_task_owner
                        ON task_executions(task_id, execution_owner);

                    CREATE TABLE IF NOT EXISTS task_events (
                        event_id     INTEGER PRIMARY KEY AUTOINCREMENT,
                        task_id      TEXT NOT NULL,
                        execution_id TEXT NOT NULL DEFAULT '',
                        event_type   TEXT NOT NULL,
                        timestamp    REAL NOT NULL,
                        payload      TEXT NOT NULL DEFAULT '{}'
                    );

                    CREATE INDEX IF NOT EXISTS idx_te_task_event
                        ON task_events(task_id, event_type);

                    CREATE TABLE IF NOT EXISTS pending_workflows (
                        workflow_id   TEXT PRIMARY KEY,
                        task_id       TEXT NOT NULL,
                        expected_slot TEXT NOT NULL DEFAULT '',
                        state         TEXT NOT NULL DEFAULT 'WAITING_FOR_USER',
                        updated_at    REAL NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS browser_task_contexts (
                        task_id                  TEXT PRIMARY KEY,
                        goal_id                  TEXT NOT NULL DEFAULT '',
                        browser_session_id       TEXT NOT NULL DEFAULT '',
                        profile_id               TEXT NOT NULL DEFAULT '',
                        context_id               TEXT NOT NULL DEFAULT '',
                        task_tab_id              TEXT NOT NULL DEFAULT '',
                        page_id                  TEXT NOT NULL DEFAULT '',
                        goal                     TEXT NOT NULL DEFAULT '',
                        status                   TEXT NOT NULL DEFAULT 'CREATED',
                        current_milestone        TEXT NOT NULL DEFAULT '',
                        completed_milestones     TEXT NOT NULL DEFAULT '[]',
                        pending_milestones       TEXT NOT NULL DEFAULT '[]',
                        variables                TEXT NOT NULL DEFAULT '{}',
                        constraints              TEXT NOT NULL DEFAULT '{}',
                        decisions                TEXT NOT NULL DEFAULT '[]',
                        recent_actions           TEXT NOT NULL DEFAULT '[]',
                        last_observation_summary TEXT NOT NULL DEFAULT '',
                        last_verified_state      TEXT NOT NULL DEFAULT '{}',
                        checkpoints              TEXT NOT NULL DEFAULT '[]',
                        pending_user_action      TEXT NOT NULL DEFAULT '{}',
                        recovery_state           TEXT NOT NULL DEFAULT '{}',
                        current_url              TEXT NOT NULL DEFAULT '',
                        current_page_identity    TEXT NOT NULL DEFAULT '',
                        active_tab_id            TEXT NOT NULL DEFAULT '',
                        timestamps               TEXT NOT NULL DEFAULT '{}',
                        page_interaction_mode    TEXT NOT NULL DEFAULT 'AGENT_CONTROLLED',
                        destination_verification TEXT NOT NULL DEFAULT '{}',
                        platform_discovery       TEXT NOT NULL DEFAULT '{}',
                        observation_fingerprint  TEXT NOT NULL DEFAULT '',
                        created_at               REAL NOT NULL,
                        updated_at               REAL NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_btc_status
                        ON browser_task_contexts(status);



                    CREATE TABLE IF NOT EXISTS browser_task_checkpoints (
                        checkpoint_id       INTEGER PRIMARY KEY AUTOINCREMENT,
                        task_id             TEXT NOT NULL,
                        milestone           TEXT NOT NULL DEFAULT '',
                        state               TEXT NOT NULL DEFAULT '',
                        variables           TEXT NOT NULL DEFAULT '{}',
                        current_url         TEXT NOT NULL DEFAULT '',
                        page_identity       TEXT NOT NULL DEFAULT '',
                        decision            TEXT NOT NULL DEFAULT '{}',
                        verification_result TEXT NOT NULL DEFAULT '{}',
                        timestamp           REAL NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_btc_checkpoints_task
                        ON browser_task_checkpoints(task_id);

                    CREATE TABLE IF NOT EXISTS browser_task_events (
                        event_id     INTEGER PRIMARY KEY AUTOINCREMENT,
                        task_id      TEXT NOT NULL,
                        milestone    TEXT NOT NULL DEFAULT '',
                        action       TEXT NOT NULL DEFAULT '',
                        target       TEXT NOT NULL DEFAULT '',
                        result       TEXT NOT NULL DEFAULT '',
                        verification TEXT NOT NULL DEFAULT '{}',
                        timestamp    REAL NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_bte_task
                        ON browser_task_events(task_id);
                    CREATE TABLE IF NOT EXISTS trusted_approvals (
                        approval_id             TEXT PRIMARY KEY,
                        task_id                 TEXT NOT NULL,
                        parent_task_id          TEXT NOT NULL DEFAULT '',
                        step_id                 TEXT NOT NULL DEFAULT '',
                        plan_id                 TEXT NOT NULL DEFAULT '',
                        plan_version            TEXT NOT NULL DEFAULT '',
                        attempt_id              TEXT NOT NULL DEFAULT '',
                        request_id              TEXT NOT NULL DEFAULT '',
                        confirmation_id         TEXT NOT NULL DEFAULT '',
                        session_id              TEXT NOT NULL,
                        turn_id                 TEXT NOT NULL DEFAULT '',
                        agent_identity          TEXT NOT NULL,
                        tool_name               TEXT NOT NULL,
                        operation               TEXT NOT NULL DEFAULT '',
                        resource_type           TEXT NOT NULL DEFAULT '',
                        canonical_resource_id   TEXT NOT NULL,
                        canonical_arg_digest    TEXT NOT NULL,
                        canonical_args_json     TEXT NOT NULL,
                        human_preview_text      TEXT NOT NULL,
                        risk_level              TEXT NOT NULL CHECK (risk_level IN ('SAFE', 'CONFIRMATION_REQUIRED', 'DANGEROUS')),
                        approval_method         TEXT CHECK (approval_method IS NULL OR approval_method IN ('UI_BUTTON', 'VOICE_AFFIRMATION', 'SYSTEM_POLICY')),
                        approved_by             TEXT,
                        resolved_by             TEXT,
                        resolved_at_utc         REAL,
                        reason                  TEXT NOT NULL DEFAULT '',
                        status                  TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED', 'CLAIMED', 'CONSUMED', 'FAILED_EXECUTION', 'EXPIRED', 'REVOKED')),
                        process_instance_id     TEXT NOT NULL,
                        created_at_utc          REAL NOT NULL,
                        expires_at_utc          REAL NOT NULL,
                        approved_at_utc         REAL,
                        claimed_at_utc          REAL,
                        claimed_by_lease_id     TEXT,
                        claimed_by_attempt_id   TEXT,
                        consumed_at_utc         REAL,
                        revoked_at_utc          REAL,
                        revocation_reason       TEXT
                    );

                    CREATE INDEX IF NOT EXISTS idx_ta_status
                        ON trusted_approvals(status);

                    CREATE INDEX IF NOT EXISTS idx_ta_task
                        ON trusted_approvals(task_id);

                    CREATE INDEX IF NOT EXISTS idx_ta_process
                        ON trusted_approvals(process_instance_id);

                    CREATE TABLE IF NOT EXISTS execution_attempts (
                        attempt_id              TEXT PRIMARY KEY,
                        task_id                 TEXT NOT NULL,
                        lease_id                TEXT NOT NULL,
                        approval_id             TEXT UNIQUE,
                        tool_name               TEXT NOT NULL,
                        operation               TEXT NOT NULL DEFAULT '',
                        canonical_resource_id   TEXT NOT NULL,
                        canonical_arg_digest    TEXT NOT NULL,
                        status                  TEXT NOT NULL DEFAULT 'PREPARING' CHECK (status IN ('PREPARING', 'CAPABILITY_ISSUED', 'INVOKING', 'SUCCEEDED', 'FAILED', 'OUTCOME_UNKNOWN')),
                        process_instance_id     TEXT NOT NULL,
                        capability_id           TEXT,
                        capability_token_hash   TEXT,
                        capability_expires_at_utc REAL,
                        invoked_at_utc          REAL,
                        completed_at_utc        REAL,
                        error_type              TEXT,
                        error_message           TEXT,
                        reconciliation_status   TEXT CHECK (reconciliation_status IS NULL OR reconciliation_status IN ('RECONCILED_SUCCESS', 'RECONCILED_FAILURE', 'INCONCLUSIVE')),
                        reconciled_at_utc       REAL,
                        FOREIGN KEY(approval_id) REFERENCES trusted_approvals(approval_id) ON DELETE RESTRICT
                    );

                    CREATE INDEX IF NOT EXISTS idx_ea_task
                        ON execution_attempts(task_id);

                    CREATE INDEX IF NOT EXISTS idx_ea_status
                        ON execution_attempts(status);

                    CREATE INDEX IF NOT EXISTS idx_ea_process
                        ON execution_attempts(process_instance_id);

                    CREATE TABLE IF NOT EXISTS approval_audit_log (
                        entry_id            INTEGER PRIMARY KEY AUTOINCREMENT,
                        sequence_number     INTEGER NOT NULL UNIQUE,
                        timestamp_utc       REAL NOT NULL,
                        event_type          TEXT NOT NULL,
                        task_id             TEXT NOT NULL,
                        attempt_id          TEXT,
                        approval_id         TEXT,
                        process_instance_id TEXT NOT NULL,
                        details_json        TEXT NOT NULL DEFAULT '{}',
                        prev_hash           TEXT NOT NULL,
                        entry_hash          TEXT NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_aal_sequence
                        ON approval_audit_log(sequence_number);

                    CREATE TABLE IF NOT EXISTS task_plans (
                        plan_id        TEXT PRIMARY KEY,
                        task_id        TEXT NOT NULL,
                        version        INTEGER NOT NULL DEFAULT 1,
                        status         TEXT NOT NULL DEFAULT 'VALIDATED',
                        plan_data      TEXT NOT NULL DEFAULT '{}',
                        created_at     REAL NOT NULL,
                        updated_at     REAL NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_tp_task
                        ON task_plans(task_id);

                    CREATE INDEX IF NOT EXISTS idx_tp_status
                        ON task_plans(status);

                    CREATE TABLE IF NOT EXISTS task_dispatch_claims (
                        claim_id             TEXT PRIMARY KEY,
                        task_id              TEXT NOT NULL,
                        step_id              TEXT NOT NULL DEFAULT '',
                        attempt_id           TEXT NOT NULL,
                        worker_id            TEXT NOT NULL,
                        claim_timestamp      REAL NOT NULL,
                        lease_expiry         REAL NOT NULL,
                        generation           INTEGER NOT NULL DEFAULT 1,
                        status               TEXT NOT NULL DEFAULT 'CLAIMED',
                        created_at           REAL NOT NULL,
                        updated_at           REAL NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_tdc_task_step
                        ON task_dispatch_claims(task_id, step_id);

                    CREATE INDEX IF NOT EXISTS idx_tdc_status
                        ON task_dispatch_claims(status);

                """)
                # Safe column migration for existing databases
                try:
                    cur = conn.execute("PRAGMA table_info(browser_task_contexts)")
                    existing_cols = {row["name"] for row in cur.fetchall()}
                    new_cols = {
                        "profile_id": "TEXT NOT NULL DEFAULT ''",
                        "context_id": "TEXT NOT NULL DEFAULT ''",
                        "task_tab_id": "TEXT NOT NULL DEFAULT ''",
                        "page_id": "TEXT NOT NULL DEFAULT ''",
                        "page_interaction_mode": "TEXT NOT NULL DEFAULT 'AGENT_CONTROLLED'",
                        "destination_verification": "TEXT NOT NULL DEFAULT '{}'",
                        "platform_discovery": "TEXT NOT NULL DEFAULT '{}'",
                        "observation_fingerprint": "TEXT NOT NULL DEFAULT ''",
                    }
                    for col_name, col_def in new_cols.items():
                        if col_name not in existing_cols:
                            conn.execute(f"ALTER TABLE browser_task_contexts ADD COLUMN {col_name} {col_def}")

                    # Check for context_version, pending_input_schema, waiting_since, resumable on canonical_tasks
                    cur = conn.execute("PRAGMA table_info(canonical_tasks)")
                    ct_cols = {r["name"] for r in cur.fetchall()}
                    if "context_version" not in ct_cols:
                        conn.execute("ALTER TABLE canonical_tasks ADD COLUMN context_version INTEGER NOT NULL DEFAULT 1")
                    if "task_version" not in ct_cols:
                        conn.execute("ALTER TABLE canonical_tasks ADD COLUMN task_version INTEGER NOT NULL DEFAULT 1")
                    if "pending_input_schema" not in ct_cols:
                        conn.execute("ALTER TABLE canonical_tasks ADD COLUMN pending_input_schema TEXT NOT NULL DEFAULT '{}'")
                    if "waiting_since" not in ct_cols:
                        conn.execute("ALTER TABLE canonical_tasks ADD COLUMN waiting_since REAL")
                    if "resumable" not in ct_cols:
                        conn.execute("ALTER TABLE canonical_tasks ADD COLUMN resumable INTEGER NOT NULL DEFAULT 1")

                    # Backward-compatible Phase 9D column migrations for trusted_approvals
                    cur = conn.execute("PRAGMA table_info(trusted_approvals)")
                    ta_cols = {r["name"] for r in cur.fetchall()}
                    ta_new_cols = {
                        "parent_task_id": "TEXT NOT NULL DEFAULT ''",
                        "step_id": "TEXT NOT NULL DEFAULT ''",
                        "plan_id": "TEXT NOT NULL DEFAULT ''",
                        "plan_version": "TEXT NOT NULL DEFAULT ''",
                        "attempt_id": "TEXT NOT NULL DEFAULT ''",
                        "request_id": "TEXT NOT NULL DEFAULT ''",
                        "confirmation_id": "TEXT NOT NULL DEFAULT ''",
                        "resolved_by": "TEXT",
                        "resolved_at_utc": "REAL",
                        "reason": "TEXT NOT NULL DEFAULT ''",
                    }
                    for col_name, col_def in ta_new_cols.items():
                        if col_name not in ta_cols:
                            conn.execute(f"ALTER TABLE trusted_approvals ADD COLUMN {col_name} {col_def}")
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_ta_parent ON trusted_approvals(parent_task_id)")
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_ta_session ON trusted_approvals(session_id)")
                except Exception as mig_err:
                    logger.debug(f"[TaskStateStore] Column migration notice: {mig_err}")

                logger.info(f"[TaskStateStore] Task lifecycle tables initialized at {self.db_path}")

    def record_task_created(
        self,
        task_id: str,
        workflow_id: str = "",
        action: str = "",
        status: str = "RUNNING"
    ) -> bool:
        """Records initial task state."""
        now = time.time()
        with self._db_lock:
            try:
                with self._conn() as conn:
                    conn.execute("""
                        INSERT INTO tasks (task_id, workflow_id, action, status, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(task_id) DO UPDATE SET
                            workflow_id = excluded.workflow_id,
                            action = excluded.action,
                            updated_at = excluded.updated_at
                    """, (task_id, workflow_id, action, status, now, now))

                    # Ensure canonical task entry also exists
                    cur = conn.execute("SELECT task_id FROM canonical_tasks WHERE task_id = ?", (task_id,))
                    if not cur.fetchone():
                        conn.execute("""
                            INSERT INTO canonical_tasks (
                                task_id, goal, status, current_state, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?)
                        """, (task_id, action, status, status, now, now))
                return True
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to record task {task_id}: {e}")
                return False

    def start_execution(
        self,
        execution_id: str,
        task_id: str,
        execution_owner: str = "FOREGROUND"
    ) -> bool:
        """Records start of a task execution under an authoritative owner."""
        now = time.time()
        with self._db_lock:
            try:
                with self._conn() as conn:
                    conn.execute("""
                        INSERT INTO task_executions (execution_id, task_id, execution_owner, status, started_at)
                        VALUES (?, ?, ?, 'RUNNING', ?)
                        ON CONFLICT(execution_id) DO UPDATE SET
                            execution_owner = excluded.execution_owner,
                            status = 'RUNNING'
                    """, (execution_id, task_id, execution_owner, now))
                return True
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to start execution {execution_id}: {e}")
                return False

    def transition_execution_owner(
        self,
        task_id: str,
        from_owner: str,
        to_owner: str,
        new_execution_id: Optional[str] = None
    ) -> bool:
        """
        Atomically transfers execution ownership (e.g. FOREGROUND -> DETACHED_TAIL_CALLBACK).
        Prevents the previous owner from subsequently finalizing the task.
        """
        now = time.time()
        with self._db_lock:
            try:
                with self._conn() as conn:
                    # Verify/ensure parent task exists in tasks table to satisfy FK constraint
                    cur = conn.execute("SELECT task_id FROM tasks WHERE task_id = ?", (task_id,))
                    if not cur.fetchone():
                        conn.execute("""
                            INSERT INTO tasks (task_id, workflow_id, action, status, created_at, updated_at)
                            VALUES (?, 'execution_handoff', 'execution_handoff', 'RUNNING', ?, ?)
                        """, (task_id, now, now))

                    # Mark existing running executions from old owner as HANDED_OFF
                    conn.execute("""
                        UPDATE task_executions
                        SET status = 'HANDED_OFF', finished_at = ?
                        WHERE task_id = ? AND execution_owner = ? AND status = 'RUNNING'
                    """, (now, task_id, from_owner))

                    exec_id = new_execution_id or f"exec_{to_owner}_{task_id[:8]}_{int(now)}"
                    conn.execute("""
                        INSERT INTO task_executions (execution_id, task_id, execution_owner, status, started_at)
                        VALUES (?, ?, ?, 'RUNNING', ?)
                    """, (exec_id, task_id, to_owner, now))
                logger.info(
                    f"[TaskStateStore] Transferred execution ownership for task {task_id}: "
                    f"{from_owner} -> {to_owner}"
                )
                return True
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to transfer execution owner: {e}")
                return False

    def get_execution_owner(self, task_id: str) -> Optional[str]:
        """Returns the current active execution owner for a task."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute("""
                        SELECT execution_owner FROM task_executions
                        WHERE task_id = ? AND status = 'RUNNING'
                        ORDER BY started_at DESC LIMIT 1
                    """, (task_id,))
                    row = cur.fetchone()
                    return row["execution_owner"] if row else None
            except Exception:
                return None

    def persist_lifecycle_event(self, task_id: str, event_type: str, payload: Dict[str, Any]) -> int:
        """Strict durable event append; execution must stop if persistence fails."""
        with self._conn() as conn:
            cursor = conn.execute(
                "INSERT INTO task_events (task_id, execution_id, event_type, timestamp, payload) "
                "VALUES (?, '', ?, ?, ?)", (task_id, event_type, time.time(), json.dumps(payload)),
            )
            return cursor.lastrowid

    def record_task_event(
        self,
        task_id: str,
        event_type: str,
        execution_id: str = "",
        payload: Optional[Dict[str, Any]] = None
    ) -> None:
        """Records an immutable event in the task timeline."""
        now = time.time()
        p_str = json.dumps(payload or {})
        with self._db_lock:
            try:
                with self._conn() as conn:
                    conn.execute("""
                        INSERT INTO task_events (task_id, execution_id, event_type, timestamp, payload)
                        VALUES (?, ?, ?, ?, ?)
                    """, (task_id, execution_id, event_type, now, p_str))
            except Exception as e:
                logger.debug(f"[TaskStateStore] Event logging failed: {e}")

    def try_atomic_terminal_transition(
        self,
        task_id: str,
        target_status: str,
        execution_owner: Optional[str] = None,
        reason: str = ""
    ) -> Tuple[bool, str]:
        """
        Atomically transitions a task into a terminal state (COMPLETED, FAILED, CANCELLED).
        
        Guarantees:
        - If task is already in a terminal state, the transition is REJECTED.
        - Exactly one execution path wins the race and becomes authorized to emit terminal user responses.
        - If execution_owner is specified, verifies owner is authorized (not superseded by handoff).
        
        Returns:
            (won_race, authoritative_status)
        """
        norm_target = target_status.upper().strip()
        if norm_target == "SUCCEEDED":
            norm_target = "COMPLETED"

        now = time.time()
        with self._db_lock:
            try:
                with self._conn() as conn:
                    # Check current status
                    cur = conn.execute("SELECT status FROM tasks WHERE task_id = ?", (task_id,))
                    row = cur.fetchone()
                    if not row:
                        # Task wasn't registered in DB yet — insert directly as terminal
                        conn.execute("""
                            INSERT INTO tasks (task_id, status, created_at, updated_at, terminal_at)
                            VALUES (?, ?, ?, ?, ?)
                        """, (task_id, norm_target, now, now, now))
                        return True, norm_target

                    current_status = row["status"]
                    if current_status in TERMINAL_STATES:
                        logger.warning(
                            f"[TaskStateStore] Task {task_id} is already in terminal state '{current_status}'. "
                            f"Rejecting late transition to '{norm_target}' (reason={reason})."
                        )
                        return False, current_status

                    # Check execution owner authorization if provided
                    if execution_owner:
                        cur_exec = conn.execute("""
                            SELECT execution_owner, status FROM task_executions
                            WHERE task_id = ? AND status = 'RUNNING'
                            ORDER BY started_at DESC LIMIT 1
                        """, (task_id,))
                        exec_row = cur_exec.fetchone()
                        if exec_row and exec_row["execution_owner"] != execution_owner:
                            logger.warning(
                                f"[TaskStateStore] Execution owner '{execution_owner}' is superseded by "
                                f"'{exec_row['execution_owner']}' for task {task_id}. "
                                f"Rejecting terminal transition to '{norm_target}'."
                            )
                            return False, current_status

                    # Atomic conditional update
                    upd = conn.execute("""
                        UPDATE tasks
                        SET status = ?, updated_at = ?, terminal_at = ?
                        WHERE task_id = ?
                        AND status NOT IN ('COMPLETED', 'SUCCEEDED', 'FAILED', 'CANCELLED')
                    """, (norm_target, now, now, task_id))

                    if upd.rowcount > 0:
                        # Update running execution record
                        conn.execute("""
                            UPDATE task_executions
                            SET status = ?, finished_at = ?
                            WHERE task_id = ? AND status = 'RUNNING'
                        """, (norm_target, now, task_id))
                        # Update canonical task record if present
                        conn.execute("""
                            UPDATE canonical_tasks
                            SET status = ?, current_state = ?, updated_at = ?, completed_at = ?
                            WHERE task_id = ? AND status NOT IN ('COMPLETED', 'FAILED', 'CANCELLED')
                        """, (norm_target, norm_target, now, now, task_id))
                        logger.info(
                            f"[TaskStateStore] Atomically transitioned task {task_id}: "
                            f"{current_status} -> {norm_target} (reason={reason})"
                        )
                        return True, norm_target
                    else:
                        # Raced with another transition
                        cur2 = conn.execute("SELECT status FROM tasks WHERE task_id = ?", (task_id,))
                        r2 = cur2.fetchone()
                        final_st = r2["status"] if r2 else current_status
                        return False, final_st

            except Exception as e:
                logger.error(f"[TaskStateStore] Atomic transition failed for {task_id}: {e}")
                return False, "ERROR"

    def record_pending_workflow(
        self,
        workflow_id: str,
        task_id: str,
        expected_slot: str,
        state: str = "WAITING_FOR_USER"
    ) -> None:
        """Stores pending workflow slot expectations."""
        now = time.time()
        with self._db_lock:
            try:
                with self._conn() as conn:
                    conn.execute("""
                        INSERT INTO pending_workflows (workflow_id, task_id, expected_slot, state, updated_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(workflow_id) DO UPDATE SET
                            task_id = excluded.task_id,
                            expected_slot = excluded.expected_slot,
                            state = excluded.state,
                            updated_at = excluded.updated_at
                    """, (workflow_id, task_id, expected_slot, state, now))
            except Exception as e:
                logger.debug(f"[TaskStateStore] Failed to record pending workflow: {e}")

    def clear_pending_workflow(self, workflow_id: str) -> None:
        """Clears pending workflow state upon completion or failure."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    conn.execute("DELETE FROM pending_workflows WHERE workflow_id = ? OR task_id = ?", (workflow_id, workflow_id))
            except Exception as e:
                logger.debug(f"[TaskStateStore] Failed to clear pending workflow: {e}")

    # ----------------------------------------------------------------------
    # Canonical Task State Persistence, State Machine & Atomic Transitions
    # ----------------------------------------------------------------------

    def create_canonical_task_once(self, state: CanonicalTaskState) -> bool:
        """Admission only: never overwrite an existing task or its history."""
        with self._conn() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO canonical_tasks "
                "(task_id, session_id, conversation_id, parent_task_id, goal, status, current_state, "
                "priority, variables, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (state.task_id, state.session_id, state.conversation_id, state.parent_task_id,
                 state.goal, state.status, state.status, state.priority, json.dumps(state.variables),
                 time.time(), time.time()),
            )
            return cur.rowcount == 1

    def save_canonical_task(self, state: CanonicalTaskState) -> bool:
        """
        Durably persists or updates a CanonicalTaskState in SQLite.
        Atomic and thread-safe.
        """
        now = time.time()
        if not getattr(state, "updated_at", None) or state.updated_at >= now - 1.0:
            state.updated_at = now
        d = state.to_dict()
        with self._db_lock:
            try:
                with self._conn() as conn:
                    conn.execute("""
                        INSERT INTO canonical_tasks (
                            task_id, session_id, conversation_id, parent_task_id,
                            goal, intent, status, priority, current_milestone, current_state,
                            variables, constraints, required_resources, active_agent, active_tool,
                            pending_question, pending_user_input, pending_input_schema, waiting_reason,
                            waiting_since, resumable, checkpoints, verified_artifacts, recovery_state, retry_count,
                            task_deadline, context_version, task_version, created_at, updated_at, completed_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(task_id) DO UPDATE SET
                            session_id = excluded.session_id,
                            conversation_id = excluded.conversation_id,
                            parent_task_id = excluded.parent_task_id,
                            goal = excluded.goal,
                            intent = excluded.intent,
                            status = excluded.status,
                            priority = excluded.priority,
                            current_milestone = excluded.current_milestone,
                            current_state = excluded.current_state,
                            variables = excluded.variables,
                            constraints = excluded.constraints,
                            required_resources = excluded.required_resources,
                            active_agent = excluded.active_agent,
                            active_tool = excluded.active_tool,
                            pending_question = excluded.pending_question,
                            pending_user_input = excluded.pending_user_input,
                            pending_input_schema = excluded.pending_input_schema,
                            waiting_reason = excluded.waiting_reason,
                            waiting_since = excluded.waiting_since,
                            resumable = excluded.resumable,
                            checkpoints = excluded.checkpoints,
                            verified_artifacts = excluded.verified_artifacts,
                            recovery_state = excluded.recovery_state,
                            retry_count = excluded.retry_count,
                            task_deadline = excluded.task_deadline,
                            context_version = excluded.context_version,
                            task_version = excluded.task_version,
                            updated_at = excluded.updated_at,
                            completed_at = excluded.completed_at
                    """, (
                        d["task_id"],
                        d["session_id"],
                        d["conversation_id"],
                        d["parent_task_id"],
                        d["goal"],
                        d["intent"],
                        d["status"],
                        d["priority"],
                        d["current_milestone"],
                        d["current_state"],
                        json.dumps(d["variables"], default=str),
                        json.dumps(d["constraints"], default=str),
                        json.dumps(d["required_resources"], default=str),
                        d["active_agent"],
                        d["active_tool"],
                        d["pending_question"],
                        json.dumps(d["pending_user_input"], default=str) if isinstance(d["pending_user_input"], (dict, list)) else (str(d["pending_user_input"]) if d["pending_user_input"] is not None else None),
                        json.dumps(d.get("pending_input_schema") or {}, default=str),
                        d["waiting_reason"],
                        d.get("waiting_since"),
                        1 if d.get("resumable", True) else 0,
                        json.dumps(d["checkpoints"], default=str),
                        json.dumps(d["verified_artifacts"], default=str),
                        json.dumps(d["recovery_state"], default=str),
                        d["retry_count"],
                        d["task_deadline"],
                        d.get("context_version", 1),
                        d.get("task_version", 1),
                        d["created_at"],
                        d["updated_at"],
                        d["completed_at"],
                    ))

                    # Sync legacy tasks table
                    conn.execute("""
                        INSERT INTO tasks (task_id, status, created_at, updated_at, terminal_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(task_id) DO UPDATE SET
                            status = excluded.status,
                            updated_at = excluded.updated_at,
                            terminal_at = excluded.terminal_at
                    """, (d["task_id"], d["status"], d["created_at"], d["updated_at"], d["completed_at"]))

                return True
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to save canonical task {state.task_id}: {e}")
                return False

    def set_step_activity(self, task_id: str, step_id: str, phase: Optional[str], tool: str = "") -> None:
        """Persist concurrent operational steps without changing task lifecycle."""
        with self._db_lock:
            with self._conn() as conn:
                row = conn.execute("SELECT variables, status FROM canonical_tasks WHERE task_id = ?", (task_id,)).fetchone()
                if not row or row["status"] != "RUNNING":
                    return
                variables = json.loads(row["variables"] or "{}")
                if not isinstance(variables, dict):
                    variables = {}
                activities = variables.setdefault("operational_steps", {})
                if not isinstance(activities, dict):
                    activities = variables["operational_steps"] = {}
                if phase is None:
                    activities.pop(step_id, None)
                else:
                    activities[step_id] = {"phase": phase, "tool": tool}
                conn.execute("UPDATE canonical_tasks SET variables = ?, context_version = context_version + 1, updated_at = ? WHERE task_id = ?",
                             (json.dumps(variables), time.time(), task_id))
        self._publish_task_activity(task_id)

    @staticmethod
    def _publish_task_activity(task_id: str) -> None:
        try:
            from core.event_bus import get_event_bus
            get_event_bus().publish("CANONICAL_TASK_UPDATED", {"task_id": task_id})
        except Exception:
            logger.debug("Task activity notification unavailable", exc_info=True)

    def get_canonical_task(self, task_id: str) -> Optional[CanonicalTaskState]:
        """Loads authoritative CanonicalTaskState from SQLite."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute("SELECT * FROM canonical_tasks WHERE task_id = ?", (task_id,))
                    row = cur.fetchone()
                    if not row:
                        return None
                    return CanonicalTaskState.from_dict(dict(row))
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to load canonical task {task_id}: {e}")
                return None

    def transition_canonical_task(
        self,
        task_id: str,
        to_state: Optional[Union[str, TaskStateEnum]] = None,
        from_state: Optional[Union[str, TaskStateEnum]] = None,
        reason: str = "",
        updates: Optional[Dict[str, Any]] = None,
        target_state: Optional[Union[str, TaskStateEnum]] = None,
    ) -> Tuple[bool, str, Optional[CanonicalTaskState]]:
        """
        Atomically validates and applies a state transition to an executing CanonicalTaskState.

        Guarantees:
        - Stale transitions are rejected: If from_state is provided, fails if DB status != from_state.
        - Terminal states (COMPLETED, FAILED, CANCELLED) remain terminal: any further transition is rejected.
        - Atomic SQLite conditional UPDATE prevents concurrent race overwrites.
        - Validates transitions against the authoritative state machine.
        - Records a task_event detailing the transition.
        - Synchronizes legacy tasks record.

        Returns:
            (success, message_or_status, updated_task_state)
        """
        resolved_to = to_state or target_state
        if resolved_to is None:
            raise ValueError("to_state or target_state must be provided to transition_canonical_task")
        norm_to = resolved_to.value if isinstance(resolved_to, TaskStateEnum) else str(resolved_to).upper().strip()
        if norm_to == "SUCCEEDED":
            norm_to = TaskStateEnum.COMPLETED.value

        norm_from: Optional[str] = None
        if from_state is not None:
            norm_from = from_state.value if isinstance(from_state, TaskStateEnum) else str(from_state).upper().strip()
            if norm_from == "SUCCEEDED":
                norm_from = TaskStateEnum.COMPLETED.value
            elif norm_from not in VALID_TASK_TRANSITIONS and norm_from not in TERMINAL_TASK_STATES:
                if not reason:
                    reason = str(from_state)
                norm_from = None

        now = time.time()
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute("SELECT * FROM canonical_tasks WHERE task_id = ?", (task_id,))
                    row = cur.fetchone()
                    if not row:
                        return False, f"Task '{task_id}' not found in canonical store", None

                    current_dict = dict(row)
                    current_status = current_dict["status"]
                    current_state_obj = CanonicalTaskState.from_dict(current_dict)

                    # 1. Terminal states remain terminal
                    if current_status in TERMINAL_TASK_STATES:
                        logger.warning(
                            f"[TaskStateStore] Task {task_id} is already in terminal state '{current_status}'. "
                            f"Rejecting transition to '{norm_to}' (reason: {reason})."
                        )
                        return False, f"Task '{task_id}' is already in terminal state '{current_status}'. Transition rejected.", current_state_obj

                    # 2. Reject stale transitions if caller specified expected source state
                    if norm_from and current_status != norm_from:
                        logger.warning(
                            f"[TaskStateStore] Stale transition for task {task_id}: expected '{norm_from}', "
                            f"found '{current_status}'. Transition to '{norm_to}' rejected."
                        )
                        return False, f"Stale transition: expected '{norm_from}', but current state is '{current_status}'.", current_state_obj

                    # 3. Validate state machine legality
                    allowed = VALID_TASK_TRANSITIONS.get(current_status, set())
                    if norm_to not in allowed:
                        logger.warning(
                            f"[TaskStateStore] Invalid state transition: {current_status} -> {norm_to} "
                            f"not permitted for task {task_id}."
                        )
                        return False, f"Invalid transition: cannot transition from '{current_status}' to '{norm_to}'.", current_state_obj

                    # 4. Prepare conditional atomic UPDATE
                    completed_at_val = now if norm_to in TERMINAL_TASK_STATES else current_dict.get("completed_at")
                    upd_fields = ["status = ?", "current_state = ?", "updated_at = ?", "completed_at = ?", "task_version = task_version + 1"]
                    upd_vals: List[Any] = [norm_to, norm_to, now, completed_at_val]

                    if updates:
                        for k, v in updates.items():
                            if k in ("status", "current_state", "updated_at", "completed_at", "task_id"):
                                continue
                            if k in ("variables", "recovery_state", "pending_input_schema"):
                                upd_fields.append(f"{k} = ?")
                                upd_vals.append(json.dumps(v, default=str) if isinstance(v, dict) else (json.dumps({}) if v is None else str(v)))
                            elif k in ("constraints", "required_resources", "checkpoints", "verified_artifacts"):
                                upd_fields.append(f"{k} = ?")
                                upd_vals.append(json.dumps(v, default=str) if isinstance(v, list) else str(v))
                            elif k == "pending_user_input":
                                upd_fields.append(f"{k} = ?")
                                upd_vals.append(json.dumps(v, default=str) if isinstance(v, (dict, list)) else (str(v) if v is not None else None))
                            elif k in ("pending_question", "waiting_reason", "active_agent", "active_tool", "current_milestone", "priority", "task_deadline", "waiting_since", "resumable"):
                                upd_fields.append(f"{k} = ?")
                                upd_vals.append(v)
                            elif k == "retry_count":
                                upd_fields.append(f"{k} = ?")
                                upd_vals.append(int(v))

                    # Atomic conditional WHERE
                    where_clause = " WHERE task_id = ? AND status = ? AND status NOT IN ('COMPLETED', 'FAILED', 'CANCELLED', 'EXPIRED')"
                    upd_vals.extend([task_id, current_status])

                    query = f"UPDATE canonical_tasks SET {', '.join(upd_fields)}{where_clause}"
                    upd = conn.execute(query, tuple(upd_vals))

                    if upd.rowcount == 0:
                        cur2 = conn.execute("SELECT * FROM canonical_tasks WHERE task_id = ?", (task_id,))
                        r2 = cur2.fetchone()
                        st2 = r2["status"] if r2 else current_status
                        return False, f"Atomic conflict: status became '{st2}'", CanonicalTaskState.from_dict(dict(r2)) if r2 else None

                    # Log task event
                    event_payload = json.dumps({"from": current_status, "to": norm_to, "reason": reason, "timestamp": now})
                    conn.execute("""
                        INSERT INTO task_events (task_id, execution_id, event_type, timestamp, payload)
                        VALUES (?, '', ?, ?, ?)
                    """, (task_id, f"STATE_TRANSITION_{norm_to}", now, event_payload))

                    # Sync legacy tasks table
                    conn.execute("""
                        UPDATE tasks
                        SET status = ?, updated_at = ?, terminal_at = ?
                        WHERE task_id = ? AND status NOT IN ('COMPLETED', 'FAILED', 'CANCELLED', 'EXPIRED')
                    """, (norm_to, now, completed_at_val, task_id))

                    # Fetch and return updated task state
                    cur_new = conn.execute("SELECT * FROM canonical_tasks WHERE task_id = ?", (task_id,))
                    updated_state = CanonicalTaskState.from_dict(dict(cur_new.fetchone()))
                    logger.info(
                        f"[TaskStateStore] Atomically transitioned canonical task {task_id}: "
                        f"{current_status} -> {norm_to} (reason: {reason})"
                    )
                # Publish only after the transaction commits, so subscribers read authoritative state.
                if norm_to not in TERMINAL_TASK_STATES and norm_to != "OUTCOME_UNKNOWN":
                    self._publish_task_activity(task_id)
                return True, norm_to, updated_state

            except Exception as e:
                logger.error(f"[TaskStateStore] Atomic transition failed for canonical task {task_id}: {e}", exc_info=True)
                return False, f"Internal error: {e}", None

    def park_canonical_task_waiting_for_user(
        self,
        task_id: str,
        question: str,
        reason: str = "",
        input_schema: Optional[Dict[str, Any]] = None,
        waiting_since: Optional[float] = None,
        resumable: bool = True,
        schema: Optional[Dict[str, Any]] = None,
        timeout_seconds: Optional[float] = None
    ) -> Tuple[bool, str, Optional[CanonicalTaskState]]:
        """Parks a task waiting for user clarification or input with a bounded response timeout."""
        now = time.time()
        final_schema = input_schema or schema
        start_wait = waiting_since if waiting_since is not None else now

        from contracts.timeouts import get_default_user_response_timeout
        eff_timeout = timeout_seconds if timeout_seconds is not None else get_default_user_response_timeout()
        waiting_deadline = (start_wait + eff_timeout) if eff_timeout is not None else None

        existing_task = self.get_canonical_task(task_id)
        vars_dict = dict(existing_task.variables) if existing_task and existing_task.variables else {}
        vars_dict["user_response_timeout_seconds"] = eff_timeout
        vars_dict["waiting_deadline"] = waiting_deadline
        vars_dict["waiting_since"] = start_wait

        updates = {
            "pending_question": question,
            "waiting_reason": reason or "Clarification required from user",
            "pending_user_input": None,
            "pending_input_schema": dict(final_schema) if final_schema else {},
            "waiting_since": start_wait,
            "resumable": resumable,
            "variables": vars_dict,
        }

        logger.info(
            f"[USER_WAIT] task_id={task_id} waiting_since={start_wait:.2f} "
            f"timeout_seconds={eff_timeout} deadline={waiting_deadline}"
        )

        return self.transition_canonical_task(
            task_id=task_id,
            to_state=TaskStateEnum.WAITING_FOR_USER.value,
            reason=f"Parked for user clarification: {question[:50]}",
            updates=updates
        )

    def resume_canonical_task_from_user(
        self,
        task_id: str,
        user_input: Any,
        next_state: Union[str, TaskStateEnum] = TaskStateEnum.RUNNING.value
    ) -> Tuple[bool, str, Optional[CanonicalTaskState]]:
        """Resumes a parked task with user input and updates task variables."""
        target_st = next_state.value if isinstance(next_state, TaskStateEnum) else str(next_state).upper()
        task = self.get_canonical_task(task_id)
        updates: Dict[str, Any] = {
            "pending_user_input": user_input,
            "pending_question": None,
            "waiting_reason": None,
            "pending_input_schema": {},
            "waiting_since": None,
        }
        if task and isinstance(user_input, dict):
            updated_vars = dict(task.variables or {})
            for k, v in user_input.items():
                old_val = updated_vars.get(k)
                logger.info(f"[PENDING_INPUT_UPDATE] task_id={task_id} slot={k} old_value={old_val} new_value={v} task_version={task.task_version + 1}")
            updated_vars.update(user_input)
            updates["variables"] = updated_vars

        from_st = TaskStateEnum.WAITING_FOR_USER.value
        if task and task.status != TaskStateEnum.WAITING_FOR_USER.value:
            logger.info(
                f"[TaskStateStore] Resuming task {task_id} from state '{task.status}' "
                f"(aligning transition to '{target_st}')"
            )
            from_st = task.status

        return self.transition_canonical_task(
            task_id=task_id,
            to_state=target_st,
            from_state=from_st,
            reason="Resumed with user input",
            updates=updates
        )

    def expire_canonical_task(
        self,
        task_id: str,
        reason: str = "User response timeout expired"
    ) -> Tuple[bool, str, Optional[CanonicalTaskState]]:
        """Transitions a waiting task to EXPIRED upon timeout."""
        logger.info(f"[USER_WAIT] expired task_id={task_id} reason='{reason}'")
        logger.info(f"[WAITING_TASK_EXPIRE] task_id={task_id}")
        updates = {
            "waiting_reason": reason,
        }
        return self.transition_canonical_task(
            task_id=task_id,
            to_state="EXPIRED",
            from_state=TaskStateEnum.WAITING_FOR_USER.value,
            reason=reason,
            updates=updates
        )

    def get_waiting_for_user_canonical_tasks(self, limit: int = 50) -> List[CanonicalTaskState]:
        """Retrieves all canonical tasks currently in WAITING_FOR_USER status."""
        with self._db_lock:
            try:
                tasks: List[CanonicalTaskState] = []
                with self._conn() as conn:
                    cur = conn.execute("""
                        SELECT * FROM canonical_tasks
                        WHERE status = 'WAITING_FOR_USER'
                        ORDER BY waiting_since ASC LIMIT ?
                    """, (limit,))
                    for r in cur.fetchall():
                        tasks.append(CanonicalTaskState.from_dict(dict(r)))
                return tasks
            except Exception as e:
                logger.error(f"[TaskStateStore] Error retrieving waiting tasks: {e}", exc_info=True)
                return []

    def recover_canonical_task(
        self,
        task_id: str,
        reason: str,
        error_details: Optional[Dict[str, Any]] = None
    ) -> Tuple[bool, str, Optional[CanonicalTaskState]]:
        """Transitions task to RECOVERING and updates retry and recovery telemetry."""
        task = self.get_canonical_task(task_id)
        if not task:
            return False, f"Task '{task_id}' not found", None

        now = time.time()
        new_retry = task.retry_count + 1
        recovery_payload = {
            "last_recovery_at": now,
            "reason": reason,
            "retry_count": new_retry,
            "details": error_details or {},
        }
        updates = {
            "retry_count": new_retry,
            "recovery_state": recovery_payload,
        }
        return self.transition_canonical_task(
            task_id=task_id,
            to_state=TaskStateEnum.RECOVERING.value,
            reason=f"Recovery triggered: {reason}",
            updates=updates
        )

    def add_canonical_task_checkpoint(
        self,
        task_id: str,
        milestone: str,
        summary: str = "",
        metadata: Optional[Dict[str, Any]] = None
    ) -> Optional[Dict[str, Any]]:
        """Atomically appends a milestone checkpoint to the canonical task."""
        with self._db_lock:
            task = self.get_canonical_task(task_id)
            if not task:
                return None
            cp = task.add_checkpoint(milestone, summary, metadata)
            if self.save_canonical_task(task):
                return cp
            return None

    def add_canonical_task_artifact(
        self,
        task_id: str,
        artifact_type: str,
        content: Any,
        metadata: Optional[Dict[str, Any]] = None
    ) -> Optional[Dict[str, Any]]:
        """Atomically appends a verified artifact to the canonical task."""
        with self._db_lock:
            task = self.get_canonical_task(task_id)
            if not task:
                return None
            art = task.add_verified_artifact(artifact_type, content, metadata)
            if self.save_canonical_task(task):
                return art
            return None

    def get_active_canonical_task_for_session(self, session_id: str) -> Optional[CanonicalTaskState]:
        """Retrieves most recent active (non-terminal) task for a session."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute("""
                        SELECT * FROM canonical_tasks
                        WHERE session_id = ? AND status NOT IN ('COMPLETED', 'FAILED', 'CANCELLED')
                        ORDER BY updated_at DESC LIMIT 1
                    """, (session_id,))
                    row = cur.fetchone()
                    if not row:
                        return None
                    return CanonicalTaskState.from_dict(dict(row))
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to query active task for session {session_id}: {e}")
                return None

    def get_recent_active_canonical_tasks(self, limit: int = 5) -> List[CanonicalTaskState]:
        """Retrieves most recent active (non-terminal) canonical tasks across the store."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute("""
                        SELECT * FROM canonical_tasks
                        WHERE status NOT IN ('COMPLETED', 'FAILED', 'CANCELLED')
                        ORDER BY updated_at DESC LIMIT ?
                    """, (limit,))
                    rows = cur.fetchall()
                    return [CanonicalTaskState.from_dict(dict(r)) for r in rows]
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to query recent active tasks: {e}")
                return []

    def get_canonical_tasks_for_conversation(self, conversation_id: str) -> List[CanonicalTaskState]:
        """Retrieves all tasks linked to a conversation_id."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute("""
                        SELECT * FROM canonical_tasks
                        WHERE conversation_id = ?
                        ORDER BY created_at ASC
                    """, (conversation_id,))
                    rows = cur.fetchall()
                    return [CanonicalTaskState.from_dict(dict(r)) for r in rows]
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to query tasks for conversation {conversation_id}: {e}")
                return []

    def modify_canonical_task(
        self,
        task_id: str,
        variable_updates: Dict[str, Any],
        invalidate_milestones: bool = True,
        reason: str = "",
    ) -> Optional[CanonicalTaskState]:
        """
        Atomically updates canonical task variables, invalidates affected downstream assumptions,
        increments context_version, and records an authoritative checkpoint.
        """
        with self._db_lock:
            task = self.get_canonical_task(task_id)
            if not task:
                logger.warning(f"[TaskStateStore] Cannot modify non-existent task '{task_id}'")
                return None
            if task.is_terminal:
                logger.warning(f"[TaskStateStore] Cannot modify terminal task '{task_id}' (status={task.status})")
                return None

            now = time.time()
            task.modify_task(variable_updates, invalidate_milestones=invalidate_milestones, reason=reason)
            cp = {
                "checkpoint_id": f"cp_{len(task.checkpoints) + 1}",
                "milestone": "TASK_MODIFIED",
                "summary": f"Task variables modified: {variable_updates} (reason: {reason})",
                "timestamp": now,
                "metadata": {"slot_updates": variable_updates, "context_version": task.context_version},
            }
            task.checkpoints.append(cp)
            task.updated_at = now
            if self.save_canonical_task(task):
                logger.info(
                    f"[TASK_STATE_VERSION] task_id={task_id} version={task.context_version} "
                    f"action=MODIFY_TASK updates={variable_updates} reason='{reason}'"
                )
                return task
            return None

    def reap_stale_tasks(self, max_age_seconds: float = 300.0) -> int:
        """
        Reaps stale uncompleted tasks whose updated_at exceeded max_age_seconds.
        Transitions them cleanly to FAILED without deleting audit history or checkpoints.
        """
        with self._db_lock:
            try:
                now = time.time()
                cutoff = now - max_age_seconds
                with self._conn() as conn:
                    cur = conn.execute("""
                        SELECT task_id, status FROM canonical_tasks
                        WHERE status IN ('RUNNING', 'RECOVERING')
                          AND updated_at < ?
                    """, (cutoff,))
                    stale_rows = cur.fetchall()

                reaped = 0
                for r in stale_rows:
                    tid = r["task_id"]
                    curr_st = r["status"]
                    ok, _, _ = self.transition_canonical_task(
                        task_id=tid,
                        to_state=TaskStateEnum.FAILED.value,
                        from_state=curr_st,
                        reason="Task execution lease timed out (reaped stale task)",
                    )
                    if ok:
                        reaped += 1
                return reaped
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to reap stale tasks: {e}")
                return 0

    def get_candidate_tasks(
        self,
        session_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
        include_recently_completed_seconds: float = 120.0,
        active_task_max_age_seconds: float = 300.0,
        limit: int = 5,
    ) -> List[CanonicalTaskState]:
        """
        Retrieves a bounded candidate set of tasks for conversation/task arbitration:
        - RUNNING (active within active_task_max_age_seconds)
        - WAITING_FOR_USER
        - PAUSED
        - RECOVERING (active within active_task_max_age_seconds)
        - Recently completed tasks within include_recently_completed_seconds window
        Excludes stale/timed-out tasks whose leases have expired.
        """
        # Automatically reap any abandoned running/recovering tasks older than lease timeout
        self.reap_stale_tasks(max_age_seconds=active_task_max_age_seconds)

        with self._db_lock:
            try:
                candidates: List[CanonicalTaskState] = []
                seen_ids: Set[str] = set()
                now = time.time()
                cutoff = now - include_recently_completed_seconds
                active_cutoff = now - active_task_max_age_seconds

                with self._conn() as conn:
                    # 1. Non-terminal active tasks (fresh within active lease window)
                    cur = conn.execute("""
                        SELECT * FROM canonical_tasks
                        WHERE (
                            status IN ('WAITING_FOR_USER', 'PAUSED')
                            OR (status IN ('RUNNING', 'RECOVERING') AND updated_at >= ?)
                        )
                        ORDER BY updated_at DESC LIMIT ?
                    """, (active_cutoff, limit))
                    for r in cur.fetchall():
                        t = CanonicalTaskState.from_dict(dict(r))
                        candidates.append(t)
                        seen_ids.add(t.task_id)

                    # 2. Recently completed tasks for conversational referent resolution
                    if len(candidates) < limit:
                        remaining = limit - len(candidates)
                        cur2 = conn.execute("""
                            SELECT * FROM canonical_tasks
                            WHERE status IN ('COMPLETED', 'SUCCEEDED')
                              AND (completed_at >= ? OR updated_at >= ?)
                            ORDER BY updated_at DESC LIMIT ?
                        """, (cutoff, cutoff, remaining))
                        for r in cur2.fetchall():
                            t = CanonicalTaskState.from_dict(dict(r))
                            if t.task_id not in seen_ids:
                                candidates.append(t)
                                seen_ids.add(t.task_id)

                return candidates
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to query candidate tasks: {e}")
                return []


    # Semantic Aliases
    save_task_state = save_canonical_task
    load_task_state = get_canonical_task
    transition_task_state = transition_canonical_task
    park_task_waiting_for_user = park_canonical_task_waiting_for_user
    resume_task_from_user = resume_canonical_task_from_user
    recover_task = recover_canonical_task
    record_task_checkpoint = add_canonical_task_checkpoint
    record_task_artifact = add_canonical_task_artifact
    get_active_task_for_session = get_active_canonical_task_for_session
    get_tasks_for_conversation = get_canonical_tasks_for_conversation

    # ----------------------------------------------------------------------
    # Browser Task Context, Checkpoints, and Execution Events Persistence
    # ----------------------------------------------------------------------

    def save_browser_task_context(self, context: Any) -> bool:
        """Persists or updates an authoritative BrowserTaskContext in SQLite."""
        from contracts.browser import BrowserTaskContext
        d = context.to_dict() if hasattr(context, "to_dict") else dict(context)
        now = time.time()
        task_id = d.get("task_id", "")
        if not task_id:
            logger.error("[TaskStateStore] Cannot save browser task context without task_id")
            return False

        with self._db_lock:
            try:
                with self._conn() as conn:
                    conn.execute("""
                        INSERT INTO browser_task_contexts (
                            task_id, goal_id, browser_session_id, profile_id, context_id,
                            task_tab_id, page_id, goal, status,
                            current_milestone, completed_milestones, pending_milestones,
                            variables, constraints, decisions, recent_actions,
                            last_observation_summary, last_verified_state, checkpoints,
                            pending_user_action, recovery_state, current_url,
                            current_page_identity, active_tab_id, timestamps,
                            page_interaction_mode, destination_verification, platform_discovery,
                            observation_fingerprint, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(task_id) DO UPDATE SET
                            goal_id = excluded.goal_id,
                            browser_session_id = excluded.browser_session_id,
                            profile_id = excluded.profile_id,
                            context_id = excluded.context_id,
                            task_tab_id = excluded.task_tab_id,
                            page_id = excluded.page_id,
                            goal = excluded.goal,
                            status = excluded.status,
                            current_milestone = excluded.current_milestone,
                            completed_milestones = excluded.completed_milestones,
                            pending_milestones = excluded.pending_milestones,
                            variables = excluded.variables,
                            constraints = excluded.constraints,
                            decisions = excluded.decisions,
                            recent_actions = excluded.recent_actions,
                            last_observation_summary = excluded.last_observation_summary,
                            last_verified_state = excluded.last_verified_state,
                            checkpoints = excluded.checkpoints,
                            pending_user_action = excluded.pending_user_action,
                            recovery_state = excluded.recovery_state,
                            current_url = excluded.current_url,
                            current_page_identity = excluded.current_page_identity,
                            active_tab_id = excluded.active_tab_id,
                            timestamps = excluded.timestamps,
                            page_interaction_mode = excluded.page_interaction_mode,
                            destination_verification = excluded.destination_verification,
                            platform_discovery = excluded.platform_discovery,
                            observation_fingerprint = excluded.observation_fingerprint,
                            updated_at = excluded.updated_at
                    """, (
                        task_id,
                        d.get("goal_id", ""),
                        d.get("browser_session_id", ""),
                        d.get("profile_id", ""),
                        d.get("context_id", ""),
                        d.get("task_tab_id", ""),
                        d.get("page_id", ""),
                        d.get("goal", ""),
                        d.get("status", "CREATED"),
                        d.get("current_milestone", ""),
                        json.dumps(d.get("completed_milestones", []), default=str),
                        json.dumps(d.get("pending_milestones", []), default=str),
                        json.dumps(d.get("variables", {}), default=str),
                        json.dumps(d.get("constraints", {}), default=str),
                        json.dumps(d.get("decisions", []), default=str),
                        json.dumps(d.get("recent_actions", []), default=str),
                        d.get("last_observation_summary", ""),
                        json.dumps(d.get("last_verification") or d.get("last_verified_state", {}), default=str),
                        json.dumps(d.get("checkpoints", []), default=str),
                        json.dumps(d.get("pending_user_action") or {}, default=str),
                        json.dumps({
                            **d.get("recovery_state", {}),
                            "_last_action": d.get("last_action"),
                            "_last_action_result": d.get("last_action_result"),
                            "_last_verification": d.get("last_verification"),
                        }, default=str),
                        d.get("current_url", ""),
                        d.get("current_page_identity", ""),
                        d.get("active_tab_id", ""),
                        json.dumps(d.get("timestamps", {}), default=str),
                        d.get("page_interaction_mode", "AGENT_CONTROLLED"),
                        json.dumps(d.get("destination_verification") or {}, default=str),
                        json.dumps(d.get("platform_discovery") or {}, default=str),
                        d.get("observation_fingerprint", ""),
                        d.get("timestamps", {}).get("created_at", now),
                        now,
                    ))
                return True
            except Exception as exc:
                logger.error(f"[TaskStateStore] Failed to save browser task context {task_id}: {exc}", exc_info=True)
                return False

    def load_browser_task_context(self, task_id: str) -> Optional[Any]:
        """Loads and reconstructs an authoritative BrowserTaskContext from SQLite."""
        from contracts.browser import BrowserTaskContext
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute("SELECT * FROM browser_task_contexts WHERE task_id = ?", (task_id,))
                    row = cur.fetchone()
                    if not row:
                        return None

                    keys = row.keys()
                    d = {
                        "task_id": row["task_id"],
                        "goal_id": row["goal_id"],
                        "browser_session_id": row["browser_session_id"],
                        "profile_id": row["profile_id"] if "profile_id" in keys and row["profile_id"] else None,
                        "context_id": row["context_id"] if "context_id" in keys and row["context_id"] else None,
                        "task_tab_id": row["task_tab_id"] if "task_tab_id" in keys and row["task_tab_id"] else None,
                        "page_id": row["page_id"] if "page_id" in keys and row["page_id"] else None,
                        "goal": row["goal"],
                        "status": row["status"],
                        "current_milestone": row["current_milestone"] or None,
                        "completed_milestones": json.loads(row["completed_milestones"] or "[]"),
                        "pending_milestones": json.loads(row["pending_milestones"] or "[]"),
                        "variables": json.loads(row["variables"] or "{}"),
                        "constraints": json.loads(row["constraints"] or "{}"),
                        "decisions": json.loads(row["decisions"] or "[]"),
                        "recent_actions": json.loads(row["recent_actions"] or "[]"),
                        "last_observation_summary": row["last_observation_summary"] or "",
                        "last_verified_state": json.loads(row["last_verified_state"] or "{}"),
                        "last_verification": json.loads(row["last_verified_state"] or "{}"),
                        "last_action": json.loads(row["recovery_state"] or "{}").get("_last_action"),
                        "last_action_result": json.loads(row["recovery_state"] or "{}").get("_last_action_result"),
                        "checkpoints": json.loads(row["checkpoints"] or "[]"),
                        "pending_user_action": json.loads(row["pending_user_action"] or "{}") or None,
                        "recovery_state": json.loads(row["recovery_state"] or "{}"),
                        "current_url": row["current_url"] or "",
                        "current_page_identity": row["current_page_identity"] or "",
                        "active_tab_id": row["active_tab_id"] or "",
                        "timestamps": json.loads(row["timestamps"] or "{}"),
                        "page_interaction_mode": row["page_interaction_mode"] if "page_interaction_mode" in keys else "AGENT_CONTROLLED",
                        "destination_verification": json.loads(row["destination_verification"] or "{}") if "destination_verification" in keys and row["destination_verification"] else None,
                        "platform_discovery": json.loads(row["platform_discovery"] or "{}") if "platform_discovery" in keys and row["platform_discovery"] else None,
                        "observation_fingerprint": row["observation_fingerprint"] if "observation_fingerprint" in keys else "",
                    }
                    return BrowserTaskContext.from_dict(d)

            except Exception as exc:
                logger.error(f"[TaskStateStore] Failed to load browser task context {task_id}: {exc}", exc_info=True)
                return None

    def record_browser_checkpoint(
        self,
        task_id: str,
        milestone: str,
        state: str,
        variables: Optional[Dict[str, Any]] = None,
        current_url: str = "",
        page_identity: str = "",
        decision: Optional[Dict[str, Any]] = None,
        verification_result: Optional[Dict[str, Any]] = None,
    ) -> int:
        """Records a persistent milestone checkpoint."""
        now = time.time()
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute("""
                        INSERT INTO browser_task_checkpoints (
                            task_id, milestone, state, variables,
                            current_url, page_identity, decision,
                            verification_result, timestamp
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        task_id,
                        milestone,
                        state,
                        json.dumps(variables or {}, default=str),
                        current_url,
                        page_identity,
                        json.dumps(decision or {}, default=str),
                        json.dumps(verification_result or {}, default=str),
                        now,
                    ))
                    return cur.lastrowid
            except Exception as exc:
                logger.error(f"[TaskStateStore] Failed to record browser checkpoint for task {task_id}: {exc}", exc_info=True)
                return -1

    def get_browser_checkpoints(self, task_id: str) -> List[Dict[str, Any]]:
        """Retrieves all checkpoints for a browser task ordered chronologically."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute("""
                        SELECT * FROM browser_task_checkpoints
                        WHERE task_id = ?
                        ORDER BY checkpoint_id ASC
                    """, (task_id,))
                    rows = cur.fetchall()
                    result = []
                    for r in rows:
                        result.append({
                            "checkpoint_id": r["checkpoint_id"],
                            "task_id": r["task_id"],
                            "milestone": r["milestone"],
                            "state": r["state"],
                            "variables": json.loads(r["variables"] or "{}"),
                            "current_url": r["current_url"],
                            "page_identity": r["page_identity"],
                            "decision": json.loads(r["decision"] or "{}"),
                            "verification_result": json.loads(r["verification_result"] or "{}"),
                            "timestamp": r["timestamp"],
                        })
                    return result
            except Exception as exc:
                logger.error(f"[TaskStateStore] Failed to get browser checkpoints for task {task_id}: {exc}")
                return []

    def record_browser_event(
        self,
        task_id: str,
        milestone: str,
        action: str,
        target: str,
        result: str,
        verification: Optional[Dict[str, Any]] = None,
    ) -> int:
        """Records a fine-grained execution event for browser task tracing."""
        now = time.time()
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute("""
                        INSERT INTO browser_task_events (
                            task_id, milestone, action, target, result, verification, timestamp
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """, (
                        task_id,
                        milestone,
                        action,
                        target,
                        result,
                        json.dumps(verification or {}, default=str),
                        now,
                    ))
                    return cur.lastrowid
            except Exception as exc:
                logger.debug(f"[TaskStateStore] Failed to record browser event: {exc}")
                return -1

    def get_browser_events(self, task_id: str) -> List[Dict[str, Any]]:
        """Retrieves all execution events for a browser task ordered chronologically."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute("""
                        SELECT * FROM browser_task_events
                        WHERE task_id = ?
                        ORDER BY event_id ASC
                    """, (task_id,))
                    rows = cur.fetchall()
                    result = []
                    for r in rows:
                        result.append({
                            "event_id": r["event_id"],
                            "task_id": r["task_id"],
                            "milestone": r["milestone"],
                            "action": r["action"],
                            "target": r["target"],
                            "result": r["result"],
                            "verification": json.loads(r["verification"] or "{}"),
                            "timestamp": r["timestamp"],
                        })
                    return result
            except Exception as exc:
                logger.debug(f"[TaskStateStore] Failed to get browser events for task {task_id}: {exc}")
                return []


    def create_execution_attempt(
        self,
        task_id: str,
        tool_name: str,
        operation: str,
        canonical_resource_id: str,
        canonical_arg_digest: str,
        approval_id: Optional[str] = None,
        lease_id: Optional[str] = None,
        attempt_id: Optional[str] = None,
        status: str = "PREPARING",
        process_instance_id: Optional[str] = None,
    ) -> str:
        """Creates a persistent execution attempt record in execution_attempts."""
        att_id = attempt_id or f"att-{uuid.uuid4().hex[:12]}"
        l_id = lease_id or f"lease-{uuid.uuid4().hex[:8]}"
        proc_id = process_instance_id or "proc-default"
        now = time.time()
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        try:
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute(
                """
                INSERT INTO execution_attempts (
                    attempt_id, task_id, lease_id, approval_id, tool_name, operation,
                    canonical_resource_id, canonical_arg_digest, status, process_instance_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (att_id, task_id, l_id, approval_id, tool_name, operation,
                 canonical_resource_id, canonical_arg_digest, status, proc_id),
            )
            conn.commit()
        finally:
            conn.close()
        return att_id

    def get_execution_attempt(self, attempt_id: str) -> Optional[Dict[str, Any]]:
        """Retrieves an execution attempt record by its attempt_id."""
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT attempt_id, task_id, lease_id, approval_id, tool_name, operation,
                       canonical_resource_id, canonical_arg_digest, status, process_instance_id
                FROM execution_attempts
                WHERE attempt_id = ?
                """,
                (attempt_id,),
            )
            row = cursor.fetchone()
            if not row:
                return None
            return {
                "attempt_id": row["attempt_id"],
                "task_id": row["task_id"],
                "lease_id": row["lease_id"],
                "approval_id": row["approval_id"],
                "tool_name": row["tool_name"],
                "operation": row["operation"],
                "canonical_resource_id": row["canonical_resource_id"],
                "canonical_arg_digest": row["canonical_arg_digest"],
                "status": row["status"],
                "process_instance_id": row["process_instance_id"],
            }
        finally:
            conn.close()

    def record_capability_issued(
        self,
        attempt_id: str,
        capability_id: str,
        capability_token_hash: str,
        capability_expires_at_utc: float,
        process_instance_id: Optional[str] = None,
        audit_ledger: Optional[Any] = None,
    ) -> bool:
        """
        Transitions an execution attempt from PREPARING to CAPABILITY_ISSUED within
        an explicit BEGIN IMMEDIATE transaction and records an audit log entry.
        """
        from security.approval_manager import (
            AttemptNotFoundError,
            ProcessInstanceMismatchError,
            InvalidAttemptStateError,
            ConcurrentStateMutationError,
        )

        now = time.time()
        with self._db_lock:
            conn = sqlite3.connect(self.db_path, timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA busy_timeout = 30000;")
            cursor = conn.cursor()
            cursor.execute("BEGIN IMMEDIATE;")
            try:
                cursor.execute(
                    """
                    SELECT task_id, approval_id, status, process_instance_id, capability_id
                    FROM execution_attempts
                    WHERE attempt_id = ?
                    """,
                    (attempt_id,),
                )
                att_row = cursor.fetchone()
                if not att_row:
                    raise AttemptNotFoundError(f"Attempt '{attempt_id}' does not exist.")

                att_task_id = att_row["task_id"]
                att_approval_id = att_row["approval_id"]
                att_status = att_row["status"]
                att_proc_id = att_row["process_instance_id"]
                att_cap_id = att_row["capability_id"]

                if process_instance_id is not None and att_proc_id != process_instance_id:
                    raise ProcessInstanceMismatchError(
                        f"Process mismatch: attempt belongs to '{att_proc_id}', current is '{process_instance_id}'."
                    )

                if att_status == "CAPABILITY_ISSUED":
                    if att_cap_id == capability_id:
                        cursor.execute("ROLLBACK;")
                        return True
                    raise InvalidAttemptStateError(
                        f"Attempt '{attempt_id}' is already CAPABILITY_ISSUED with different capability '{att_cap_id}'."
                    )

                if att_status != "PREPARING":
                    raise InvalidAttemptStateError(
                        f"Cannot issue capability for attempt '{attempt_id}' in state '{att_status}'. Expected 'PREPARING'."
                    )

                cursor.execute(
                    """
                    UPDATE execution_attempts
                    SET status = 'CAPABILITY_ISSUED',
                        capability_id = ?,
                        capability_token_hash = ?,
                        capability_expires_at_utc = ?
                    WHERE attempt_id = ?
                      AND status = 'PREPARING'
                    """,
                    (capability_id, capability_token_hash, capability_expires_at_utc, attempt_id),
                )
                if cursor.rowcount != 1:
                    raise ConcurrentStateMutationError(
                        f"Attempt '{attempt_id}' update affected {cursor.rowcount} rows (expected 1)."
                    )

                if audit_ledger:
                    audit_ledger.append_entry_in_tx(
                        cursor=cursor,
                        event_type="CAPABILITY_ISSUED",
                        task_id=att_task_id,
                        attempt_id=attempt_id,
                        approval_id=att_approval_id,
                        process_instance_id=process_instance_id or att_proc_id,
                        details={
                            "capability_id": capability_id,
                            "capability_token_hash": capability_token_hash,
                            "capability_expires_at_utc": capability_expires_at_utc,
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

    def record_invoking_boundary(
        self,
        attempt_id: str,
        process_instance_id: Optional[str] = None,
        audit_ledger: Optional[Any] = None,
    ) -> bool:
        """
        Transitions an execution attempt from CAPABILITY_ISSUED to INVOKING within
        an explicit BEGIN IMMEDIATE transaction and records an audit log entry.
        """
        from security.approval_manager import (
            AttemptNotFoundError,
            ProcessInstanceMismatchError,
            InvalidAttemptStateError,
            ConcurrentStateMutationError,
        )

        now = time.time()
        with self._db_lock:
            conn = sqlite3.connect(self.db_path, timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA busy_timeout = 30000;")
            cursor = conn.cursor()
            cursor.execute("BEGIN IMMEDIATE;")
            try:
                cursor.execute(
                    """
                    SELECT task_id, approval_id, status, process_instance_id
                    FROM execution_attempts
                    WHERE attempt_id = ?
                    """,
                    (attempt_id,),
                )
                att_row = cursor.fetchone()
                if not att_row:
                    raise AttemptNotFoundError(f"Attempt '{attempt_id}' does not exist.")

                att_task_id = att_row["task_id"]
                att_approval_id = att_row["approval_id"]
                att_status = att_row["status"]
                att_proc_id = att_row["process_instance_id"]

                if process_instance_id is not None and att_proc_id != process_instance_id:
                    raise ProcessInstanceMismatchError(
                        f"Process mismatch: attempt belongs to '{att_proc_id}', current is '{process_instance_id}'."
                    )

                if att_status == "INVOKING":
                    cursor.execute("ROLLBACK;")
                    return True

                if att_status != "CAPABILITY_ISSUED":
                    raise InvalidAttemptStateError(
                        f"Cannot record invoking boundary for attempt '{attempt_id}' in state '{att_status}'. Expected 'CAPABILITY_ISSUED'."
                    )

                cursor.execute(
                    """
                    UPDATE execution_attempts
                    SET status = 'INVOKING',
                        invoked_at_utc = ?
                    WHERE attempt_id = ?
                      AND status = 'CAPABILITY_ISSUED'
                    """,
                    (now, attempt_id),
                )
                if cursor.rowcount != 1:
                    raise ConcurrentStateMutationError(
                        f"Attempt '{attempt_id}' update affected {cursor.rowcount} rows (expected 1)."
                    )

                if audit_ledger:
                    audit_ledger.append_entry_in_tx(
                        cursor=cursor,
                        event_type="EXECUTION_INVOKING",
                        task_id=att_task_id,
                        attempt_id=attempt_id,
                        approval_id=att_approval_id,
                        process_instance_id=process_instance_id or att_proc_id,
                        details={"invoked_at_utc": now},
                        timestamp_utc=now,
                    )

                cursor.execute("COMMIT;")
                return True
            except Exception:
                cursor.execute("ROLLBACK;")
                raise
            finally:
                conn.close()

    def finalize_execution_and_approval(
        self,
        attempt_id: str,
        task_id: str,
        approval_id: Optional[str],
        outcome: Any,
        error_type: Optional[str] = None,
        error_message: Optional[str] = None,
        process_instance_id: Optional[str] = None,
        audit_ledger: Optional[Any] = None,
    ) -> bool:
        """
        Atomically finalizes an execution attempt and its bound approval record
        within a single SQLite transaction using explicit BEGIN IMMEDIATE.
        
        Enforces idempotency, verifies attempt/approval binding, checks affected rows,
        appends an audit ledger entry in the same transaction, and rolls back on failure.
        """
        from security.approval_manager import (
            AttemptNotFoundError,
            TaskBindingMismatchError,
            ApprovalBindingMismatchError,
            ProcessInstanceMismatchError,
            TerminalStateConflictError,
            InconsistentTerminalStateError,
            InvalidAttemptStateError,
            ConcurrentStateMutationError,
        )

        outcome_val = outcome.value if hasattr(outcome, "value") else str(outcome)
        if outcome_val not in ("SUCCEEDED", "FAILED", "OUTCOME_UNKNOWN"):
            raise ValueError(f"Invalid execution outcome: '{outcome_val}'")

        now = time.time()
        with self._db_lock:
            conn = sqlite3.connect(self.db_path, timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA busy_timeout = 30000;")
            cursor = conn.cursor()
            cursor.execute("BEGIN IMMEDIATE;")
            try:
                # 1. Fetch and verify attempt record
                cursor.execute(
                    """
                    SELECT task_id, approval_id, status, process_instance_id
                    FROM execution_attempts
                    WHERE attempt_id = ?
                    """,
                    (attempt_id,),
                )
                att_row = cursor.fetchone()
                if not att_row:
                    raise AttemptNotFoundError(f"Attempt '{attempt_id}' does not exist.")

                att_task_id, att_bound_approval, att_status, att_proc_id = att_row

                if att_task_id != task_id:
                    raise TaskBindingMismatchError(
                        f"Task ID mismatch: attempt has '{att_task_id}', finalization requested '{task_id}'."
                    )
                if att_bound_approval != approval_id:
                    raise ApprovalBindingMismatchError(
                        f"Approval mismatch: attempt bound to '{att_bound_approval}', passed '{approval_id}'."
                    )
                if process_instance_id is not None and att_proc_id != process_instance_id:
                    raise ProcessInstanceMismatchError(
                        f"Process mismatch: attempt belongs to '{att_proc_id}', current is '{process_instance_id}'."
                    )

                # 2. Idempotency and Terminal State Conflict Verification
                if att_status in ("SUCCEEDED", "FAILED", "OUTCOME_UNKNOWN"):
                    if att_status != outcome_val:
                        raise TerminalStateConflictError(
                            f"Attempt '{attempt_id}' is already terminal as '{att_status}'; cannot transition to '{outcome_val}'."
                        )
                    # Verify associated approval state for consistency
                    if approval_id:
                        cursor.execute(
                            """
                            SELECT status, claimed_by_attempt_id, task_id
                            FROM trusted_approvals
                            WHERE approval_id = ?
                            """,
                            (approval_id,),
                        )
                        app_row = cursor.fetchone()
                        expected_app_status = (
                            "CONSUMED" if outcome_val == "SUCCEEDED" else "FAILED_EXECUTION"
                        )
                        if not app_row or app_row["status"] != expected_app_status or app_row["claimed_by_attempt_id"] != attempt_id:
                            raise InconsistentTerminalStateError(
                                f"Attempt '{attempt_id}' is terminal but approval '{approval_id}' is in inconsistent state."
                            )
                    cursor.execute("ROLLBACK;")
                    return True  # Idempotent duplicate finalization

                if att_status not in ("INVOKING", "CAPABILITY_ISSUED", "PREPARING"):
                    raise InvalidAttemptStateError(
                        f"Attempt '{attempt_id}' is in non-finalizable state '{att_status}'."
                    )

                # 3. Update execution_attempts
                cursor.execute(
                    """
                    UPDATE execution_attempts
                    SET status = ?,
                        completed_at_utc = ?,
                        error_type = ?,
                        error_message = ?
                    WHERE attempt_id = ?
                      AND task_id = ?
                      AND status = ?
                    """,
                    (outcome_val, now, error_type, error_message, attempt_id, task_id, att_status),
                )
                if cursor.rowcount != 1:
                    raise ConcurrentStateMutationError(
                        f"Attempt '{attempt_id}' update affected {cursor.rowcount} rows (expected 1)."
                    )

                # 4. Update trusted_approvals (if bound)
                if approval_id:
                    target_app_status = (
                        "CONSUMED" if outcome_val == "SUCCEEDED" else "FAILED_EXECUTION"
                    )
                    cursor.execute(
                        """
                        UPDATE trusted_approvals
                        SET status = ?,
                            consumed_at_utc = ?
                        WHERE approval_id = ?
                          AND task_id = ?
                          AND claimed_by_attempt_id = ?
                          AND status = 'CLAIMED'
                        """,
                        (target_app_status, now, approval_id, task_id, attempt_id),
                    )
                    if cursor.rowcount != 1:
                        raise ConcurrentStateMutationError(
                            f"Approval '{approval_id}' update affected {cursor.rowcount} rows (expected 1)."
                        )

                # 5. Append audit ledger entry within same transaction
                if audit_ledger:
                    audit_ledger.append_entry_in_tx(
                        cursor=cursor,
                        event_type="EXECUTION_FINALIZED",
                        task_id=task_id,
                        attempt_id=attempt_id,
                        approval_id=approval_id,
                        process_instance_id=process_instance_id or att_proc_id,
                        details={
                            "outcome": outcome_val,
                            "error_type": error_type,
                            "error_message": error_message,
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

    def list_canonical_tasks(
        self,
        status: Optional[str] = None,
        session_id: Optional[str] = None,
        limit: int = 50,
    ) -> List[CanonicalTaskState]:
        """
        Retrieves canonical tasks with optional status and session filtering.
        Supports status filtering by 'ACTIVE', 'COMPLETED', 'FAILED', 'CANCELLED', etc.
        """
        with self._db_lock:
            try:
                with self._conn() as conn:
                    query = "SELECT * FROM canonical_tasks"
                    params: List[Any] = []
                    clauses: List[str] = []

                    if session_id:
                        clauses.append("session_id = ?")
                        params.append(session_id)

                    if status:
                        s_upper = status.upper().strip()
                        if s_upper == "ACTIVE":
                            clauses.append("status NOT IN ('COMPLETED', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED')")
                        elif s_upper == "COMPLETED":
                            clauses.append("status IN ('COMPLETED', 'SUCCEEDED')")
                        elif s_upper == "FAILED":
                            clauses.append("status = 'FAILED'")
                        elif s_upper == "CANCELLED":
                            clauses.append("status = 'CANCELLED'")
                        else:
                            clauses.append("status = ?")
                            params.append(s_upper)

                    if clauses:
                        query += " WHERE " + " AND ".join(clauses)

                    query += " ORDER BY created_at DESC LIMIT ?"
                    params.append(limit)

                    cur = conn.execute(query, tuple(params))
                    rows = cur.fetchall()
                    return [CanonicalTaskState.from_dict(dict(r)) for r in rows]
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to list canonical tasks: {e}")
                return []

    def get_task_events(self, task_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        """
        Retrieves persisted chronological timeline events for a given task.
        """
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute(
                        """
                        SELECT event_id, task_id, execution_id, event_type, timestamp, payload
                        FROM task_events
                        WHERE task_id = ?
                        ORDER BY timestamp ASC, event_id ASC
                        LIMIT ?
                        """,
                        (task_id, limit),
                    )
                    rows = cur.fetchall()
                    result = []
                    for r in rows:
                        p = r["payload"]
                        try:
                            payload_dict = json.loads(p) if isinstance(p, str) else (p or {})
                        except Exception:
                            payload_dict = {"raw": p}
                        result.append({
                            "event_id": r["event_id"],
                            "task_id": r["task_id"],
                            "execution_id": r["execution_id"],
                            "event_type": r["event_type"],
                            "timestamp": r["timestamp"],
                            "payload": payload_dict,
                        })
                    return result
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to get events for task {task_id}: {e}")
                return []

    # -----------------------------------------------------------------------
    # Phase 7: Durable Plans, Dispatch Claims & Restart Recovery Queries
    # -----------------------------------------------------------------------

    def save_task_plan(
        self,
        plan_id: str,
        task_id: str,
        version: int,
        plan_data: Union[Dict[str, Any], str],
        status: str = "VALIDATED",
    ) -> bool:
        """Durably persists or updates a validated task plan."""
        with self._db_lock:
            try:
                now = time.time()
                p_str = json.dumps(plan_data) if isinstance(plan_data, dict) else str(plan_data)
                with self._conn() as conn:
                    conn.execute(
                        """
                        INSERT INTO task_plans (plan_id, task_id, version, status, plan_data, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(plan_id) DO UPDATE SET
                            version = excluded.version,
                            status = excluded.status,
                            plan_data = excluded.plan_data,
                            updated_at = excluded.updated_at
                        """,
                        (plan_id, task_id, version, status, p_str, now, now),
                    )
                return True
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to save plan {plan_id} for task {task_id}: {e}")
                return False

    def get_task_plan(self, task_id: str, version: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Retrieves a persisted plan for a task (specific version or latest)."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    if version is not None:
                        cur = conn.execute(
                            "SELECT plan_id, task_id, version, status, plan_data, created_at, updated_at "
                            "FROM task_plans WHERE task_id = ? AND version = ? LIMIT 1",
                            (task_id, version),
                        )
                    else:
                        cur = conn.execute(
                            "SELECT plan_id, task_id, version, status, plan_data, created_at, updated_at "
                            "FROM task_plans WHERE task_id = ? ORDER BY version DESC, updated_at DESC LIMIT 1",
                            (task_id,),
                        )
                    row = cur.fetchone()
                    if not row:
                        return None
                    p_raw = row["plan_data"]
                    try:
                        p_dict = json.loads(p_raw) if isinstance(p_raw, str) else (p_raw or {})
                    except Exception:
                        p_dict = {"raw": p_raw}
                    return {
                        "plan_id": row["plan_id"],
                        "task_id": row["task_id"],
                        "version": row["version"],
                        "status": row["status"],
                        "plan_data": p_dict,
                        "created_at": row["created_at"],
                        "updated_at": row["updated_at"],
                    }
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to get plan for task {task_id}: {e}")
                return None

    def get_latest_task_plan(self, task_id: str) -> Optional[Dict[str, Any]]:
        """Convenience method returning the most recent plan version for a task."""
        return self.get_task_plan(task_id, version=None)

    def update_task_plan_status(self, plan_id: str, status: str) -> bool:
        """Updates the status of a persisted plan (e.g., ACTIVE, COMPLETED, SUPERSEDED)."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute(
                        "UPDATE task_plans SET status = ?, updated_at = ? WHERE plan_id = ?",
                        (status, time.time(), plan_id),
                    )
                    return cur.rowcount > 0
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to update status for plan {plan_id}: {e}")
                return False

    def claim_dispatch(
        self,
        task_id: str,
        step_id: str,
        attempt_id: str,
        worker_id: str,
        lease_duration: float = 60.0,
        generation: int = 1,
    ) -> Optional[Dict[str, Any]]:
        """
        Atomically claims execution dispatch for a (task_id, step_id).
        Enforces:
        - Mutual exclusion: only one active worker holds an unexpired lease.
        - Fencing: stale expired leases are timed out and generation monotonically incremented.
        - Idempotency: duplicate claim attempts return None without corrupting state.
        """
        with self._db_lock:
            try:
                with self._conn() as conn:
                    # Serialize read/claim across store instances and processes.
                    conn.execute("BEGIN IMMEDIATE")
                    now = time.time()
                    # A lease is a worker-liveness signal, not evidence that an
                    # external action did not happen. Preserve uncertain work.
                    uncertain = conn.execute(
                        "SELECT 1 FROM execution_attempts WHERE task_id = ? "
                        "AND status IN ('INVOKING', 'OUTCOME_UNKNOWN') LIMIT 1",
                        (task_id,),
                    ).fetchone()
                    completed = conn.execute(
                        "SELECT 1 FROM task_dispatch_claims WHERE task_id = ? "
                        "AND step_id = ? AND status = 'COMPLETED' LIMIT 1",
                        (task_id, step_id),
                    ).fetchone()
                    if uncertain or completed:
                        return None
                    cur = conn.execute(
                        """
                        SELECT claim_id, attempt_id, worker_id, lease_expiry, generation, status
                        FROM task_dispatch_claims
                        WHERE task_id = ? AND step_id = ? AND status IN ('CLAIMED', 'EXECUTING', 'VERIFYING')
                        """,
                        (task_id, step_id),
                    )
                    active_rows = cur.fetchall()
                    max_gen = 0
                    for r in active_rows:
                        if r["generation"] > max_gen:
                            max_gen = r["generation"]
                        if r["lease_expiry"] > now:
                            # Active unexpired lease held by another worker/scheduler
                            logger.info(
                                f"[TaskStateStore] Step {task_id}:{step_id} already actively claimed by "
                                f"worker={r['worker_id']} (expires in {r['lease_expiry'] - now:.1f}s)"
                            )
                            return None
                        else:
                            # Lease expired: fence this claim
                            conn.execute(
                                "UPDATE task_dispatch_claims SET status = 'TIMEOUT', updated_at = ? WHERE claim_id = ?",
                                (now, r["claim_id"]),
                            )

                    cur_max = conn.execute(
                        "SELECT MAX(generation) as mg FROM task_dispatch_claims WHERE task_id = ? AND step_id = ?",
                        (task_id, step_id),
                    )
                    row_max = cur_max.fetchone()
                    if row_max and row_max["mg"] is not None and row_max["mg"] > max_gen:
                        max_gen = row_max["mg"]

                    new_gen = max(generation, max_gen + 1)
                    claim_id = f"claim_{uuid.uuid4().hex[:12]}"
                    expiry = now + lease_duration

                    conn.execute(
                        """
                        INSERT INTO task_dispatch_claims (
                            claim_id, task_id, step_id, attempt_id, worker_id,
                            claim_timestamp, lease_expiry, generation, status, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'CLAIMED', ?, ?)
                        """,
                        (claim_id, task_id, step_id, attempt_id, worker_id, now, expiry, new_gen, now, now),
                    )
                    return {
                        "claim_id": claim_id,
                        "task_id": task_id,
                        "step_id": step_id,
                        "attempt_id": attempt_id,
                        "worker_id": worker_id,
                        "claim_timestamp": now,
                        "lease_expiry": expiry,
                        "generation": new_gen,
                        "status": "CLAIMED",
                    }
            except Exception as e:
                logger.error(f"[TaskStateStore] Error claiming dispatch for {task_id}:{step_id}: {e}")
                return None

    def heartbeat_claim(self, claim_id: str, additional_lease: float = 60.0) -> bool:
        """Extends the lease duration of an active claim."""
        with self._db_lock:
            try:
                now = time.time()
                with self._conn() as conn:
                    cur = conn.execute(
                        """
                        UPDATE task_dispatch_claims
                        SET lease_expiry = ? + ?, updated_at = ?
                        WHERE claim_id = ? AND status IN ('CLAIMED', 'EXECUTING', 'VERIFYING')
                        """,
                        (now, additional_lease, now, claim_id),
                    )
                    return cur.rowcount > 0
            except Exception as e:
                logger.error(f"[TaskStateStore] Heartbeat failed for claim {claim_id}: {e}")
                return False

    def finalize_claim(
        self,
        claim_id: str,
        status: str = "COMPLETED",
        generation: Optional[int] = None,
    ) -> bool:
        """
        Finalizes a dispatch claim upon step termination.
        Enforces generation fencing: rejects update if caller's generation is stale or claim already timed out.
        """
        with self._db_lock:
            try:
                now = time.time()
                with self._conn() as conn:
                    if generation is not None:
                        cur = conn.execute(
                            """
                            UPDATE task_dispatch_claims
                            SET status = ?, updated_at = ?
                            WHERE claim_id = ? AND generation = ? AND status IN ('CLAIMED', 'EXECUTING', 'VERIFYING')
                            """,
                            (status, now, claim_id, generation),
                        )
                    else:
                        cur = conn.execute(
                            """
                            UPDATE task_dispatch_claims
                            SET status = ?, updated_at = ?
                            WHERE claim_id = ? AND status IN ('CLAIMED', 'EXECUTING', 'VERIFYING')
                            """,
                            (status, now, claim_id),
                        )
                    return cur.rowcount > 0
            except Exception as e:
                logger.error(f"[TaskStateStore] Finalize failed for claim {claim_id}: {e}")
                return False

    def get_active_claims(self) -> List[Dict[str, Any]]:
        """Returns all currently active dispatch claims."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute(
                        """
                        SELECT claim_id, task_id, step_id, attempt_id, worker_id,
                               claim_timestamp, lease_expiry, generation, status
                        FROM task_dispatch_claims
                        WHERE status IN ('CLAIMED', 'EXECUTING', 'VERIFYING')
                        ORDER BY claim_timestamp ASC
                        """
                    )
                    return [dict(r) for r in cur.fetchall()]
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to list active claims: {e}")
                return []

    def get_nonterminal_canonical_tasks(self) -> List[CanonicalTaskState]:
        """
        Returns all nonterminal canonical tasks for durable restart reconstruction.
        Excludes terminal states (COMPLETED, FAILED, CANCELLED, EXPIRED).
        """
        with self._db_lock:
            try:
                with self._conn() as conn:
                    placeholders = ",".join("?" for _ in TERMINAL_TASK_STATES)
                    query = f"""
                        SELECT *
                        FROM canonical_tasks
                        WHERE status NOT IN ({placeholders})
                        ORDER BY created_at ASC
                    """
                    cur = conn.execute(query, tuple(TERMINAL_TASK_STATES))
                    rows = cur.fetchall()
                    result = []
                    for row in rows:
                        try:
                            # Reconstruct CanonicalTaskState
                            def safe_json(val, default):
                                if not val:
                                    return default
                                if isinstance(val, (dict, list)):
                                    return val
                                try:
                                    return json.loads(val)
                                except Exception:
                                    return default

                            task = CanonicalTaskState(
                                task_id=row["task_id"],
                                session_id=row["session_id"],
                                conversation_id=row["conversation_id"],
                                parent_task_id=row["parent_task_id"],
                                goal=row["goal"],
                                intent=row["intent"],
                                status=row["status"],
                                priority=row["priority"],
                                current_milestone=row["current_milestone"],
                                current_state=row["current_state"],
                                variables=safe_json(row["variables"], {}),
                                constraints=safe_json(row["constraints"], []),
                                required_resources=safe_json(row["required_resources"], []),
                                active_agent=row["active_agent"],
                                active_tool=row["active_tool"],
                                pending_question=row["pending_question"],
                                pending_user_input=row["pending_user_input"],
                                pending_input_schema=safe_json(row["pending_input_schema"], {}),
                                waiting_reason=row["waiting_reason"],
                                waiting_since=row["waiting_since"],
                                resumable=bool(row["resumable"]),
                                checkpoints=safe_json(row["checkpoints"], []),
                                verified_artifacts=safe_json(row["verified_artifacts"], []),
                                recovery_state=safe_json(row["recovery_state"], {}),
                                retry_count=row["retry_count"],
                                task_deadline=row["task_deadline"],
                                context_version=row["context_version"],
                                task_version=row["task_version"],
                                created_at=row["created_at"],
                                updated_at=row["updated_at"],
                                completed_at=row["completed_at"],
                            )
                            result.append(task)
                        except Exception as row_err:
                            logger.error(f"[TaskStateStore] Failed parsing canonical task row {row['task_id']}: {row_err}")
                    return result
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to query nonterminal tasks: {e}")
                return []

    def get_task_execution_attempts(self, task_id: str) -> List[Dict[str, Any]]:
        """Returns all recorded execution attempts for a task in chronological order."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute(
                        """
                        SELECT attempt_id, task_id, lease_id, approval_id, tool_name, operation,
                               canonical_resource_id, canonical_arg_digest, status, process_instance_id,
                               capability_id, capability_token_hash, capability_expires_at_utc,
                               invoked_at_utc, completed_at_utc, error_type, error_message,
                               reconciliation_status, reconciled_at_utc
                        FROM execution_attempts
                        WHERE task_id = ?
                        ORDER BY invoked_at_utc ASC, attempt_id ASC
                        """,
                        (task_id,),
                    )
                    return [dict(r) for r in cur.fetchall()]
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to get execution attempts for task {task_id}: {e}")
                return []


def get_task_state_store(db_path: Optional[str] = None) -> TaskStateStore:
    return TaskStateStore.get_instance(db_path)


