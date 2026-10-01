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
                """)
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


def get_task_state_store(db_path: Optional[str] = None) -> TaskStateStore:
    return TaskStateStore.get_instance(db_path)
