"""
Deadline Manager and Task Heartbeat Tracker for Sam.
core/deadline_manager.py

Enforces independent timeout and deadline boundaries across the execution lifecycle:
1. Removes the assumption that a single timeout represents an entire task.
2. Tracks progress heartbeats: a task is considered alive if it makes legitimate progress
   (DOM interactions, checkpoints, milestones, tool completions), even if no
   user-visible message was recently generated.
3. Enforces deadline-aware recovery: prevents blind retries when remaining budget is exhausted.
4. Guarantees architectural decoupling:
   Conversation Inactivity != Task Cancellation.
   A task may run autonomously while the conversation session is idle.
"""

from __future__ import annotations

import time
import threading
from typing import Optional, Dict, Any, List, Set, Tuple

from logs.logger import logger
from contracts.task_state import CanonicalTaskState, TaskStateEnum
from contracts.timeouts import (
    TaskExecutionDeadline,
    TaskProgressHeartbeat,
    TaskTimeoutConfig,
    get_default_user_response_timeout,
)

_UNSET = object()


class TaskHeartbeatTracker:
    """
    Thread-safe tracker for task liveness and legitimate execution progress.
    A task is considered alive if it is making legitimate progress even if no user-visible
    conversational response has occurred recently.
    """

    DEFAULT_STALL_THRESHOLD_SECONDS: float = 120.0

    def __init__(self, stall_threshold_seconds: float = DEFAULT_STALL_THRESHOLD_SECONDS) -> None:
        self.stall_threshold_seconds = stall_threshold_seconds
        self._heartbeats: Dict[str, List[TaskProgressHeartbeat]] = {}
        self._lock = threading.Lock()

    def record_heartbeat(
        self,
        task_id: str,
        current_stage: str,
        progress_summary: str = "",
        progress_percent: Optional[float] = None,
        milestone: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> TaskProgressHeartbeat:
        """Records a new execution progress heartbeat for a task."""
        now = time.time()
        hb = TaskProgressHeartbeat(
            task_id=task_id,
            current_stage=current_stage,
            progress_summary=progress_summary,
            progress_percent=progress_percent,
            milestone=milestone,
            timestamp=now,
            details=details or {},
        )
        with self._lock:
            if task_id not in self._heartbeats:
                self._heartbeats[task_id] = []
            self._heartbeats[task_id].append(hb)
            # Bound historical heartbeats per task
            if len(self._heartbeats[task_id]) > 100:
                self._heartbeats[task_id] = self._heartbeats[task_id][-50:]

        logger.debug(
            "[Heartbeat] Task %s stage=%s milestone=%s: %s",
            task_id,
            current_stage,
            milestone or "N/A",
            progress_summary,
        )
        return hb

    def get_last_heartbeat(self, task_id: str) -> Optional[TaskProgressHeartbeat]:
        """Retrieves the most recent heartbeat for a task."""
        with self._lock:
            hbs = self._heartbeats.get(task_id, [])
            return hbs[-1] if hbs else None

    def is_task_alive_and_progressing(
        self,
        task_id: str,
        now: Optional[float] = None,
        stall_threshold: Optional[float] = None,
    ) -> bool:
        """
        Evaluates whether the task has emitted a heartbeat within the stall threshold.
        Legitimate background operations keep the task alive.
        """
        threshold = stall_threshold or self.stall_threshold_seconds
        curr_time = now if now is not None else time.time()
        last_hb = self.get_last_heartbeat(task_id)
        if not last_hb:
            return False
        return (curr_time - last_hb.timestamp) <= threshold

    def clear(self, task_id: Optional[str] = None) -> None:
        with self._lock:
            if task_id:
                self._heartbeats.pop(task_id, None)
            else:
                self._heartbeats.clear()


class DeadlineManager:
    """
    Authoritative manager for overall task deadlines and deadline-aware recovery.
    Prevents blind retries when remaining execution budget is exhausted.
    """

    DEFAULT_MIN_RECOVERY_BUDGET_SECONDS: float = 15.0

    def __init__(
        self,
        heartbeat_tracker: Optional[TaskHeartbeatTracker] = None,
        min_recovery_budget_seconds: float = DEFAULT_MIN_RECOVERY_BUDGET_SECONDS,
    ) -> None:
        self.heartbeat_tracker = heartbeat_tracker or TaskHeartbeatTracker()
        self.min_recovery_budget_seconds = min_recovery_budget_seconds

    def remaining_budget(self, task_state: CanonicalTaskState, now: Optional[float] = None) -> float:
        """Returns remaining seconds before the overall task execution deadline expires."""
        current = now if now is not None else time.time()
        deadline = task_state.task_deadline
        if deadline is None:
            # Fallback to 1 hour from task creation
            deadline = task_state.created_at + 3600.0
        return max(0.0, deadline - current)

    def is_deadline_expired(self, task_state: CanonicalTaskState, now: Optional[float] = None) -> bool:
        """Checks if the overall task execution deadline has passed."""
        return self.remaining_budget(task_state, now) <= 0.0

    def can_attempt_recovery(
        self,
        task_state: CanonicalTaskState,
        estimated_recovery_seconds: Optional[float] = None,
        now: Optional[float] = None,
    ) -> Tuple[bool, str]:
        """
        Enforces deadline-aware recovery:
        Rejects blind retries if the remaining deadline cannot accommodate
        the required recovery time.
        """
        est = estimated_recovery_seconds or self.min_recovery_budget_seconds
        rem = self.remaining_budget(task_state, now)

        if rem <= 0.0:
            return False, f"Task execution deadline expired (0.0s remaining)."
        if rem < est:
            return False, f"Insufficient deadline budget for recovery: {rem:.1f}s remaining, required {est:.1f}s."

        return True, f"Recovery permitted: {rem:.1f}s remaining budget."

    def is_user_response_expired(
        self,
        task_state: CanonicalTaskState,
        timeout_seconds: Any = _UNSET,
        now: Optional[float] = None
    ) -> bool:
        """
        Evaluates whether a WAITING_FOR_USER task has exceeded its user response timeout
        or its overall task execution deadline.
        If timeout_seconds is None (explicitly passed), treats user response waiting as unbounded.
        If timeout_seconds is omitted, defaults to get_default_user_response_timeout().
        """
        if task_state.status != TaskStateEnum.WAITING_FOR_USER.value:
            return False
        curr_time = now if now is not None else time.time()

        # Overall TaskExecutionDeadline check: task deadline always wins if expired
        if task_state.task_deadline is not None and curr_time >= task_state.task_deadline:
            return True

        if timeout_seconds is _UNSET:
            task_timeout = None
            if task_state.variables:
                task_timeout = task_state.variables.get("user_response_timeout_seconds")
            if task_timeout is not None:
                eff_timeout = float(task_timeout)
            else:
                eff_timeout = get_default_user_response_timeout()
        else:
            eff_timeout = timeout_seconds

        if eff_timeout is None:
            return False

        # If waiting_deadline was explicitly recorded, check it directly
        if task_state.variables and "waiting_deadline" in task_state.variables:
            w_deadline = task_state.variables.get("waiting_deadline")
            if w_deadline is not None and curr_time >= float(w_deadline):
                return True

        start_wait = task_state.waiting_since or task_state.updated_at or task_state.created_at
        return (curr_time - start_wait) > eff_timeout

    def check_waiting_lifecycle(
        self,
        task_state: CanonicalTaskState,
        timeout_seconds: Any = _UNSET,
        warn_threshold_seconds: Optional[float] = None,
        now: Optional[float] = None
    ) -> str:
        """
        Returns lifecycle state for a waiting task:
        - "NOT_WAITING": task is not in WAITING_FOR_USER
        - "ACTIVE": within normal waiting window or indefinite policy
        - "WAITING_TOO_LONG": exceeds warning threshold, eligible for reminder
        - "EXPIRED": exceeds configured user response timeout or overall deadline
        """
        if task_state.status != TaskStateEnum.WAITING_FOR_USER.value:
            return "NOT_WAITING"
        curr_time = now if now is not None else time.time()

        # Task deadline check
        if task_state.task_deadline is not None and curr_time >= task_state.task_deadline:
            return "EXPIRED"

        if timeout_seconds is _UNSET:
            task_timeout = None
            if task_state.variables:
                task_timeout = task_state.variables.get("user_response_timeout_seconds")
            if task_timeout is not None:
                eff_timeout = float(task_timeout)
            else:
                eff_timeout = get_default_user_response_timeout()
        else:
            eff_timeout = timeout_seconds

        if task_state.variables and "waiting_deadline" in task_state.variables:
            w_deadline = task_state.variables.get("waiting_deadline")
            if w_deadline is not None and curr_time >= float(w_deadline):
                return "EXPIRED"

        start_wait = task_state.waiting_since or task_state.updated_at or task_state.created_at
        elapsed = curr_time - start_wait

        if eff_timeout is not None and elapsed > eff_timeout:
            return "EXPIRED"
        if warn_threshold_seconds is not None and elapsed > warn_threshold_seconds:
            return "WAITING_TOO_LONG"
        return "ACTIVE"

    def handle_user_response_timeout(
        self,
        task_state: CanonicalTaskState,
        store: Optional[Any] = None,
        reason: str = "User response timeout expired"
    ) -> Tuple[bool, str]:
        """
        Transitions a waiting task to EXPIRED upon timeout and cleans up pending interactions.
        Persists final checkpoint, cleans up resources, and notifies user.
        Preserves conversation session and other tasks intact.
        """
        task_id = task_state.task_id
        if store is None:
            from persistence.task_state_store import get_task_state_store
            store = get_task_state_store()

        logger.info(f"[USER_WAIT] expired task_id={task_id} reason='{reason}'")

        # Clean up in PendingInteractionManager
        try:
            from interaction.pending.pending_interaction import get_pending_interaction_manager
            pim = get_pending_interaction_manager()
            pim.cancel(session_id=task_state.session_id, task_id=task_id, reason=reason)
        except Exception as e:
            logger.debug(f"[DeadlineManager] Notice cleaning pending interaction for {task_id}: {e}")

        # Atomically transition task to EXPIRED
        success, msg, updated_task = store.expire_canonical_task(task_id, reason=reason)

        if success:
            # Persist expiration checkpoint
            try:
                store.add_canonical_task_checkpoint(
                    task_id=task_id,
                    milestone="EXPIRED",
                    summary=f"Task expired: {reason}",
                    metadata={"reason": reason, "timestamp": time.time()}
                )
            except Exception as cp_err:
                logger.debug(f"[DeadlineManager] Checkpoint notice: {cp_err}")

            # Release resource locks if any
            try:
                from execution.resources.resource_manager import ResourceManager
                ResourceManager.get_instance().release_for_task(task_id)
            except Exception:
                pass

            # Emit state change events
            try:
                from events.state import emit_event
                emit_event("TASK_EXPIRED", {
                    "task_id": task_id,
                    "session_id": task_state.session_id,
                    "reason": reason,
                    "status": "EXPIRED"
                })
            except Exception:
                pass

            # Emit user-facing notification
            exp_notification = f"Task '{task_state.goal or task_id}' was cancelled because no response was received."
            try:
                from events.user_stream import emit_user_event
                emit_user_event("SAM_RESPONSE", exp_notification)
            except Exception:
                pass
            try:
                from events.bus import get_event_bus
                get_event_bus().publish("assistant_response", {
                    "role": "sam",
                    "content": exp_notification,
                    "task_id": task_id,
                    "status": "EXPIRED"
                })
            except Exception:
                pass

        return success, msg


# Global singleton instances for system-wide coordination
_GLOBAL_HEARTBEAT_TRACKER = TaskHeartbeatTracker()
_GLOBAL_DEADLINE_MANAGER = DeadlineManager(_GLOBAL_HEARTBEAT_TRACKER)


def get_heartbeat_tracker() -> TaskHeartbeatTracker:
    return _GLOBAL_HEARTBEAT_TRACKER


def get_deadline_manager() -> DeadlineManager:
    return _GLOBAL_DEADLINE_MANAGER


__all__ = [
    "TaskHeartbeatTracker",
    "DeadlineManager",
    "get_heartbeat_tracker",
    "get_deadline_manager",
]
