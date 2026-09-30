"""
Agent Pool & Worker Lifecycle Architecture for Sam (Phase B).

Provides the authoritative worker pool for multi-agent task execution:
- AgentManager / AgentPool manages worker lifecycle (create, assign, wait, release, terminate)
- Agent-01, Agent-02, Agent-03 are autonomous worker instances assigned one task at a time
- MAX_ACTIVE_AGENTS = 3 (configurable)
- MAX_CONCURRENT_LLM_REQUESTS = 2 (configurable, bounded LLM reasoning)
- MAX_DESKTOP_FOCUS = 1 (enforced via DESKTOP_INPUT exclusive resource lock)
- Workers consume resources only while active; return to IDLE upon task completion
- Emits authoritative agent runtime events for correlation and UI observability
"""

from __future__ import annotations

import time
import uuid
import queue
import threading
from typing import Optional, Dict, Any, List, Tuple

from logs.logger import logger
from core.events import emit_event
from core.event_bus import get_event_bus
from core.task_lifecycle import (
    AgentState,
    AgentStatus,
    AgentLifecycleEvent,
    TaskLifecycleEvent,
    MAX_ACTIVE_AGENTS,
    MAX_CONCURRENT_LLM_REQUESTS,
    MAX_DESKTOP_FOCUS,
    make_agent_lifecycle_payload,
    make_lifecycle_payload,
)


def emit_agent_event(
    event: AgentLifecycleEvent,
    agent_id: str,
    *,
    request_id: Optional[str] = None,
    session_id: Optional[str] = None,
    goal_id: Optional[str] = None,
    task_id: Optional[str] = None,
    state: Optional[str] = None,
    action: Optional[str] = None,
    resource: Optional[str] = None,
    llm: Optional[str] = None,
    attempt: int = 1,
    duration_ms: Optional[float] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    """Dispatches standardized Agent lifecycle events to EventBus and UI state streams."""
    payload = make_agent_lifecycle_payload(
        event,
        agent_id=agent_id,
        request_id=request_id,
        session_id=session_id,
        goal_id=goal_id,
        task_id=task_id,
        state=state,
        action=action,
        resource=resource,
        llm=llm,
        attempt=attempt,
        duration_ms=duration_ms,
        extra=extra,
    )
    # Log event
    logger.debug(
        f"[AGENT_EVENT] {event.value} agent_id={agent_id} state={state or ''} "
        f"task_id={task_id or ''} resource={resource or ''} llm={llm or ''}"
    )

    # Publish to central EventBus
    try:
        bus = get_event_bus()
        bus.publish("agent_event", payload)
        bus.publish(f"agent:{agent_id}", payload)
        bus.publish(f"agent_state:{agent_id}", payload)
    except Exception:
        pass

    # Publish AGENT_STATE event for UI controllers
    ui_payload = {
        "agent_id": agent_id,
        "role": agent_id,
        "state": state or "IDLE",
        "status": state or "IDLE",
        "task": task_id or "None",
        "task_id": task_id or "",
        "action": action or "None",
        "resource": resource or "None",
        "llm": llm or "NONE",
        "duration_ms": duration_ms or 0.0,
        "timestamp": time.time(),
        "request_id": request_id or "",
    }
    emit_event("AGENT_STATE", ui_payload)


class AgentWorker:
    """
    Autonomous worker instance in the Agent Pool.
    Assigned exactly one task at a time and executes through the logical pipeline roles:
      ASSIGNED -> inspect TaskContext -> REASONING -> READY_TO_EXECUTE ->
      acquire resources (WAITING_FOR_RESOURCE) -> EXECUTING -> VERIFYING ->
      release resources -> COMPLETED / FAILED / CANCELLED -> IDLE.
    """

    def __init__(self, agent_id: str):
        self.agent_id: str = agent_id
        self.state: AgentState = AgentState.IDLE
        self.current_task: Optional[Any] = None  # Task reference
        self.current_task_id: Optional[str] = None
        self.current_action: Optional[str] = None
        self.current_resource: Optional[str] = None
        self.held_resources: List[Tuple[str, Any]] = []
        self.llm_in_use: Optional[str] = None
        self.created_at: float = time.time()
        self.assigned_at: Optional[float] = None
        self.started_at: Optional[float] = None
        self.completed_at: Optional[float] = None
        self.last_progress_at: Optional[float] = None
        self.attempt_count: int = 0
        self.cancellation_token: threading.Event = threading.Event()
        self._lock = threading.RLock()
        self._execution_thread: Optional[threading.Thread] = None

        emit_agent_event(
            AgentLifecycleEvent.AGENT_CREATED,
            agent_id=self.agent_id,
            state=AgentState.IDLE.value,
        )

    def is_idle(self) -> bool:
        """Returns True if the worker is available to accept a new task."""
        with self._lock:
            return self.state == AgentState.IDLE and self.current_task is None

    def is_active(self) -> bool:
        """Returns True if the worker is currently assigned or executing a task."""
        with self._lock:
            return self.state not in (AgentState.IDLE, AgentState.COMPLETED, AgentState.FAILED, AgentState.CANCELLED)

    def assign_task(self, task: Any) -> None:
        """Explicitly claims a task and synchronizes worker and task ownership metadata."""
        with self._lock:
            self.current_task = task
            self.current_task_id = task.task_id
            self.state = AgentState.ASSIGNED
            self.assigned_at = time.time()
            self.last_progress_at = time.time()
            self.cancellation_token.clear()
            self.held_resources.clear()
            self.llm_in_use = None
            self.current_action = None
            self.current_resource = None

            # Explicit task claim: record agent_id and owner on task
            task.agent_id = self.agent_id
            task.owner = self.agent_id
            task.assigned_at = self.assigned_at
            task.last_progress_at = self.last_progress_at
            if hasattr(task, "status"):
                from core.task_scheduler import TaskStatus
                task.status = TaskStatus.ASSIGNED

            logger.info(f"[{self.agent_id}] Assigned task_id={task.task_id} command='{task.command}'")
            emit_agent_event(
                AgentLifecycleEvent.AGENT_ASSIGNED,
                agent_id=self.agent_id,
                request_id=task.request_id,
                session_id=getattr(task, "session_id", "default_session"),
                goal_id=getattr(task, "goal_id", None),
                task_id=task.task_id,
                state=self.state.value,
                attempt=getattr(task, "attempt_count", 1),
            )
            emit_agent_event(
                AgentLifecycleEvent.AGENT_STATE_CHANGED,
                agent_id=self.agent_id,
                request_id=task.request_id,
                session_id=getattr(task, "session_id", "default_session"),
                goal_id=getattr(task, "goal_id", None),
                task_id=task.task_id,
                state=self.state.value,
            )

    def execute_assigned_task(self, scheduler: Any, pool: "AgentPool") -> None:
        """Executes the assigned task on the current thread through the standard lifecycle."""
        task = self.current_task
        if not task:
            logger.warning(f"[{self.agent_id}] execute_assigned_task called but no task assigned.")
            return

        from core.request_context import task_scope
        from core.task_scheduler import TaskStatus

        with task_scope(
            request_id=task.request_id,
            task_id=task.task_id,
            is_foreground=True,
            source=task.source or "VOICE",
            trigger="USER_COMMAND",
            user_initiated=True,
            reason=f"agent_worker_{self.agent_id}"
        ):
            try:
                # 1. Inspect TaskContext & Reasoning Phase
                # Check if this task requires LLM reasoning (non-deterministic / complex classification)
                requires_llm = (task.classification == "COMPLEX" or (
                    task.classification == "CHAT" and not task.metadata.get("deterministic_response")
                ))

                llm_slot_acquired = False
                if requires_llm:
                    with self._lock:
                        self.state = AgentState.REASONING
                        self.started_at = time.time()
                        self.last_progress_at = time.time()
                        task.started_at = self.started_at
                        task.status = TaskStatus.EXECUTING

                    emit_agent_event(
                        AgentLifecycleEvent.AGENT_REASONING_STARTED,
                        agent_id=self.agent_id,
                        request_id=task.request_id,
                        session_id=getattr(task, "session_id", "default_session"),
                        goal_id=getattr(task, "goal_id", None),
                        task_id=task.task_id,
                        state=self.state.value,
                    )

                    with self._lock:
                        self.state = AgentState.WAITING_FOR_LLM_RESOURCE
                        self.current_resource = "LLM"
                    emit_agent_event(
                        AgentLifecycleEvent.AGENT_WAITING_FOR_RESOURCE,
                        agent_id=self.agent_id,
                        request_id=task.request_id,
                        task_id=task.task_id,
                        state=self.state.value,
                        resource="LLM",
                    )
                    # Acquire bounded LLM concurrency slot
                    pool.acquire_llm_slot()
                    llm_slot_acquired = True
                    with self._lock:
                        self.state = AgentState.REASONING
                        self.llm_in_use = "Gemini"

                    # Reasoning complete
                    emit_agent_event(
                        AgentLifecycleEvent.AGENT_REASONING_COMPLETED,
                        agent_id=self.agent_id,
                        request_id=task.request_id,
                        session_id=getattr(task, "session_id", "default_session"),
                        goal_id=getattr(task, "goal_id", None),
                        task_id=task.task_id,
                        state=self.state.value,
                        llm=self.llm_in_use,
                    )
                else:
                    # Deterministic tasks directly proceed without fake REASONING state
                    with self._lock:
                        self.started_at = time.time()
                        self.last_progress_at = time.time()
                        task.started_at = self.started_at
                        task.status = TaskStatus.EXECUTING

                if self.cancellation_token.is_set() or task.cancellation_token.is_set():
                    self._handle_cancellation(task)
                    return

                # 2. Ready to Execute & Resource Acquisition
                with self._lock:
                    self.state = AgentState.READY_TO_EXECUTE
                
                # Identify required resources
                required_res = list(task.required_resources or [])
                locks_to_acquire = []
                for res in required_res:
                    lock = scheduler.get_resource_lock(res)
                    locks_to_acquire.append((res, lock))

                # Acquire resource locks
                for res_name, rlock in locks_to_acquire:
                    if self.cancellation_token.is_set() or task.cancellation_token.is_set():
                        self._handle_cancellation(task)
                        return

                    with self._lock:
                        self.state = AgentState.WAITING_FOR_RESOURCE
                        self.current_resource = res_name

                    t_lock_0 = time.time()
                    emit_agent_event(
                        AgentLifecycleEvent.AGENT_WAITING_FOR_RESOURCE,
                        agent_id=self.agent_id,
                        request_id=task.request_id,
                        task_id=task.task_id,
                        state=self.state.value,
                        resource=res_name,
                    )
                    emit_event("RESOURCE_REQUESTED", {
                        "task_id": task.task_id,
                        "agent_id": self.agent_id,
                        "resource": res_name,
                        "request_id": task.request_id,
                    })

                    rlock.acquire()
                    with self._lock:
                        self.held_resources.append((res_name, rlock))

                    lock_wait_ms = (time.time() - t_lock_0) * 1000
                    if lock_wait_ms > 10:
                        emit_event("RESOURCE_WAITING", {
                            "task_id": task.task_id,
                            "agent_id": self.agent_id,
                            "resource": res_name,
                            "wait_ms": lock_wait_ms,
                            "request_id": task.request_id,
                        })
                    emit_event("RESOURCE_GRANTED", {
                        "task_id": task.task_id,
                        "agent_id": self.agent_id,
                        "resource": res_name,
                        "wait_ms": lock_wait_ms,
                        "request_id": task.request_id,
                    })

                if self.cancellation_token.is_set() or task.cancellation_token.is_set():
                    self._handle_cancellation(task)
                    return

                # 3. Execution Phase
                with self._lock:
                    self.state = AgentState.EXECUTING
                    self.last_progress_at = time.time()
                    self.current_action = task.intent or "action_dispatch"

                emit_agent_event(
                    AgentLifecycleEvent.AGENT_EXECUTION_STARTED,
                    agent_id=self.agent_id,
                    request_id=task.request_id,
                    session_id=getattr(task, "session_id", "default_session"),
                    goal_id=getattr(task, "goal_id", None),
                    task_id=task.task_id,
                    state=self.state.value,
                    action=self.current_action,
                )
                emit_agent_event(
                    AgentLifecycleEvent.AGENT_ACTION_STARTED,
                    agent_id=self.agent_id,
                    request_id=task.request_id,
                    task_id=task.task_id,
                    action=self.current_action,
                    state=self.state.value,
                )

                # Dispatch execution to scheduler handler (Action / Chat / Complex)
                scheduler._dispatch_task_execution(task)

                emit_agent_event(
                    AgentLifecycleEvent.AGENT_ACTION_COMPLETED,
                    agent_id=self.agent_id,
                    request_id=task.request_id,
                    task_id=task.task_id,
                    action=self.current_action,
                    state=self.state.value,
                )

                # 4. Verification Phase
                with self._lock:
                    self.state = AgentState.VERIFYING
                    self.last_progress_at = time.time()

                emit_agent_event(
                    AgentLifecycleEvent.AGENT_VERIFICATION_STARTED,
                    agent_id=self.agent_id,
                    request_id=task.request_id,
                    task_id=task.task_id,
                    state=self.state.value,
                )

                # Check task result verification
                is_success = (task.status in (TaskStatus.COMPLETED, TaskStatus.WAITING_FOR_CONFIRMATION))
                emit_agent_event(
                    AgentLifecycleEvent.AGENT_VERIFICATION_COMPLETED,
                    agent_id=self.agent_id,
                    request_id=task.request_id,
                    task_id=task.task_id,
                    state=self.state.value,
                    extra={"verified": is_success},
                )

                # 5. Terminal Completion
                if task.status == TaskStatus.WAITING_FOR_CONFIRMATION:
                    with self._lock:
                        self.state = AgentState.WAITING_FOR_USER
                    emit_agent_event(
                        AgentLifecycleEvent.AGENT_STATE_CHANGED,
                        agent_id=self.agent_id,
                        request_id=task.request_id,
                        task_id=task.task_id,
                        state=self.state.value,
                    )
                elif task.status == TaskStatus.COMPLETED:
                    with self._lock:
                        self.state = AgentState.COMPLETED
                        self.completed_at = time.time()
                    duration_ms = (self.completed_at - (self.started_at or self.assigned_at or self.completed_at)) * 1000
                    emit_agent_event(
                        AgentLifecycleEvent.AGENT_COMPLETED,
                        agent_id=self.agent_id,
                        request_id=task.request_id,
                        task_id=task.task_id,
                        state=self.state.value,
                        duration_ms=duration_ms,
                    )
                elif task.status == TaskStatus.CANCELLED:
                    self._handle_cancellation(task)
                else:
                    with self._lock:
                        self.state = AgentState.FAILED
                        self.completed_at = time.time()
                    duration_ms = (self.completed_at - (self.started_at or self.assigned_at or self.completed_at)) * 1000
                    emit_agent_event(
                        AgentLifecycleEvent.AGENT_FAILED,
                        agent_id=self.agent_id,
                        request_id=task.request_id,
                        task_id=task.task_id,
                        state=self.state.value,
                        duration_ms=duration_ms,
                        extra={"error": task.error or "Task execution failed"},
                    )

            except Exception as exc:
                logger.error(f"[{self.agent_id}] Unhandled error executing task_id={task.task_id}: {exc}", exc_info=True)
                task.status = TaskStatus.FAILED
                task.error = str(exc)
                with self._lock:
                    self.state = AgentState.FAILED
                    self.completed_at = time.time()
                emit_agent_event(
                    AgentLifecycleEvent.AGENT_FAILED,
                    agent_id=self.agent_id,
                    request_id=task.request_id,
                    task_id=task.task_id,
                    state=self.state.value,
                    extra={"error": str(exc)},
                )

            finally:
                # Release LLM slot if held
                if requires_llm and llm_slot_acquired:
                    pool.release_llm_slot()
                    self.llm_in_use = None

                # Release all acquired resource locks in reverse order
                with self._lock:
                    held = list(self.held_resources)
                    self.held_resources.clear()

                for res_name, rlock in reversed(held):
                    try:
                        rlock.release()
                        logger.debug(f"[{self.agent_id}] Released resource='{res_name}' for task_id={task.task_id}")
                        emit_event("RESOURCE_RELEASED", {
                            "task_id": task.task_id,
                            "agent_id": self.agent_id,
                            "resource": res_name,
                            "request_id": task.request_id,
                        })
                    except Exception as rel_err:
                        logger.warning(f"[{self.agent_id}] Error releasing lock {res_name}: {rel_err}")

                # Reset worker state to IDLE and release
                with self._lock:
                    finished_task_id = self.current_task_id
                    self.current_task = None
                    self.current_task_id = None
                    self.current_action = None
                    self.current_resource = None
                    self.state = AgentState.IDLE
                    self.last_progress_at = time.time()

                emit_agent_event(
                    AgentLifecycleEvent.AGENT_RELEASED,
                    agent_id=self.agent_id,
                    request_id=task.request_id,
                    task_id=finished_task_id,
                    state=AgentState.IDLE.value,
                )

                # Notify pool that worker is now idle and can pick up queued tasks
                pool.on_worker_available(self, scheduler)

    def _handle_cancellation(self, task: Any) -> None:
        """Handles task cancellation cleanly."""
        from core.task_scheduler import TaskStatus
        task.status = TaskStatus.CANCELLED
        with self._lock:
            self.state = AgentState.CANCELLED
            self.completed_at = time.time()
        emit_agent_event(
            AgentLifecycleEvent.AGENT_CANCELLED,
            agent_id=self.agent_id,
            request_id=task.request_id,
            task_id=task.task_id,
            state=self.state.value,
        )

    def cancel(self, reason: str = "Cancelled") -> None:
        """Signals cancellation to the currently executing worker."""
        with self._lock:
            self.cancellation_token.set()
            if self.current_task:
                self.current_task.cancellation_token.set()
                from core.task_scheduler import TaskStatus
                if self.current_task.status not in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED):
                    self.current_task.status = TaskStatus.CANCELLED
                    self.current_task.error = reason
            self.state = AgentState.CANCELLED

        emit_agent_event(
            AgentLifecycleEvent.AGENT_CANCELLED,
            agent_id=self.agent_id,
            request_id=getattr(self.current_task, "request_id", None) if self.current_task else None,
            task_id=self.current_task_id,
            state=AgentState.CANCELLED.value,
            extra={"reason": reason},
        )

    def to_dict(self) -> Dict[str, Any]:
        """Returns structured worker status dictionary for UI and observability."""
        with self._lock:
            now = time.time()
            dur = (now - self.started_at) if self.started_at and self.is_active() else 0.0
            held_names = [r[0] for r in self.held_resources]
            return {
                "agent_id": self.agent_id,
                "state": self.state.value if hasattr(self.state, "value") else str(self.state),
                "is_active": self.is_active(),
                "is_idle": self.is_idle(),
                "current_task_id": self.current_task_id,
                "current_command": getattr(self.current_task, "command", "") if self.current_task else "",
                "current_action": self.current_action or "None",
                "current_resource": self.current_resource or (held_names[0] if held_names else "None"),
                "held_resources": held_names,
                "llm_in_use": self.llm_in_use or "NONE",
                "duration_s": round(dur, 2),
                "assigned_at": self.assigned_at,
                "started_at": self.started_at,
                "completed_at": self.completed_at,
                "last_progress_at": self.last_progress_at,
            }


class AgentPool:
    """
    Authoritative Manager for the pool of task workers.
    Coordinates worker allocation, bounded LLM reasoning concurrency,
    and dependency-aware queued task dispatch.
    """

    def __init__(
        self,
        max_active_agents: int = MAX_ACTIVE_AGENTS,
        max_concurrent_llm_requests: int = MAX_CONCURRENT_LLM_REQUESTS,
    ):
        self.max_active_agents: int = max_active_agents
        self.max_concurrent_llm_requests: int = max_concurrent_llm_requests
        self._agents: Dict[str, AgentWorker] = {}
        self._pool_lock = threading.RLock()
        self._llm_semaphore = threading.BoundedSemaphore(max_concurrent_llm_requests)
        self._active_llm_count = 0
        self._llm_lock = threading.Lock()

        logger.info(
            f"[AgentPool] Initialized with MAX_ACTIVE_AGENTS={self.max_active_agents}, "
            f"MAX_CONCURRENT_LLM_REQUESTS={self.max_concurrent_llm_requests}."
        )

    def get_agent(self, agent_id: str) -> Optional[AgentWorker]:
        """Returns the AgentWorker instance with the specified agent_id, if present."""
        with self._pool_lock:
            return self._agents.get(agent_id)

    def get_all_agents(self) -> List[AgentWorker]:
        """Returns all managed AgentWorker instances."""
        with self._pool_lock:
            return list(self._agents.values())

    def get_active_agents(self) -> List[AgentWorker]:
        """Returns all currently active (non-idle) AgentWorker instances."""
        with self._pool_lock:
            return [w for w in self._agents.values() if w.is_active()]

    def get_active_agent_count(self) -> int:
        """Returns the number of active workers."""
        with self._pool_lock:
            return len(self.get_active_agents())

    def acquire_idle_worker(self) -> Optional[AgentWorker]:
        """
        Finds an available IDLE worker or creates a new worker up to max_active_agents.
        Returns None if all workers are currently busy.
        """
        with self._pool_lock:
            # 1. Look for existing IDLE worker
            for agent in self._agents.values():
                if agent.is_idle():
                    return agent

            # 2. If under max_active_agents, create a new worker instance
            if len(self._agents) < self.max_active_agents:
                worker_idx = len(self._agents) + 1
                agent_id = f"Agent-{worker_idx:02d}"
                worker = AgentWorker(agent_id=agent_id)
                self._agents[agent_id] = worker
                logger.info(f"[AgentPool] Created worker {agent_id} (active: {self.get_active_agent_count()}/{self.max_active_agents})")
                return worker

            # 3. Pool is saturated
            return None

    def acquire_llm_slot(self, timeout: Optional[float] = None) -> bool:
        """Acquires a concurrency slot for LLM reasoning."""
        acquired = self._llm_semaphore.acquire(blocking=True, timeout=timeout)
        if acquired:
            with self._llm_lock:
                self._active_llm_count += 1
        return acquired

    def release_llm_slot(self) -> None:
        """Releases an LLM reasoning concurrency slot."""
        with self._llm_lock:
            if self._active_llm_count > 0:
                self._active_llm_count -= 1
        try:
            self._llm_semaphore.release()
        except ValueError:
            pass

    def assign_and_dispatch(self, task: Any, scheduler: Any) -> Optional[AgentWorker]:
        """
        Attempts to acquire an idle worker and immediately dispatch task execution.
        Returns the assigned AgentWorker if dispatched, or None if queued due to capacity.
        """
        with self._pool_lock:
            worker = self.acquire_idle_worker()
            if worker is None:
                logger.debug(
                    f"[AgentPool] Pool saturated ({self.get_active_agent_count()}/{self.max_active_agents}). "
                    f"Task task_id={task.task_id} remains QUEUED."
                )
                return None

            # Claim and assign task
            worker.assign_task(task)

            # Spawn execution thread for this worker
            t = threading.Thread(
                target=worker.execute_assigned_task,
                args=(scheduler, self),
                daemon=True,
                name=f"WorkerThread-{worker.agent_id}-{task.task_id[:8]}"
            )
            worker._execution_thread = t
            t.start()
            return worker

    def on_worker_available(self, worker: AgentWorker, scheduler: Any) -> None:
        """
        Callback invoked when a worker transitions back to IDLE.
        Immediately checks the scheduler for eligible queued tasks and dispatches.
        """
        if hasattr(scheduler, "dispatch_next_queued_task"):
            scheduler.dispatch_next_queued_task()

    def cancel_task(self, task_id: str, reason: str = "Cancelled") -> bool:
        """Cancels a task if currently assigned to any worker."""
        with self._pool_lock:
            for worker in self._agents.values():
                if worker.current_task_id == task_id:
                    worker.cancel(reason=reason)
                    return True
        return False

    def cancel_all(self, reason: str = "Cancel all") -> None:
        """Cancels all active workers."""
        with self._pool_lock:
            for worker in self._agents.values():
                if worker.is_active():
                    worker.cancel(reason=reason)

    def get_pool_status(self) -> Dict[str, Any]:
        """Returns structured pool status for UI and observability."""
        with self._pool_lock:
            agents_info = [w.to_dict() for w in self._agents.values()]
            active_count = len([w for w in self._agents.values() if w.is_active()])
            return {
                "max_active_agents": self.max_active_agents,
                "active_agents_count": active_count,
                "idle_agents_count": self.max_active_agents - active_count,
                "max_concurrent_llm_requests": self.max_concurrent_llm_requests,
                "active_llm_requests": self._active_llm_count,
                "agents": agents_info,
            }


# Global singleton AgentPool
_agent_pool_instance: Optional[AgentPool] = None
_agent_pool_lock = threading.Lock()


def get_agent_pool() -> AgentPool:
    """Returns the global singleton AgentPool instance."""
    global _agent_pool_instance
    if _agent_pool_instance is None:
        with _agent_pool_lock:
            if _agent_pool_instance is None:
                _agent_pool_instance = AgentPool()
    return _agent_pool_instance


def reset_agent_pool() -> None:
    """Resets the singleton AgentPool (for test isolation)."""
    global _agent_pool_instance
    with _agent_pool_lock:
        if _agent_pool_instance:
            _agent_pool_instance.cancel_all()
        _agent_pool_instance = None


# Alias AgentManager to AgentPool for compatibility
get_agent_manager = get_agent_pool
AgentManager = AgentPool
