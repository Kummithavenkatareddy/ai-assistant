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
from contextlib import contextmanager
from typing import Optional, Dict, Any, Tuple, List
from logs.logger import logger

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DEFAULT_DB_PATH = os.path.join(_REPO_ROOT, "database", "memory.db")

TERMINAL_STATES = frozenset({"COMPLETED", "SUCCEEDED", "FAILED", "CANCELLED"})


class TaskStateStore:
    """
    Authoritative SQLite store for durable task lifecycle and execution ownership.
    Reuses existing database/memory.db.
    """
    _instance: Optional["TaskStateStore"] = None
    _lock = threading.Lock()

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = db_path or _DEFAULT_DB_PATH
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._db_lock = threading.Lock()
        self._bootstrap()

    @classmethod
    def get_instance(cls, db_path: Optional[str] = None) -> "TaskStateStore":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls(db_path)
            return cls._instance

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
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


def get_task_state_store(db_path: Optional[str] = None) -> TaskStateStore:
    return TaskStateStore.get_instance(db_path)
