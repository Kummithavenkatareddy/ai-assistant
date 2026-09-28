"""
Resource-Aware Concurrent Task Scheduler for Sam.

Coordinates asynchronous execution of user actions, chat responses, and system tasks.
Independent tasks execute concurrently across worker threads, while tasks targeting
conflicting shared resources (e.g., physical mouse/keyboard or active window) serialize
cleanly via granular resource locks.
"""

import time
import uuid
import queue
import threading
from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List, Callable

from logs.logger import logger
from core.events import emit_event
from core.fast_router import fast_classify_intent


class TaskPriority(int, Enum):
    USER_INPUT = 10
    USER_ACTION = 20
    CHAT_GENERATION = 30
    SYSTEM_TASK = 40
    PROACTIVE = 50
    MEMORY = 60


class TaskStatus(str, Enum):
    RECEIVED = "RECEIVED"
    QUEUED = "QUEUED"
    CLASSIFIED = "CLASSIFIED"
    PLANNING = "PLANNING"
    WAITING_FOR_CONFIRMATION = "WAITING_FOR_CONFIRMATION"
    WAITING_FOR_DEPENDENCY = "WAITING_FOR_DEPENDENCY"
    READY = "READY"
    ASSIGNED = "ASSIGNED"   # task has been claimed by an execution worker
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    AMBIGUOUS = "AMBIGUOUS"
    TIMEOUT = "TIMEOUT"


@dataclass
class Task:
    """Individual executable unit of work with explicit ownership and lifecycle tracking."""
    task_id: str = field(default_factory=lambda: f"task_{uuid.uuid4().hex[:8]}")
    request_id: str = field(default_factory=lambda: f"req_{uuid.uuid4().hex[:8]}")
    source: str = "TEXT"  # VOICE | TEXT | SYSTEM | PROACTIVE
    command: str = ""
    intent: str = "UNKNOWN"
    classification: str = "ACTION"  # ACTION | CHAT | COMPLEX
    priority: TaskPriority = TaskPriority.USER_ACTION
    status: TaskStatus = TaskStatus.RECEIVED
    created_at: float = field(default_factory=time.time)
    assigned_at: Optional[float] = None
    started_at: Optional[float] = None
    completed_at: Optional[float] = None
    last_progress_at: Optional[float] = None
    cancellation_token: threading.Event = field(default_factory=threading.Event)
    required_resources: List[str] = field(default_factory=list)
    permission_level: str = "AUTO"
    plan: List[Dict[str, Any]] = field(default_factory=list)
    dependencies: List[str] = field(default_factory=list)  # list of prerequisite task_ids
    result: Any = None
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    # Phase B: explicit ownership fields
    agent_id: Optional[str] = None       # Agent-01, Agent-02, Agent-03 that claimed this task
    owner: Optional[str] = None          # worker instance / goal_id that claimed this task
    goal_id: Optional[str] = None        # goal_id of the Goal that is executing this task
    session_id: str = "default_session"
    attempt_count: int = 0               # number of execution attempts (0 = not yet started)
    current_action: Optional[str] = None # the specific action step currently executing
    blocked_reason: Optional[str] = None # reason if waiting on dependency or resource

    @property
    def depends_on(self) -> List[str]:
        return self.dependencies

    @depends_on.setter
    def depends_on(self, val: List[str]) -> None:
        self.dependencies = val or []

    def __lt__(self, other: "Task") -> bool:
        if self.priority != other.priority:
            return self.priority.value < other.priority.value
        return self.created_at < other.created_at

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "request_id": self.request_id,
            "source": self.source,
            "command": self.command,
            "intent": self.intent,
            "classification": self.classification,
            "priority": self.priority.name,
            "status": self.status.value if isinstance(self.status, TaskStatus) else str(self.status),
            "created_at": self.created_at,
            "assigned_at": self.assigned_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "last_progress_at": self.last_progress_at,
            "required_resources": self.required_resources,
            "dependencies": self.dependencies,
            "error": self.error,
            "agent_id": self.agent_id,
            "owner": self.owner or self.agent_id,
            "goal_id": self.goal_id,
            "session_id": self.session_id,
            "attempt_count": self.attempt_count,
            "current_action": self.current_action,
            "blocked_reason": self.blocked_reason,
        }


class AuthoritativeResourceLock:
    """
    Authoritative resource lock that supports the standard threading.Lock interface
    with context-aware reentrancy across task workers and goal executors.
    """
    def __init__(self, resource_name: str):
        self.resource_name = resource_name
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._current_owner: Optional[str] = None
        self._acquire_count = 0

    def acquire(self, blocking: bool = True, timeout: float = -1.0) -> bool:
        from core.request_context import get_task_id, get_request_id
        owner = get_task_id() or get_request_id()
        with self._state_lock:
            if owner and self._current_owner == owner:
                self._acquire_count += 1
                return True

        acquired = self._lock.acquire(blocking=blocking, timeout=timeout if timeout >= 0 else -1)
        if acquired:
            with self._state_lock:
                self._current_owner = owner
                self._acquire_count = 1
        return acquired

    def release(self) -> None:
        from core.request_context import get_task_id, get_request_id
        owner = get_task_id() or get_request_id()
        with self._state_lock:
            if owner and self._current_owner == owner and self._acquire_count > 1:
                self._acquire_count -= 1
                return
            self._acquire_count = 0
            self._current_owner = None

        try:
            self._lock.release()
        except RuntimeError:
            pass

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.release()

    def locked(self) -> bool:
        return self._lock.locked()


class TaskScheduler:
    """
    Asynchronous, multi-worker scheduler managing concurrent execution
    and resource locking through the Agent Pool.
    """

    def __init__(self, num_workers: int = 4):
        self._task_queue = queue.PriorityQueue()
        self._tasks: Dict[str, Task] = {}
        self._requests_to_tasks: Dict[str, str] = {}
        self._tasks_lock = threading.RLock()

        # Named authoritative resource locks
        self._resource_locks: Dict[str, AuthoritativeResourceLock] = {
            "DESKTOP_INPUT": AuthoritativeResourceLock("DESKTOP_INPUT"),
            "CHROME_WINDOW": AuthoritativeResourceLock("CHROME_WINDOW"),
            "WHATSAPP": AuthoritativeResourceLock("WHATSAPP"),
            "SPOTIFY": AuthoritativeResourceLock("SPOTIFY"),
            "BROWSER": AuthoritativeResourceLock("BROWSER"),
            "VISION": AuthoritativeResourceLock("VISION"),
            "MEMORY": AuthoritativeResourceLock("MEMORY"),
            "NETWORK": AuthoritativeResourceLock("NETWORK"),
            "TTS": AuthoritativeResourceLock("TTS"),
            "CPU": AuthoritativeResourceLock("CPU"),
            "LLM": AuthoritativeResourceLock("LLM"),
            "AI_REASONING": AuthoritativeResourceLock("AI_REASONING")
        }
        self._resource_admin_lock = threading.Lock()

        # Agent Pool integration
        from core.agent_pool import get_agent_pool
        self._agent_pool = get_agent_pool()

        self._running = True
        self._workers: List[threading.Thread] = []
        self._num_workers = num_workers

        for i in range(num_workers):
            t = threading.Thread(
                target=self._worker_loop,
                daemon=True,
                name=f"TaskSchedulerWorker-{i+1}"
            )
            t.start()
            self._workers.append(t)

        logger.info(f"[TaskScheduler] Initialized with AgentPool integration and {num_workers} scheduler threads.")

    def get_resource_lock(self, resource_name: str) -> AuthoritativeResourceLock:
        """Retrieves or dynamically creates a named authoritative resource lock."""
        norm_name = resource_name.upper().strip()
        with self._resource_admin_lock:
            if norm_name not in self._resource_locks:
                self._resource_locks[norm_name] = AuthoritativeResourceLock(norm_name)
            return self._resource_locks[norm_name]

    def is_task_runnable(self, task: Task) -> bool:
        """
        Determines whether a task's dependencies have completed successfully.
        If a prerequisite task has failed, cascades failure to this task.
        """
        if task.status not in (TaskStatus.QUEUED, TaskStatus.WAITING_FOR_DEPENDENCY, TaskStatus.READY, TaskStatus.RECEIVED):
            return False

        if not task.dependencies:
            return True

        with self._tasks_lock:
            for dep_id in task.dependencies:
                dep_task = self._tasks.get(dep_id)
                if dep_task is None:
                    # Prerequisite not registered yet
                    task.status = TaskStatus.WAITING_FOR_DEPENDENCY
                    task.blocked_reason = f"Waiting for prerequisite {dep_id}"
                    return False

                if dep_task.status in (TaskStatus.FAILED, TaskStatus.CANCELLED):
                    task.status = TaskStatus.FAILED
                    task.error = f"Prerequisite task '{dep_id}' {dep_task.status.value.lower()}"
                    task.completed_at = time.time()
                    task.blocked_reason = task.error
                    logger.warning(f"[TaskScheduler] Task {task.task_id} blocked and failed: {task.error}")
                    emit_event("TASK_FAILED", task.to_dict())
                    return False

                if dep_task.status != TaskStatus.COMPLETED:
                    task.status = TaskStatus.WAITING_FOR_DEPENDENCY
                    task.blocked_reason = f"Waiting for prerequisite {dep_id} (status={dep_task.status.value})"
                    return False

        task.blocked_reason = None
        return True

    def dispatch_next_queued_task(self) -> Optional[Any]:
        """
        Scans registered tasks for the next eligible runnable task and dispatches
        to an idle worker in the AgentPool.
        """
        with self._tasks_lock:
            # Sort tasks by priority and creation time
            candidate_tasks = sorted(
                [
                    t for t in self._tasks.values()
                    if t.status in (TaskStatus.QUEUED, TaskStatus.WAITING_FOR_DEPENDENCY, TaskStatus.READY, TaskStatus.RECEIVED)
                    and not t.cancellation_token.is_set()
                ],
                key=lambda t: (t.priority.value, t.created_at)
            )

            for task in candidate_tasks:
                if self.is_task_runnable(task):
                    assigned_worker = self._agent_pool.assign_and_dispatch(task, self)
                    if assigned_worker is not None:
                        logger.debug(
                            f"[TaskScheduler] Dispatched task_id={task.task_id} to worker {assigned_worker.agent_id}"
                        )
                        return assigned_worker

        return None

    def create_task(
        self,
        command: str,
        source: str = "TEXT",
        request_id: Optional[str] = None,
        priority: Optional[TaskPriority] = None,
        metadata: Optional[Dict[str, Any]] = None,
        dependencies: Optional[List[str]] = None,
        depends_on: Optional[List[str]] = None,
        # Pre-classified values from Orchestrator (avoids redundant re-classification)
        pre_classified_intent: Optional[str] = None,
        pre_classified_plan: Optional[List[Dict[str, Any]]] = None,
        pre_classified_resources: Optional[List[str]] = None,
        pre_classified_classification: Optional[str] = None,
    ) -> Task:
        """
        Creates, classifies, registers, and enqueues a new task immediately.
        Returns the Task object without waiting for execution.
        """
        req_id = request_id or f"req_{uuid.uuid4().hex[:8]}"
        task_id = f"task_{uuid.uuid4().hex[:8]}"

        # Accept pre-classified values from Orchestrator if provided.
        if pre_classified_intent is not None:
            classification = pre_classified_classification or "ACTION"
            intent_type = pre_classified_intent
            req_resources = pre_classified_resources or []
            plan = pre_classified_plan or []
            class_dur_ms = 0.0
        else:
            # Fast classification fallback
            t_class_0 = time.time()
            fast_res = fast_classify_intent(command)
            class_dur_ms = (time.time() - t_class_0) * 1000
            classification = fast_res.get("classification", "ACTION")
            intent_type = fast_res.get("intent_type", "unknown")
            req_resources = fast_res.get("required_resources", [])
            plan = fast_res.get("plan", [])

        if priority is None:
            if classification == "CHAT":
                priority = TaskPriority.CHAT_GENERATION
            else:
                priority = TaskPriority.USER_ACTION

        deps = list(dependencies or depends_on or [])
        meta = dict(metadata or {})
        initial_status = TaskStatus.WAITING_FOR_DEPENDENCY if deps else TaskStatus.QUEUED

        task = Task(
            task_id=task_id,
            request_id=req_id,
            source=source.upper(),
            command=command,
            intent=intent_type,
            classification=classification,
            priority=priority,
            status=initial_status,
            required_resources=req_resources,
            plan=plan,
            dependencies=deps,
            metadata=meta,
            session_id=meta.get("session_id", "default_session"),
        )

        from core.latency_instrumentation import mark
        if task.metadata.get("latency_voice_capture_end") is not None:
            mark(req_id, "VOICE_CAPTURE_END", task.metadata["latency_voice_capture_end"])
        if task.metadata.get("latency_stt_final") is not None:
            mark(req_id, "STT_FINAL", task.metadata["latency_stt_final"])
        mark(req_id, "INTENT_CLASSIFIED")

        with self._tasks_lock:
            # Idempotency guard: return existing task if request_id already registered and not a retry
            if not (metadata or {}).get("is_retry") and req_id in self._requests_to_tasks:
                existing_task = self._tasks.get(self._requests_to_tasks[req_id])
                if existing_task:
                    logger.warning(
                        f"[TaskScheduler] Duplicate request_id='{req_id}' detected. "
                        f"Returning existing task_id='{existing_task.task_id}' status={existing_task.status}."
                    )
                    return existing_task

            self._tasks[task_id] = task
            self._requests_to_tasks[req_id] = task_id

        logger.info(f"[UNDERSTANDING] intent={intent_type} command='{command}'")
        logger.debug(f"[TASK] CREATED task_id={task_id} request_id={req_id} command='{command}' source={source.upper()}")
        logger.debug(
            f"[TASK] task_id={task_id} request_id={req_id} "
            f"intent={intent_type} classification={classification} "
            f"priority={priority.name} status={task.status.value} (classified in {class_dur_ms:.1f}ms)"
        )

        self._task_queue.put(task)

        # Emit task queued event
        emit_event("TASK_QUEUED", task.to_dict())

        # Attempt immediate dispatch if a worker is free and task is runnable
        self.dispatch_next_queued_task()

        return task

    def get_task(self, task_id: str) -> Optional[Task]:
        with self._tasks_lock:
            return self._tasks.get(task_id)

    def get_active_tasks(self) -> List[Task]:
        with self._tasks_lock:
            return [
                t for t in self._tasks.values()
                if t.status in (
                    TaskStatus.QUEUED,
                    TaskStatus.WAITING_FOR_DEPENDENCY,
                    TaskStatus.PLANNING,
                    TaskStatus.READY,
                    TaskStatus.ASSIGNED,
                    TaskStatus.EXECUTING,
                    TaskStatus.VERIFYING
                )
            ]

    def cancel_task(self, task_id: str, reason: str = "User cancelled") -> bool:
        with self._tasks_lock:
            task = self._tasks.get(task_id)
            if task and task.status not in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED):
                task.status = TaskStatus.CANCELLED
                task.error = reason
                task.cancellation_token.set()
                task.completed_at = time.time()
                logger.info(f"[TaskScheduler] Cancelled task_id={task_id} reason='{reason}'")
                self._agent_pool.cancel_task(task_id, reason=reason)
                emit_event("TASK_CANCELLED", task.to_dict())
                return True
        return False

    def cancel_all(self, reason: str = "Cancel all") -> None:
        with self._tasks_lock:
            self._agent_pool.cancel_all(reason=reason)
            for task in self._tasks.values():
                if task.status not in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED):
                    task.status = TaskStatus.CANCELLED
                    task.error = reason
                    task.cancellation_token.set()
                    task.completed_at = time.time()
                    emit_event("TASK_CANCELLED", task.to_dict())

    def _worker_loop(self) -> None:
        """Worker loop continuously checking for runnable queued tasks."""
        while self._running:
            try:
                self.dispatch_next_queued_task()
                time.sleep(0.05)
            except Exception as exc:
                logger.error(f"[TaskSchedulerWorker] Worker error: {exc}", exc_info=True)
                time.sleep(0.1)

    def _execute_task_pipeline(self, task: Task) -> None:
        """Executes a single task with acquired resource locks and lifecycle events."""
        from core.request_context import task_scope
        with task_scope(
            request_id=task.request_id,
            task_id=task.task_id,
            is_foreground=True,
            source=task.source or "VOICE",
            trigger="USER_COMMAND",
            user_initiated=True,
            reason=f"task_{task.classification.lower() if task.classification else 'command'}"
        ):
            task.status = TaskStatus.EXECUTING
            task.started_at = time.time()
            logger.debug(f"[TASK] STARTED task_id={task.task_id} request_id={task.request_id} command='{task.command}'")
            logger.debug(f"[TASK_STARTED] task_id={task.task_id} request_id={task.request_id} command='{task.command}'")
            emit_event("TASK_STARTED", task.to_dict())

            # Collect required resource locks
            locks_to_acquire = []
            for res in task.required_resources:
                lock = self.get_resource_lock(res)
                locks_to_acquire.append((res, lock))

            # Helper to acquire all locks in order to avoid deadlock
            acquired = []
            try:
                for res_name, rlock in locks_to_acquire:
                    t_lock_0 = time.time()
                    logger.debug(f"[RESOURCE_REQUESTED] task_id={task.task_id} resource='{res_name}'")
                    emit_event("RESOURCE_REQUESTED", {"task_id": task.task_id, "resource": res_name, "request_id": task.request_id})
                    rlock.acquire()
                    acquired.append((res_name, rlock))  # store tuples for clean release logging
                    lock_wait_ms = (time.time() - t_lock_0) * 1000
                    if lock_wait_ms > 10:
                        logger.info(f"[RESOURCE_WAITING] task_id={task.task_id} resource='{res_name}' waited {lock_wait_ms:.1f}ms")
                        emit_event("RESOURCE_WAITING", {"task_id": task.task_id, "resource": res_name, "wait_ms": lock_wait_ms, "request_id": task.request_id})
                    else:
                        logger.debug(f"[RESOURCE_GRANTED] task_id={task.task_id} resource='{res_name}' in {lock_wait_ms:.2f}ms")
                    emit_event("RESOURCE_GRANTED", {"task_id": task.task_id, "resource": res_name, "wait_ms": lock_wait_ms, "request_id": task.request_id})

                task.last_progress_at = time.time()
                # Run actual task dispatch
                self._dispatch_task_execution(task)

                task.completed_at = time.time()
                exec_dur = task.completed_at - task.started_at
                total_ms = (task.completed_at - task.created_at) * 1000
                exec_ms = exec_dur * 1000

                if task.status in (TaskStatus.COMPLETED, TaskStatus.WAITING_FOR_CONFIRMATION):
                    logger.debug(f"[TASK] COMPLETED task_id={task.task_id} request_id={task.request_id} in {exec_dur:.2f}s")
                    logger.debug(f"[TASK_COMPLETED] task_id={task.task_id} request_id={task.request_id} in {exec_dur:.2f}s")
                    
                    if task.source == "VOICE":
                        logger.debug(
                            f"[VOICE]\n"
                            f"request_id={task.request_id}\n"
                            f"execution_ms={exec_ms:.1f}\n"
                            f"total_ms={total_ms:.1f}"
                        )
                    else:
                        logger.debug(
                            f"[TEXT]\n"
                            f"request_id={task.request_id}\n"
                            f"execution_ms={exec_ms:.1f}\n"
                            f"total_ms={total_ms:.1f}"
                        )
                    emit_event("TASK_COMPLETED", task.to_dict())
                elif task.status == TaskStatus.CANCELLED:
                    logger.debug(f"[TASK] CANCELLED task_id={task.task_id} request_id={task.request_id}")
                    emit_event("TASK_CANCELLED", task.to_dict())
                elif task.status == TaskStatus.FAILED:
                    logger.error(f"[TASK] FAILED task_id={task.task_id} request_id={task.request_id} error={task.error}")
                    emit_event("TASK_FAILED", task.to_dict())

            except Exception as exc:
                task.status = TaskStatus.FAILED
                task.error = str(exc)
                task.completed_at = time.time()
                logger.error(f"[TASK_FAILED] task_id={task.task_id} request_id={task.request_id} error={exc}", exc_info=True)
                emit_event("TASK_FAILED", task.to_dict())

            finally:
                # Release all acquired resource locks in reverse order
                for res_name, rlock in reversed(acquired):
                    try:
                        rlock.release()
                        logger.debug(f"[RESOURCE_RELEASED] task_id={task.task_id} resource='{res_name}'")
                        emit_event("RESOURCE_RELEASED", {"task_id": task.task_id, "resource": res_name, "request_id": task.request_id})
                    except RuntimeError:
                        pass

    def _dispatch_task_execution(self, task: Task) -> None:
        """Dispatches execution to Chat, Action, or Complex handler."""
        if task.classification == "CHAT":
            self._handle_chat_task(task)
        elif task.classification == "ACTION":
            self._handle_action_task(task)
        else:
            self._handle_complex_task(task)

    def _handle_chat_task(self, task: Task) -> None:
        """Processes conversational chat query asynchronously."""
        from core.conversation_manager import get_conversation_manager
        conv_mgr = get_conversation_manager()
        res = conv_mgr.process_message(task.command)
        response_text = res.get("response", "")
        task.result = response_text
        task.status = TaskStatus.COMPLETED

        if response_text:
            logger.info(f"[AGENT_RESPONSE] {response_text}")
            try:
                from core.user_event_stream import emit_user_event
                emit_user_event("SAM_RESPONSE", response_text)
            except Exception:
                pass
            try:
                from core.event_bus import get_event_bus
                get_event_bus().publish("assistant_response", {"role": "sam", "content": response_text})
            except Exception:
                pass

            from services.voice.speak import speak
            speak(response_text)

    def _handle_action_task(self, task: Task) -> None:
        """Executes direct action plan steps awaiting terminal goal completion."""
        from core.executive_agent import get_executive_agent
        agent = get_executive_agent()
        det_resp = task.metadata.get("deterministic_response") if hasattr(task, "metadata") and isinstance(task.metadata, dict) else None
        goal = agent.set_goal(task.command, plan=task.plan, request_id=task.request_id, deterministic_response=det_resp)
        # Explicit task claim: record goal_id and owner on the task
        task.goal_id = goal.goal_id
        task.owner = f"goal_executor_{goal.goal_id[:8]}"
        task.attempt_count += 1
        task.last_progress_at = time.time()
        logger.info(
            f"[TASK_ASSIGNED] task_id={task.task_id} goal_id={goal.goal_id} "
            f"owner={task.owner} request_id={task.request_id}"
        )
        emit_event("TASK_ASSIGNED", {
            "task_id": task.task_id,
            "goal_id": goal.goal_id,
            "owner": task.owner,
            "request_id": task.request_id,
            "attempt": task.attempt_count,
        })
        self._await_goal_completion(task, goal)

    def _handle_complex_task(self, task: Task) -> None:
        """Handles complex / LLM-routed goals awaiting terminal goal completion."""
        from core.executive_agent import get_executive_agent
        agent = get_executive_agent()
        goal = agent.set_goal(task.command, plan=task.plan, request_id=task.request_id)
        task.goal_id = goal.goal_id
        task.owner = f"goal_executor_{goal.goal_id[:8]}"
        task.attempt_count += 1
        task.last_progress_at = time.time()
        logger.info(
            f"[TASK_ASSIGNED] task_id={task.task_id} goal_id={goal.goal_id} "
            f"owner={task.owner} request_id={task.request_id} (complex)"
        )
        emit_event("TASK_ASSIGNED", {
            "task_id": task.task_id,
            "goal_id": goal.goal_id,
            "owner": task.owner,
            "request_id": task.request_id,
            "attempt": task.attempt_count,
        })
        self._await_goal_completion(task, goal)

    def _await_goal_completion(self, task: Task, goal: Any, timeout: float = 120.0) -> None:
        """Waits for executive agent goal to reach a terminal state."""
        t0 = time.time()
        while not task.cancellation_token.is_set() and (time.time() - t0) < timeout:
            if hasattr(goal, "completion_event") and goal.completion_event.wait(timeout=0.2):
                break
            with getattr(goal, "lock", threading.Lock()):
                st = str(getattr(goal, "status", ""))
                if st in ("SUCCEEDED", "COMPLETED", "FAILED", "CANCELLED", "WAITING", "WAITING_FOR_USER", "WAITING_CONFIRMATION", "WAITING_FOR_CONTACT_SELECTION", "PAUSED", "PAUSED_FOR_CLARIFICATION"):
                    break

        auth_res = getattr(goal, "authoritative_result", {})
        task.result = auth_res
        goal_status = str(getattr(goal, "status", ""))
        logger.debug(f"[TASK] GOAL_COMPLETED task_id={task.task_id} goal_id={getattr(goal, 'goal_id', '')} goal_status={goal_status} request_id={task.request_id}")

        if task.cancellation_token.is_set() or goal_status in ("CANCELLED", "GoalStatus.CANCELLED"):
            task.status = TaskStatus.CANCELLED
        elif goal_status in ("FAILED", "GoalStatus.FAILED"):
            task.status = TaskStatus.FAILED
            task.error = auth_res.get("result", {}).get("details") or "Goal execution failed"
        elif goal_status in ("WAITING", "WAITING_FOR_USER", "WAITING_CONFIRMATION", "WAITING_FOR_CONTACT_SELECTION", "PAUSED", "PAUSED_FOR_CLARIFICATION"):
            task.status = TaskStatus.WAITING_FOR_CONFIRMATION
        else:
            task.status = TaskStatus.COMPLETED


_scheduler_instance: Optional[TaskScheduler] = None
_sched_lock = threading.Lock()


def get_task_scheduler() -> TaskScheduler:
    global _scheduler_instance
    if _scheduler_instance is None:
        with _sched_lock:
            if _scheduler_instance is None:
                _scheduler_instance = TaskScheduler()
    return _scheduler_instance
