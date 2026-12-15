"""
Authoritative Task State and Execution Ownership Persistence for Sam.
persistence/task_state_store.py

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
import hashlib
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
    """Resolves authoritative database path prioritizing SAM_DATABASE_PATH, SAM_DATA_DIR, and fail-closed test isolation."""
    from persistence.database import resolve_task_database_path
    return resolve_task_database_path()

TERMINAL_STATES = frozenset({"COMPLETED", "SUCCEEDED", "FAILED", "CANCELLED"})


class TaskStateStore:
    """
    Authoritative SQLite store for durable task lifecycle and execution ownership.
    Reuses existing database/memory.db.
    """
    _instance: Optional["TaskStateStore"] = None
    _lock = threading.Lock()

    def __init__(self, db_path: Optional[str] = None) -> None:
        from persistence.database import resolve_task_database_path, ensure_parent_dir
        self.db_path = resolve_task_database_path(db_path)
        ensure_parent_dir(self.db_path)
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
        from persistence.database import get_sqlite_lock, open_sqlite_connection
        owner_key = f"task_store:{self.db_path}"
        with get_sqlite_lock(self.db_path, owner_key=owner_key):
            conn, should_close = open_sqlite_connection(
                self.db_path,
                timeout=30.0,
                foreign_keys=True,
                wal_mode=True,
                owner_key=owner_key,
            )
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                if should_close:
                    conn.close()

    def _bootstrap(self) -> None:
        """Bootstraps durable task, execution, event, and approval tables via canonical migrations."""
        from persistence.migrations import ensure_task_approval_schema
        with self._db_lock:
            with self._conn() as conn:
                ensure_task_approval_schema(conn, lock=self._db_lock)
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
                            task_deadline, context_version, task_version,
                            active_plan_id, active_plan_version, modification_pending, pending_modification_id,
                            created_at, updated_at, completed_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                            active_plan_id = excluded.active_plan_id,
                            active_plan_version = excluded.active_plan_version,
                            modification_pending = excluded.modification_pending,
                            pending_modification_id = excluded.pending_modification_id,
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
                        d.get("active_plan_id") or "",
                        int(d.get("active_plan_version") or 0),
                        1 if d.get("modification_pending") else 0,
                        d.get("pending_modification_id") or "",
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
            from events.bus import get_event_bus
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
                            elif k in (
                                "goal", "pending_question", "waiting_reason", "active_agent",
                                "active_tool", "current_milestone", "priority", "task_deadline",
                                "waiting_since", "resumable", "active_plan_id", "pending_modification_id",
                            ):
                                upd_fields.append(f"{k} = ?")
                                upd_vals.append("" if (k == "pending_modification_id" and v is None) else v)
                            elif k in ("retry_count", "active_plan_version", "modification_pending"):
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

    def get_active_tasks(self, session_id: Optional[str] = None, limit: int = 50) -> List[CanonicalTaskState]:
        """Retrieves non-terminal parent canonical tasks, optionally scoped to session_id."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    if session_id:
                        cur = conn.execute(
                            """
                            SELECT * FROM canonical_tasks
                            WHERE session_id = ?
                              AND (parent_task_id IS NULL OR parent_task_id = '')
                              AND status NOT IN ('COMPLETED', 'FAILED', 'CANCELLED', 'EXPIRED', 'REJECTED')
                            ORDER BY updated_at DESC LIMIT ?
                            """,
                            (session_id, limit),
                        )
                    else:
                        cur = conn.execute(
                            """
                            SELECT * FROM canonical_tasks
                            WHERE (parent_task_id IS NULL OR parent_task_id = '')
                              AND status NOT IN ('COMPLETED', 'FAILED', 'CANCELLED', 'EXPIRED', 'REJECTED')
                            ORDER BY updated_at DESC LIMIT ?
                            """,
                            (limit,),
                        )
                    return [CanonicalTaskState.from_dict(dict(r)) for r in cur.fetchall()]
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to query active tasks: {e}")
                return []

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

    def get_recent_completed_tasks(
        self,
        session_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
        limit: int = 5,
        session_ids: Optional[List[str]] = None,
    ) -> List[CanonicalTaskState]:
        """Retrieves recent COMPLETED parent canonical tasks strictly scoped to session_id(s)/conversation_id."""
        sess_list = [str(s).strip() for s in (session_ids or []) if str(s).strip()]
        if session_id and str(session_id).strip() not in sess_list:
            sess_list.insert(0, str(session_id).strip())
        if not sess_list and not conversation_id:
            return []
        with self._db_lock:
            try:
                with self._conn() as conn:
                    if sess_list:
                        placeholders = ",".join("?" for _ in sess_list)
                        if conversation_id:
                            cur = conn.execute(
                                f"""
                                SELECT * FROM canonical_tasks
                                WHERE status = 'COMPLETED'
                                  AND (parent_task_id IS NULL OR parent_task_id = '')
                                  AND (session_id IN ({placeholders}) OR conversation_id = ?)
                                ORDER BY updated_at DESC LIMIT ?
                                """,
                                (*sess_list, conversation_id, limit),
                            )
                        else:
                            cur = conn.execute(
                                f"""
                                SELECT * FROM canonical_tasks
                                WHERE status = 'COMPLETED'
                                  AND (parent_task_id IS NULL OR parent_task_id = '')
                                  AND session_id IN ({placeholders})
                                ORDER BY updated_at DESC LIMIT ?
                                """,
                                (*sess_list, limit),
                            )
                    else:
                        cur = conn.execute(
                            """
                            SELECT * FROM canonical_tasks
                            WHERE status = 'COMPLETED'
                              AND (parent_task_id IS NULL OR parent_task_id = '')
                              AND conversation_id = ?
                            ORDER BY updated_at DESC LIMIT ?
                            """,
                            (conversation_id, limit),
                        )
                    return [CanonicalTaskState.from_dict(dict(r)) for r in cur.fetchall()]
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to query recent completed tasks: {e}")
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
                            "_verified_completed_operations": d.get("verified_completed_operations", []),
                            "_collected_facts": d.get("collected_facts", []),
                            "_failed_strategies": d.get("failed_strategies", []),
                            "_uncertain_operations": d.get("uncertain_operations", []),
                            "_constraint_version": int(d.get("constraint_version", 1)),
                            "_normalized_state_history": d.get("normalized_state_history", []),
                            "_budgets": d.get("budgets", {}),
                            "_success_criteria": d.get("success_criteria", []),
                            "_required_capabilities": d.get("required_capabilities", []),
                            "_verification_debt": d.get("verification_debt", []),
                            "_document_epoch": int(d.get("document_epoch", 0)),
                            "_milestone_no_progress": d.get("milestone_no_progress", {}),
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
                    rec_state = json.loads(row["recovery_state"] or "{}")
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
                        "last_action": rec_state.get("_last_action"),
                        "last_action_result": rec_state.get("_last_action_result"),
                        "checkpoints": json.loads(row["checkpoints"] or "[]"),
                        "pending_user_action": json.loads(row["pending_user_action"] or "{}") or None,
                        "recovery_state": rec_state,
                        "current_url": row["current_url"] or "",
                        "current_page_identity": row["current_page_identity"] or "",
                        "active_tab_id": row["active_tab_id"] or "",
                        "timestamps": json.loads(row["timestamps"] or "{}"),
                        "page_interaction_mode": row["page_interaction_mode"] if "page_interaction_mode" in keys else "AGENT_CONTROLLED",
                        "destination_verification": json.loads(row["destination_verification"] or "{}") if "destination_verification" in keys and row["destination_verification"] else None,
                        "platform_discovery": json.loads(row["platform_discovery"] or "{}") if "platform_discovery" in keys and row["platform_discovery"] else None,
                        "observation_fingerprint": row["observation_fingerprint"] if "observation_fingerprint" in keys else "",
                        "verified_completed_operations": list(rec_state.get("_verified_completed_operations") or []),
                        "collected_facts": list(rec_state.get("_collected_facts") or []),
                        "failed_strategies": list(rec_state.get("_failed_strategies") or []),
                        "uncertain_operations": list(rec_state.get("_uncertain_operations") or []),
                        "constraint_version": int(rec_state.get("_constraint_version", 1)),
                        "normalized_state_history": list(rec_state.get("_normalized_state_history") or []),
                        "budgets": dict(rec_state.get("_budgets") or {
                            "max_actions": 25,
                            "actions_used": 0,
                            "max_retries": 5,
                            "retries_used": 0,
                            "max_elapsed_sec": 180.0,
                            "max_no_progress": 3,
                            "no_progress_count": 0,
                        }),
                        "success_criteria": list(rec_state.get("_success_criteria") or []),
                        "required_capabilities": list(rec_state.get("_required_capabilities") or []),
                        "verification_debt": list(rec_state.get("_verification_debt") or []),
                        "document_epoch": int(rec_state.get("_document_epoch", 0)),
                        "milestone_no_progress": dict(rec_state.get("_milestone_no_progress") or {}),
                    }
                    return BrowserTaskContext.from_dict(d)

            except Exception as exc:
                logger.error(f"[TaskStateStore] Failed to load browser task context {task_id}: {exc}", exc_info=True)
                return None

    def find_waiting_browser_task(
        self,
        *,
        scheduler_step_id: str = "",
        parent_task_id: str = "",
    ) -> Optional[Any]:
        """Finds a WAITING_FOR_USER browser_task_context linked to the given scheduler step or parent task."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute(
                        "SELECT task_id, variables FROM browser_task_contexts WHERE status = 'WAITING_FOR_USER' ORDER BY rowid DESC LIMIT 20"
                    )
                    for row in cur.fetchall():
                        try:
                            v = json.loads(row["variables"] or "{}")
                        except Exception:
                            v = {}
                        if scheduler_step_id and str(v.get("scheduler_step_id") or "") == scheduler_step_id:
                            return self.load_browser_task_context(row["task_id"])
                        if parent_task_id and str(v.get("parent_task_id") or "") == parent_task_id:
                            return self.load_browser_task_context(row["task_id"])
            except Exception as exc:
                logger.debug(f"[TaskStateStore] find_waiting_browser_task note: {exc}")
        return None

    def find_latest_browser_task(
        self,
        *,
        scheduler_step_id: str = "",
        parent_task_id: str = "",
        exclude_statuses: Tuple[str, ...] = ("SUCCEEDED", "CANCELLED"),
    ) -> Optional[Any]:
        """Finds the most recent durable browser_task_context for a parent task or scheduler step (WP3)."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute(
                        "SELECT task_id, status, variables FROM browser_task_contexts ORDER BY rowid DESC LIMIT 30"
                    )
                    for row in cur.fetchall():
                        if str(row["status"] or "") in exclude_statuses:
                            continue
                        try:
                            v = json.loads(row["variables"] or "{}")
                        except Exception:
                            v = {}
                        if scheduler_step_id and str(v.get("scheduler_step_id") or "") == scheduler_step_id:
                            return self.load_browser_task_context(row["task_id"])
                        if parent_task_id and str(v.get("parent_task_id") or "") == parent_task_id:
                            return self.load_browser_task_context(row["task_id"])
            except Exception as exc:
                logger.debug(f"[TaskStateStore] find_latest_browser_task note: {exc}")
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
        parent_task_id: Optional[str] = None,
        plan_id: Optional[str] = None,
        plan_version: Optional[Union[str, int]] = None,
    ) -> bool:
        """
        Transitions an execution attempt from CAPABILITY_ISSUED to INVOKING within
        an explicit BEGIN IMMEDIATE transaction and records an audit log entry,
        re-verifying plan eligibility & approval revocation atomically inside
        the same write transaction.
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

                eff_parent = parent_task_id
                if not eff_parent and ":v" in str(att_task_id):
                    eff_parent = str(att_task_id).split(":v", 1)[0]
                if eff_parent:
                    ok_elig, elig_reason = self._check_plan_eligibility_conn(
                        conn,
                        parent_task_id=eff_parent,
                        plan_id=plan_id,
                        plan_version=plan_version,
                    )
                    if not ok_elig:
                        raise ConcurrentStateMutationError(
                            f"Plan fenced/ineligible at INVOKING boundary: {elig_reason}"
                        )

                if att_approval_id:
                    appr_row = conn.execute(
                        "SELECT status FROM trusted_approvals WHERE approval_id = ? LIMIT 1",
                        (att_approval_id,),
                    ).fetchone()
                    if appr_row is not None and str(appr_row["status"] or "") not in ("CLAIMED",):
                        raise ConcurrentStateMutationError(
                            f"Approval '{att_approval_id}' is no longer CLAIMED (status={appr_row['status']}) at INVOKING boundary."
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

    def count_task_events(self, task_id: str, event_type: str) -> int:
        """Returns the exact unbounded persisted count of a specific lifecycle event type for a task."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    row = conn.execute(
                        "SELECT COUNT(*) AS cnt FROM task_events WHERE task_id = ? AND event_type = ?",
                        (task_id, event_type),
                    ).fetchone()
                    return int(row["cnt"]) if row else 0
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to count events for task {task_id}: {e}")
                return 0

    def try_activate_corrective_replan(
        self,
        *,
        task_id: str,
        plan_id: str,
        version: int,
        plan_data: Dict[str, Any],
        max_replans: int,
        expected_active_plan_id: Optional[str],
        expected_active_version: Optional[int],
        event_payload: Dict[str, Any],
    ) -> Tuple[bool, str]:
        """Atomically validates budget, active modification fences, and active plan before activating a corrective replan."""
        with self._db_lock:
            try:
                now = time.time()
                p_str = json.dumps(plan_data) if isinstance(plan_data, dict) else str(plan_data)
                e_str = json.dumps(event_payload or {}, default=str)
                with self._conn() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    cnt_row = conn.execute(
                        "SELECT COUNT(*) AS cnt FROM task_events WHERE task_id = ? AND event_type = 'CLOSED_LOOP_REPLAN_ACTIVATED'",
                        (task_id,),
                    ).fetchone()
                    used = int(cnt_row["cnt"]) if cnt_row else 0
                    if used >= max_replans:
                        return False, f"Replan budget exhausted ({used}/{max_replans})"

                    mod_row = conn.execute(
                        "SELECT modification_request_id FROM task_modification_requests "
                        "WHERE task_id = ? AND status IN ('ACCEPTED', 'PENDING', 'FENCING', 'REPLANNING', 'VALIDATING') "
                        "LIMIT 1",
                        (task_id,),
                    ).fetchone()
                    if mod_row:
                        return False, "Active user-driven plan modification supersedes automatic replanning"

                    if expected_active_plan_id is not None or expected_active_version is not None:
                        cur_active = conn.execute(
                            "SELECT plan_id, version FROM task_plans WHERE task_id = ? AND is_active = 1 LIMIT 1",
                            (task_id,),
                        ).fetchone()
                        cur_pid = cur_active["plan_id"] if cur_active else ""
                        cur_ver = int(cur_active["version"]) if cur_active else 0
                        if expected_active_plan_id is not None and cur_pid != expected_active_plan_id:
                            return False, f"Active plan changed concurrently ('{cur_pid}' != '{expected_active_plan_id}')"
                        if expected_active_version is not None and cur_ver != int(expected_active_version):
                            return False, f"Active plan version changed concurrently ({cur_ver} != {expected_active_version})"

                    conn.execute(
                        """
                        UPDATE task_plans
                        SET is_active = 0,
                            status = CASE
                                WHEN status IN ('VALIDATED', 'ACTIVE', 'FENCED') THEN 'SUPERSEDED'
                                ELSE status
                            END,
                            superseded_by_plan_id = CASE
                                WHEN superseded_by_plan_id = '' THEN ?
                                ELSE superseded_by_plan_id
                            END,
                            updated_at = ?
                        WHERE task_id = ? AND plan_id != ? AND is_active = 1
                        """,
                        (plan_id, now, task_id, plan_id),
                    )
                    conn.execute(
                        """
                        INSERT INTO task_plans (
                            plan_id, task_id, version, status, plan_data,
                            modification_request_id, activated_at, is_active, reconciled_summary_json,
                            created_at, updated_at
                        )
                        VALUES (?, ?, ?, 'VALIDATED', ?, '', ?, 1, '{}', ?, ?)
                        ON CONFLICT(plan_id) DO UPDATE SET
                            version = excluded.version,
                            status = excluded.status,
                            plan_data = excluded.plan_data,
                            is_active = 1,
                            updated_at = excluded.updated_at
                        """,
                        (plan_id, task_id, version, p_str, now, now, now),
                    )
                    conn.execute(
                        "UPDATE canonical_tasks SET active_plan_id = ?, active_plan_version = ?, updated_at = ? WHERE task_id = ?",
                        (plan_id, version, now, task_id),
                    )
                    conn.execute(
                        "INSERT INTO task_events (task_id, execution_id, event_type, timestamp, payload) VALUES (?, '', 'CLOSED_LOOP_REPLAN_ACTIVATED', ?, ?)",
                        (task_id, now, e_str),
                    )
                    return True, ""
            except Exception as exc:
                logger.error(f"[TaskStateStore] Atomic corrective replan activation failed for {task_id}: {exc}")
                return False, str(exc)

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
        *,
        activate: Optional[bool] = None,
        expected_active_plan_id: Optional[str] = None,
        expected_active_version: Optional[int] = None,
        modification_request_id: str = "",
        reconciled_summary: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Durably persists or atomically activates a validated task plan."""
        norm_status = str(status or "VALIDATED").upper().strip()
        should_activate = (
            bool(activate)
            if activate is not None
            else norm_status in ("VALIDATED", "ACTIVE")
        )
        with self._db_lock:
            try:
                now = time.time()
                p_str = json.dumps(plan_data) if isinstance(plan_data, dict) else str(plan_data)
                rec_str = json.dumps(reconciled_summary or {}, default=str)
                with self._conn() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    if expected_active_plan_id is not None or expected_active_version is not None:
                        cur_active = conn.execute(
                            "SELECT plan_id, version FROM task_plans WHERE task_id = ? AND is_active = 1 LIMIT 1",
                            (task_id,),
                        ).fetchone()
                        cur_pid = cur_active["plan_id"] if cur_active else ""
                        cur_ver = int(cur_active["version"]) if cur_active else 0
                        if expected_active_plan_id is not None and cur_pid != expected_active_plan_id:
                            return False
                        if expected_active_version is not None and cur_ver != int(expected_active_version):
                            return False

                    if should_activate:
                        conn.execute(
                            """
                            UPDATE task_plans
                            SET is_active = 0,
                                status = CASE
                                    WHEN status IN ('VALIDATED', 'ACTIVE', 'FENCED') THEN 'SUPERSEDED'
                                    ELSE status
                                END,
                                superseded_by_plan_id = CASE
                                    WHEN superseded_by_plan_id = '' THEN ?
                                    ELSE superseded_by_plan_id
                                END,
                                updated_at = ?
                            WHERE task_id = ? AND plan_id != ? AND is_active = 1
                            """,
                            (plan_id, now, task_id, plan_id),
                        )

                    conn.execute(
                        """
                        INSERT INTO task_plans (
                            plan_id, task_id, version, status, plan_data,
                            modification_request_id, activated_at, is_active, reconciled_summary_json,
                            created_at, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(plan_id) DO UPDATE SET
                            version = excluded.version,
                            status = excluded.status,
                            plan_data = excluded.plan_data,
                            modification_request_id = COALESCE(NULLIF(excluded.modification_request_id, ''), task_plans.modification_request_id),
                            activated_at = COALESCE(excluded.activated_at, task_plans.activated_at),
                            is_active = excluded.is_active,
                            reconciled_summary_json = excluded.reconciled_summary_json,
                            updated_at = excluded.updated_at
                        """,
                        (
                            plan_id, task_id, int(version), norm_status, p_str,
                            modification_request_id or "",
                            now if should_activate else None,
                            1 if should_activate else 0,
                            rec_str,
                            now, now,
                        ),
                    )
                    if should_activate:
                        conn.execute(
                            """
                            UPDATE canonical_tasks
                            SET active_plan_id = ?, active_plan_version = ?, updated_at = ?
                            WHERE task_id = ?
                            """,
                            (plan_id, int(version), now, task_id),
                        )
                return True
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to save plan {plan_id} for task {task_id}: {e}")
                return False

    @staticmethod
    def _row_to_plan_dict(row: sqlite3.Row) -> Dict[str, Any]:
        p_raw = row["plan_data"]
        try:
            p_dict = json.loads(p_raw) if isinstance(p_raw, str) else (p_raw or {})
        except Exception:
            p_dict = {"raw": p_raw}
        r_raw = row["reconciled_summary_json"] if "reconciled_summary_json" in row.keys() else "{}"
        try:
            rec_dict = json.loads(r_raw) if isinstance(r_raw, str) else (r_raw or {})
        except Exception:
            rec_dict = {}
        return {
            "plan_id": row["plan_id"],
            "task_id": row["task_id"],
            "version": int(row["version"]),
            "status": row["status"],
            "plan_data": p_dict,
            "superseded_by_plan_id": row["superseded_by_plan_id"] if "superseded_by_plan_id" in row.keys() else "",
            "modification_request_id": row["modification_request_id"] if "modification_request_id" in row.keys() else "",
            "fenced_at": row["fenced_at"] if "fenced_at" in row.keys() else None,
            "activated_at": row["activated_at"] if "activated_at" in row.keys() else None,
            "is_active": bool(row["is_active"]) if "is_active" in row.keys() else False,
            "reconciled_summary": rec_dict,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def get_task_plan(self, task_id: str, version: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Retrieves a persisted plan for a task (specific version or latest)."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    if version is not None:
                        cur = conn.execute(
                            "SELECT * FROM task_plans WHERE task_id = ? AND version = ? ORDER BY updated_at DESC LIMIT 1",
                            (task_id, int(version)),
                        )
                    else:
                        cur = conn.execute(
                            "SELECT * FROM task_plans WHERE task_id = ? ORDER BY version DESC, updated_at DESC LIMIT 1",
                            (task_id,),
                        )
                    row = cur.fetchone()
                    return self._row_to_plan_dict(row) if row else None
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to get plan for task {task_id}: {e}")
                return None

    def get_active_task_plan(self, task_id: str) -> Optional[Dict[str, Any]]:
        """Returns the sole currently active authoritative plan for task_id (is_active=1), if any."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    row = conn.execute(
                        "SELECT * FROM task_plans WHERE task_id = ? AND is_active = 1 LIMIT 1",
                        (task_id,),
                    ).fetchone()
                    return self._row_to_plan_dict(row) if row else None
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to get active plan for task {task_id}: {e}")
                return None

    def get_task_plan_by_id(self, plan_id: str) -> Optional[Dict[str, Any]]:
        """Retrieves a persisted plan row by plan_id."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    row = conn.execute("SELECT * FROM task_plans WHERE plan_id = ? LIMIT 1", (plan_id,)).fetchone()
                    return self._row_to_plan_dict(row) if row else None
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to get plan {plan_id}: {e}")
                return None

    def list_task_plans(self, task_id: str) -> List[Dict[str, Any]]:
        """Returns all persisted plan versions for task_id ordered oldest to newest."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    rows = conn.execute(
                        "SELECT * FROM task_plans WHERE task_id = ? ORDER BY version ASC, created_at ASC",
                        (task_id,),
                    ).fetchall()
                    return [self._row_to_plan_dict(r) for r in rows]
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to list plans for task {task_id}: {e}")
                return []

    def get_latest_task_plan(self, task_id: str) -> Optional[Dict[str, Any]]:
        """Convenience method returning the most recent plan version for a task."""
        return self.get_task_plan(task_id, version=None)

    def update_task_plan_status(self, plan_id: str, status: str) -> bool:
        """Updates the status of a persisted plan (e.g., ACTIVE, FENCED, SUPERSEDED, CANCELLED)."""
        norm_status = str(status or "").upper().strip()
        with self._db_lock:
            try:
                now = time.time()
                with self._conn() as conn:
                    clear_active = norm_status in ("FENCED", "SUPERSEDED", "CANCELLED", "REJECTED", "FAILED", "EXPIRED")
                    cur = conn.execute(
                        """
                        UPDATE task_plans
                        SET status = ?,
                            is_active = CASE WHEN ? THEN 0 ELSE is_active END,
                            fenced_at = CASE WHEN ? = 'FENCED' THEN COALESCE(fenced_at, ?) ELSE fenced_at END,
                            updated_at = ?
                        WHERE plan_id = ?
                        """,
                        (norm_status, 1 if clear_active else 0, norm_status, now, now, plan_id),
                    )
                    return cur.rowcount > 0
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to update status for plan {plan_id}: {e}")
                return False

    def is_plan_eligible(
        self,
        parent_task_id: str,
        plan_id: Optional[str] = None,
        plan_version: Optional[Union[str, int]] = None,
    ) -> Tuple[bool, str]:
        """Authoritatively verifies whether (parent_task_id, plan_id, plan_version) is eligible for dispatch/execution."""
        if not parent_task_id:
            return True, "NO_PARENT_TASK"
        with self._db_lock:
            try:
                with self._conn() as conn:
                    return self._check_plan_eligibility_conn(
                        conn, parent_task_id=parent_task_id, plan_id=plan_id, plan_version=plan_version
                    )
            except Exception as exc:
                return False, f"ELIGIBILITY_CHECK_ERROR:{type(exc).__name__}"

    @staticmethod
    def _check_plan_eligibility_conn(
        conn: sqlite3.Connection,
        *,
        parent_task_id: str,
        plan_id: Optional[str] = None,
        plan_version: Optional[Union[str, int]] = None,
    ) -> Tuple[bool, str]:
        p_row = conn.execute(
            "SELECT status, modification_pending, active_plan_id, active_plan_version FROM canonical_tasks WHERE task_id = ? LIMIT 1",
            (parent_task_id,),
        ).fetchone()
        if p_row is not None:
            p_status = str(p_row["status"] or "")
            if p_status in ("CANCELLED", "FAILED", "COMPLETED", "EXPIRED", "PARTIALLY_COMPLETED", "OUTCOME_UNKNOWN"):
                return False, f"PARENT_{p_status}"
            if int(p_row["modification_pending"] or 0) == 1:
                return False, "MODIFICATION_PENDING_FENCED"
            act_pid = str(p_row["active_plan_id"] or "")
            act_ver = int(p_row["active_plan_version"] or 0)
            if act_pid and plan_id and str(plan_id) != act_pid:
                return False, f"STALE_PLAN_ID:{plan_id}!={act_pid}"
            if act_ver > 0 and plan_version is not None and str(plan_version).strip() != "" and int(plan_version) != act_ver:
                return False, f"STALE_PLAN_VERSION:{plan_version}!={act_ver}"

        if plan_id:
            plan_row = conn.execute(
                "SELECT status, version, is_active FROM task_plans WHERE plan_id = ? LIMIT 1",
                (plan_id,),
            ).fetchone()
            if plan_row is not None:
                pl_status = str(plan_row["status"] or "").upper()
                if pl_status in ("FENCED", "SUPERSEDED", "CANCELLED", "REJECTED", "FAILED", "CANDIDATE"):
                    return False, f"PLAN_{pl_status}"
                if plan_version is not None and str(plan_version).strip() != "" and int(plan_row["version"]) != int(plan_version):
                    return False, f"PLAN_VERSION_MISMATCH:{plan_version}!={plan_row['version']}"
            active_row = conn.execute(
                "SELECT plan_id, version FROM task_plans WHERE task_id = ? AND is_active = 1 LIMIT 1",
                (parent_task_id,),
            ).fetchone()
            if active_row is not None and str(active_row["plan_id"]) != str(plan_id):
                return False, f"SUPERSEDED_BY:{active_row['plan_id']}"

        return True, "ELIGIBLE"

    @staticmethod
    def _compute_modification_digest(
        *,
        parent_task_id: str,
        session_id: str,
        payload: Optional[Dict[str, Any]],
    ) -> str:
        raw = dict(payload or {})
        canonical = {
            "parent_task_id": str(parent_task_id or ""),
            "session_id": str(session_id or ""),
            "updated_goal": str(raw.get("updated_goal") or ""),
            "updated_parameters": raw.get("updated_parameters") or {},
            "updated_constraints": raw.get("updated_constraints") or [],
            "reason": str(raw.get("reason") or ""),
        }
        return hashlib.sha256(
            json.dumps(canonical, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()

    def admit_modification_and_fence_tx(
        self,
        *,
        modification_request_id: str,
        parent_task_id: str,
        session_id: str,
        expected_plan_id: Optional[str] = None,
        expected_plan_version: Optional[int] = None,
        expected_context_version: Optional[int] = None,
        request_payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Atomically validates ownership/CAS versions, admits modification request, and fences active plans."""
        now = time.time()
        payload_copy = dict(request_payload or {})
        req_digest = self._compute_modification_digest(
            parent_task_id=parent_task_id,
            session_id=session_id,
            payload=payload_copy,
        )
        payload_copy["_request_digest"] = req_digest
        req_json = json.dumps(payload_copy, default=str)
        with self._db_lock:
            with self._conn() as conn:
                conn.execute("BEGIN IMMEDIATE")
                existing_req = conn.execute(
                    "SELECT task_id, session_id, status, request_json, result_json FROM task_modification_requests WHERE modification_request_id = ? LIMIT 1",
                    (modification_request_id,),
                ).fetchone()
                if existing_req is not None:
                    try:
                        prev_req_json = json.loads(existing_req["request_json"] or "{}")
                    except Exception:
                        prev_req_json = {}
                    try:
                        prev_res = json.loads(existing_req["result_json"] or "{}")
                    except Exception:
                        prev_res = {}
                    existing_tid = str(existing_req["task_id"] or "")
                    existing_sid = str(existing_req["session_id"] or "")
                    stored_digest = str(prev_req_json.get("_request_digest") or "")
                    if not stored_digest and prev_req_json:
                        stored_digest = self._compute_modification_digest(
                            parent_task_id=existing_tid,
                            session_id=existing_sid,
                            payload=prev_req_json,
                        )
                    if (
                        existing_tid != str(parent_task_id or "")
                        or (session_id and existing_sid and existing_sid != session_id)
                        or (stored_digest and stored_digest != req_digest)
                    ):
                        return {
                            "admitted": False,
                            "idempotent_replay": False,
                            "conflict": True,
                            "status": "REJECTED",
                            "error_code": "IDEMPOTENCY_KEY_CONFLICT",
                            "message": (
                                f"Modification request ID '{modification_request_id}' reused with "
                                "conflicting payload, task, or session."
                            ),
                        }
                    return {
                        "admitted": False,
                        "idempotent_replay": True,
                        "conflict": False,
                        "status": existing_req["status"],
                        "stored_result": prev_res,
                    }

                p_row = conn.execute("SELECT * FROM canonical_tasks WHERE task_id = ? LIMIT 1", (parent_task_id,)).fetchone()
                if p_row is None:
                    return {
                        "admitted": False,
                        "status": "REJECTED",
                        "error_code": "TASK_NOT_FOUND",
                        "message": f"Task '{parent_task_id}' not found.",
                    }
                parent_session = str(p_row["session_id"] or "")
                if session_id and parent_session and session_id != parent_session:
                    return {
                        "admitted": False,
                        "status": "REJECTED",
                        "error_code": "SESSION_MISMATCH",
                        "message": f"Task '{parent_task_id}' belongs to session '{parent_session}', not '{session_id}'.",
                    }

                p_status = str(p_row["status"] or "")
                if p_status == "OUTCOME_UNKNOWN":
                    return {
                        "admitted": False,
                        "status": "BLOCKED_BY_UNCERTAINTY",
                        "error_code": "OUTCOME_UNKNOWN",
                        "message": "Task has uncertain external effects and cannot be modified safely.",
                    }
                if p_status in TERMINAL_TASK_STATES or p_status == "REJECTED":
                    return {
                        "admitted": False,
                        "status": "REJECTED",
                        "error_code": "TASK_ALREADY_TERMINAL",
                        "message": f"Task '{parent_task_id}' is already terminal ({p_status}).",
                    }

                uncertain_attempt = conn.execute(
                    "SELECT attempt_id FROM execution_attempts WHERE (task_id = ? OR task_id LIKE ?) "
                    "AND status = 'OUTCOME_UNKNOWN' LIMIT 1",
                    (parent_task_id, f"{parent_task_id}:%"),
                ).fetchone()
                if uncertain_attempt is not None:
                    return {
                        "admitted": False,
                        "status": "BLOCKED_BY_UNCERTAINTY",
                        "error_code": "OUTCOME_UNKNOWN_ATTEMPT",
                        "message": "Task has an attempt with unknown external outcome.",
                    }

                active_plan = conn.execute(
                    "SELECT * FROM task_plans WHERE task_id = ? AND is_active = 1 LIMIT 1",
                    (parent_task_id,),
                ).fetchone()
                latest_plan = active_plan or conn.execute(
                    "SELECT * FROM task_plans WHERE task_id = ? ORDER BY version DESC, updated_at DESC LIMIT 1",
                    (parent_task_id,),
                ).fetchone()
                cur_plan_id = (
                    (active_plan["plan_id"] if active_plan else None)
                    or (p_row["active_plan_id"] or None)
                    or (latest_plan["plan_id"] if latest_plan else None)
                )
                cur_plan_ver = int(
                    (active_plan["version"] if active_plan else 0)
                    or (p_row["active_plan_version"] or 0)
                    or (latest_plan["version"] if latest_plan else 0)
                )
                cur_ctx_ver = int(p_row["context_version"] or 1)
                cur_task_ver = int(p_row["task_version"] or 1)

                if expected_plan_id is not None and cur_plan_id and expected_plan_id != cur_plan_id:
                    return {
                        "admitted": False,
                        "status": "VERSION_CONFLICT",
                        "error_code": "EXPECTED_PLAN_ID_MISMATCH",
                        "prior_plan_id": cur_plan_id,
                        "prior_plan_version": cur_plan_ver,
                        "context_version": cur_ctx_ver,
                        "task_version": cur_task_ver,
                        "message": f"Expected plan '{expected_plan_id}', active is '{cur_plan_id}'.",
                    }
                if expected_plan_version is not None and int(expected_plan_version) != cur_plan_ver:
                    return {
                        "admitted": False,
                        "status": "VERSION_CONFLICT",
                        "error_code": "EXPECTED_PLAN_VERSION_MISMATCH",
                        "prior_plan_id": cur_plan_id,
                        "prior_plan_version": cur_plan_ver,
                        "context_version": cur_ctx_ver,
                        "task_version": cur_task_ver,
                        "message": f"Expected plan version {expected_plan_version}, active is {cur_plan_ver}.",
                    }
                if expected_context_version is not None and int(expected_context_version) != cur_ctx_ver:
                    return {
                        "admitted": False,
                        "status": "VERSION_CONFLICT",
                        "error_code": "EXPECTED_CONTEXT_VERSION_MISMATCH",
                        "prior_plan_id": cur_plan_id,
                        "prior_plan_version": cur_plan_ver,
                        "context_version": cur_ctx_ver,
                        "task_version": cur_task_ver,
                        "message": f"Expected context version {expected_context_version}, active is {cur_ctx_ver}.",
                    }

                if int(p_row["modification_pending"] or 0) == 1 and str(p_row["pending_modification_id"] or "") != modification_request_id:
                    return {
                        "admitted": False,
                        "status": "VERSION_CONFLICT",
                        "error_code": "CONCURRENT_MODIFICATION_IN_PROGRESS",
                        "prior_plan_id": cur_plan_id,
                        "prior_plan_version": cur_plan_ver,
                        "context_version": cur_ctx_ver,
                        "task_version": cur_task_ver,
                        "message": f"Concurrent modification '{p_row['pending_modification_id']}' is already in progress.",
                    }

                # Admit modification & fence active/non-terminal plan versions atomically
                conn.execute(
                    """
                    UPDATE canonical_tasks
                    SET modification_pending = 1,
                        pending_modification_id = ?,
                        task_version = task_version + 1,
                        updated_at = ?
                    WHERE task_id = ?
                    """,
                    (modification_request_id, now, parent_task_id),
                )
                conn.execute(
                    """
                    UPDATE task_plans
                    SET status = 'FENCED',
                        is_active = 0,
                        fenced_at = COALESCE(fenced_at, ?),
                        updated_at = ?
                    WHERE task_id = ?
                      AND status NOT IN ('SUPERSEDED', 'CANCELLED', 'REJECTED', 'FAILED')
                    """,
                    (now, now, parent_task_id),
                )
                conn.execute(
                    """
                    INSERT INTO task_modification_requests (
                        modification_request_id, task_id, session_id,
                        expected_plan_id, expected_plan_version, status,
                        request_json, result_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'ACCEPTED', ?, '{}', ?, ?)
                    """,
                    (
                        modification_request_id, parent_task_id, session_id or parent_session,
                        expected_plan_id, expected_plan_version, req_json, now, now,
                    ),
                )
                conn.execute(
                    "INSERT INTO task_events (task_id, execution_id, event_type, timestamp, payload) VALUES (?, ?, ?, ?, ?)",
                    (
                        parent_task_id, "", "MODIFICATION_ADMITTED", now,
                        json.dumps({
                            "modification_request_id": modification_request_id,
                            "prior_plan_id": cur_plan_id,
                            "prior_plan_version": cur_plan_ver,
                            "session_id": session_id or parent_session,
                        }),
                    ),
                )
                if cur_plan_id:
                    conn.execute(
                        "INSERT INTO task_events (task_id, execution_id, event_type, timestamp, payload) VALUES (?, ?, ?, ?, ?)",
                        (
                            parent_task_id, "", "PLAN_FENCED", now,
                            json.dumps({
                                "modification_request_id": modification_request_id,
                                "plan_id": cur_plan_id,
                                "plan_version": cur_plan_ver,
                            }),
                        ),
                    )
                return {
                    "admitted": True,
                    "status": "ACCEPTED",
                    "prior_plan_id": cur_plan_id,
                    "prior_plan_version": cur_plan_ver,
                    "latest_plan": self._row_to_plan_dict(latest_plan) if latest_plan else None,
                    "prior_parent_status": p_status,
                    "prior_goal": str(p_row["goal"] or ""),
                    "context_version": cur_ctx_ver,
                    "task_version": cur_task_ver + 1,
                }

    def activate_replacement_plan_tx(
        self,
        *,
        modification_request_id: str,
        parent_task_id: str,
        prior_plan_id: Optional[str],
        candidate_plan_id: str,
        candidate_version: int,
        candidate_plan_data: Dict[str, Any],
        updated_goal: str,
        updated_variables: Dict[str, Any],
        updated_constraints: List[str],
        next_parent_status: str = "RUNNING",
        reconciled_summary: Optional[Dict[str, Any]] = None,
        result_payload: Optional[Dict[str, Any]] = None,
        reason: str = "Plan replacement activated",
    ) -> Tuple[bool, str, Optional[CanonicalTaskState]]:
        """Atomically supersedes old plan, activates replacement plan, updates canonical task, and clears fence."""
        now = time.time()
        with self._db_lock:
            with self._conn() as conn:
                conn.execute("BEGIN IMMEDIATE")
                p_row = conn.execute("SELECT * FROM canonical_tasks WHERE task_id = ? LIMIT 1", (parent_task_id,)).fetchone()
                if p_row is None:
                    return False, "TASK_NOT_FOUND", None
                p_status = str(p_row["status"] or "")
                if p_status in TERMINAL_TASK_STATES or p_status in ("REJECTED", "OUTCOME_UNKNOWN"):
                    return False, f"PARENT_{p_status}", CanonicalTaskState.from_dict(dict(p_row))
                pending_mod = str(p_row["pending_modification_id"] or "")
                if int(p_row["modification_pending"] or 0) == 1 and pending_mod and pending_mod != modification_request_id:
                    return False, "MODIFICATION_OWNERSHIP_CONFLICT", CanonicalTaskState.from_dict(dict(p_row))

                existing_active = conn.execute(
                    "SELECT plan_id, version FROM task_plans WHERE task_id = ? AND is_active = 1 LIMIT 1",
                    (parent_task_id,),
                ).fetchone()
                if existing_active is not None and int(existing_active["version"]) >= int(candidate_version):
                    return False, "VERSION_CONFLICT", CanonicalTaskState.from_dict(dict(p_row))

                # Mark prior plan versions SUPERSEDED cleanly
                conn.execute(
                    """
                    UPDATE task_plans
                    SET status = CASE
                            WHEN status IN ('VALIDATED', 'ACTIVE', 'FENCED') THEN 'SUPERSEDED'
                            ELSE status
                        END,
                        is_active = 0,
                        superseded_by_plan_id = CASE
                            WHEN superseded_by_plan_id = '' THEN ?
                            ELSE superseded_by_plan_id
                        END,
                        updated_at = ?
                    WHERE task_id = ? AND plan_id != ?
                    """,
                    (candidate_plan_id, now, parent_task_id, candidate_plan_id),
                )

                # Insert or promote candidate replacement plan atomically
                p_str = json.dumps(candidate_plan_data, default=str)
                rec_str = json.dumps(reconciled_summary or {}, default=str)
                conn.execute(
                    """
                    INSERT INTO task_plans (
                        plan_id, task_id, version, status, plan_data,
                        modification_request_id, activated_at, is_active, reconciled_summary_json,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, 'VALIDATED', ?, ?, ?, 1, ?, ?, ?)
                    ON CONFLICT(plan_id) DO UPDATE SET
                        version = excluded.version,
                        status = 'VALIDATED',
                        plan_data = excluded.plan_data,
                        modification_request_id = excluded.modification_request_id,
                        activated_at = excluded.activated_at,
                        is_active = 1,
                        reconciled_summary_json = excluded.reconciled_summary_json,
                        updated_at = excluded.updated_at
                    """,
                    (candidate_plan_id, parent_task_id, int(candidate_version), p_str, modification_request_id, now, rec_str, now, now),
                )

                try:
                    checkpoints = json.loads(p_row["checkpoints"] or "[]")
                except Exception:
                    checkpoints = []
                checkpoints.append({
                    "checkpoint_id": f"cp_{len(checkpoints) + 1}",
                    "milestone": "PLAN_SUPERSEDED",
                    "summary": f"Superseded {prior_plan_id or 'none'} -> {candidate_plan_id} ({reason})",
                    "timestamp": now,
                    "metadata": {
                        "modification_request_id": modification_request_id,
                        "prior_plan_id": prior_plan_id,
                        "active_plan_id": candidate_plan_id,
                        "active_plan_version": int(candidate_version),
                    },
                })

                norm_next = str(next_parent_status or "RUNNING").upper().strip()
                conn.execute(
                    """
                    UPDATE canonical_tasks
                    SET goal = ?,
                        variables = ?,
                        constraints = ?,
                        checkpoints = ?,
                        status = ?,
                        current_state = ?,
                        pending_question = NULL,
                        waiting_reason = NULL,
                        pending_user_input = NULL,
                        waiting_since = NULL,
                        resumable = 1,
                        active_plan_id = ?,
                        active_plan_version = ?,
                        modification_pending = 0,
                        pending_modification_id = '',
                        context_version = context_version + 1,
                        task_version = task_version + 1,
                        updated_at = ?
                    WHERE task_id = ?
                    """,
                    (
                        updated_goal,
                        json.dumps(updated_variables, default=str),
                        json.dumps(list(updated_constraints or []), default=str),
                        json.dumps(checkpoints, default=str),
                        norm_next,
                        norm_next,
                        candidate_plan_id,
                        int(candidate_version),
                        now,
                        parent_task_id,
                    ),
                )
                conn.execute(
                    "UPDATE tasks SET status = ?, updated_at = ? WHERE task_id = ?",
                    (norm_next, now, parent_task_id),
                )
                # Finalize unclaimed CLAIMED dispatch claims from superseded plans
                conn.execute(
                    """
                    UPDATE task_dispatch_claims
                    SET status = 'SUPERSEDED', updated_at = ?
                    WHERE task_id LIKE ? AND status IN ('CLAIMED', 'SUSPENDED_WAITING_APPROVAL')
                    """,
                    (now, f"{parent_task_id}:%"),
                )
                conn.execute(
                    """
                    UPDATE task_modification_requests
                    SET status = 'REPLACEMENT_ACTIVATED',
                        result_json = ?,
                        updated_at = ?
                    WHERE modification_request_id = ?
                    """,
                    (json.dumps(result_payload or {}, default=str), now, modification_request_id),
                )
                conn.execute(
                    "INSERT INTO task_events (task_id, execution_id, event_type, timestamp, payload) VALUES (?, ?, ?, ?, ?)",
                    (
                        parent_task_id, "", "PLAN_SUPERSEDED", now,
                        json.dumps({
                            "modification_request_id": modification_request_id,
                            "prior_plan_id": prior_plan_id,
                            "new_plan_id": candidate_plan_id,
                            "new_plan_version": int(candidate_version),
                        }),
                    ),
                )
                conn.execute(
                    "INSERT INTO task_events (task_id, execution_id, event_type, timestamp, payload) VALUES (?, ?, ?, ?, ?)",
                    (
                        parent_task_id, "", "PLAN_ACTIVATED", now,
                        json.dumps({
                            "modification_request_id": modification_request_id,
                            "plan_id": candidate_plan_id,
                            "plan_version": int(candidate_version),
                            "status": norm_next,
                        }),
                    ),
                )
                updated_row = conn.execute("SELECT * FROM canonical_tasks WHERE task_id = ? LIMIT 1", (parent_task_id,)).fetchone()
                updated_state = CanonicalTaskState.from_dict(dict(updated_row)) if updated_row else None
                return True, "REPLACEMENT_ACTIVATED", updated_state

    def record_modification_outcome_tx(
        self,
        *,
        modification_request_id: str,
        parent_task_id: str,
        status: str,
        next_parent_status: Optional[str] = None,
        clear_fence: bool = True,
        preserve_pending_modification_id: bool = False,
        pending_question: Optional[str] = None,
        waiting_reason: Optional[str] = None,
        resumable: bool = True,
        result_payload: Optional[Dict[str, Any]] = None,
        event_type: str = "MODIFICATION_OUTCOME",
    ) -> Optional[CanonicalTaskState]:
        """Atomically updates modification record and safely parks/fails fenced task without restoring obsolete work."""
        now = time.time()
        with self._db_lock:
            with self._conn() as conn:
                conn.execute("BEGIN IMMEDIATE")
                p_row = conn.execute("SELECT * FROM canonical_tasks WHERE task_id = ? LIMIT 1", (parent_task_id,)).fetchone()
                if p_row is None:
                    return None
                p_cur_status = str(p_row["status"] or "")
                eff_status = next_parent_status
                if p_cur_status in TERMINAL_TASK_STATES or p_cur_status == "REJECTED":
                    eff_status = None
                elif p_cur_status == "OUTCOME_UNKNOWN" and eff_status not in ("OUTCOME_UNKNOWN", None):
                    eff_status = "OUTCOME_UNKNOWN"

                upd_sql = [
                    "updated_at = ?",
                    "task_version = task_version + 1",
                ]
                upd_args: List[Any] = [now]
                if clear_fence:
                    upd_sql.append("modification_pending = 0")
                    if preserve_pending_modification_id:
                        upd_sql.append("pending_modification_id = ?")
                        upd_args.append(modification_request_id)
                    else:
                        upd_sql.append("pending_modification_id = ''")
                if eff_status:
                    upd_sql.extend(["status = ?", "current_state = ?"])
                    upd_args.extend([eff_status, eff_status])
                    if eff_status in TERMINAL_TASK_STATES:
                        upd_sql.append("completed_at = COALESCE(completed_at, ?)")
                        upd_args.append(now)
                if pending_question is not None:
                    upd_sql.append("pending_question = ?")
                    upd_args.append(pending_question)
                if waiting_reason is not None:
                    upd_sql.append("waiting_reason = ?")
                    upd_args.append(waiting_reason)
                if eff_status == "WAITING_FOR_USER":
                    upd_sql.extend(["waiting_since = COALESCE(waiting_since, ?)", "resumable = ?"])
                    upd_args.extend([now, 1 if resumable else 0])

                upd_args.append(parent_task_id)
                conn.execute(f"UPDATE canonical_tasks SET {', '.join(upd_sql)} WHERE task_id = ?", tuple(upd_args))
                if eff_status:
                    conn.execute(
                        "UPDATE tasks SET status = ?, updated_at = ? WHERE task_id = ? AND status NOT IN ('COMPLETED', 'FAILED', 'CANCELLED', 'EXPIRED')",
                        (eff_status, now, parent_task_id),
                    )
                conn.execute(
                    """
                    INSERT INTO task_modification_requests (
                        modification_request_id, task_id, session_id, status,
                        request_json, result_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, '{}', ?, ?, ?)
                    ON CONFLICT(modification_request_id) DO UPDATE SET
                        status = excluded.status,
                        result_json = excluded.result_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        modification_request_id, parent_task_id, str(p_row["session_id"] or ""),
                        status, json.dumps(result_payload or {}, default=str), now, now,
                    ),
                )
                conn.execute(
                    "INSERT INTO task_events (task_id, execution_id, event_type, timestamp, payload) VALUES (?, ?, ?, ?, ?)",
                    (parent_task_id, "", event_type, now, json.dumps(result_payload or {}, default=str)),
                )
                refreshed = conn.execute("SELECT * FROM canonical_tasks WHERE task_id = ? LIMIT 1", (parent_task_id,)).fetchone()
                return CanonicalTaskState.from_dict(dict(refreshed)) if refreshed else None

    def get_modification_request(self, modification_request_id: str) -> Optional[Dict[str, Any]]:
        with self._db_lock:
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT * FROM task_modification_requests WHERE modification_request_id = ? LIMIT 1",
                    (modification_request_id,),
                ).fetchone()
                if not row:
                    return None
                d = dict(row)
                for jf in ("request_json", "result_json"):
                    try:
                        d[jf] = json.loads(d.get(jf) or "{}")
                    except Exception:
                        d[jf] = {}
                return d

    def list_modification_requests(self, task_id: str) -> List[Dict[str, Any]]:
        with self._db_lock:
            with self._conn() as conn:
                rows = conn.execute(
                    "SELECT * FROM task_modification_requests WHERE task_id = ? ORDER BY created_at ASC",
                    (task_id,),
                ).fetchall()
                out = []
                for row in rows:
                    d = dict(row)
                    for jf in ("request_json", "result_json"):
                        try:
                            d[jf] = json.loads(d.get(jf) or "{}")
                        except Exception:
                            d[jf] = {}
                    out.append(d)
                return out

    def claim_dispatch(
        self,
        task_id: str,
        step_id: str,
        attempt_id: str,
        worker_id: str,
        lease_duration: float = 60.0,
        generation: int = 1,
        parent_task_id: Optional[str] = None,
        plan_id: Optional[str] = None,
        plan_version: Optional[Union[str, int]] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Atomically claims execution dispatch for a (task_id, step_id).
        Enforces:
        - Plan eligibility & modification fencing inside BEGIN IMMEDIATE.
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
                    eff_parent = parent_task_id
                    if not eff_parent and ":v" in str(task_id):
                        eff_parent = str(task_id).split(":v", 1)[0]
                    if eff_parent:
                        ok_elig, _ = self._check_plan_eligibility_conn(
                            conn,
                            parent_task_id=eff_parent,
                            plan_id=plan_id,
                            plan_version=plan_version,
                        )
                        if not ok_elig:
                            return None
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

    def get_parent_and_child_execution_attempts(self, parent_task_id: str) -> List[Dict[str, Any]]:
        """Returns all execution attempts for a parent task and all of its versioned child steps."""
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
                        WHERE task_id = ? OR task_id LIKE ?
                        ORDER BY invoked_at_utc ASC, attempt_id ASC
                        """,
                        (parent_task_id, f"{parent_task_id}:%"),
                    )
                    return [dict(r) for r in cur.fetchall()]
            except Exception as e:
                logger.error(f"[TaskStateStore] Failed to get parent/child attempts for {parent_task_id}: {e}")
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


