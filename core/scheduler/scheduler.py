"""
Canonical Deterministic DAG Scheduler Runtime for Sam V2.
Orchestrates dependency-aware, resource-arbitrated, parallel task execution.
"""

from __future__ import annotations
import threading
import time
import uuid
import traceback
from concurrent.futures import ThreadPoolExecutor, Future
from typing import Dict, List, Optional, Set, Any, Callable

from core.task_graph.task import Task
from core.task_graph.task_graph import TaskGraph
from core.task_graph.states import TaskStatus, TaskPriority
from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from core.resources.resource_manager import ResourceManager
from core.resources.resource import ResourceGrant, LockMode
from core.resources.errors import ResourceTimeoutError, ResourceError
from core.cancellation.token import CancellationToken, CancellationTokenSource, CancellationError
from core.session.context import TaskContext
from core.system_events.event import SystemEvent
from core.system_events.event_types import SystemEventType
from core.scheduler.interfaces import IScheduler
from core.scheduler.models import (
    ScheduleRequest,
    ScheduleResult,
    GraphExecutionResult,
    WorkerStatus,
)
from execution.tools.request import ToolCallRequest
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.builtins import create_default_tool_registry
from contracts.schemas import PermissionLevel
from execution.agents.execution_agent import ExecutionAgent
from execution.agents.verifier_agent import VerifierAgent
from logs.logger import logger


class DeterministicScheduler(IScheduler):
    """
    Authoritative, deterministic task DAG execution scheduler for Sam V2.
    
    Responsibilities:
    - Task state machine transitions during scheduling
    - DAG dependency resolution
    - Resource lock acquisition and release via canonical ResourceManager
    - Concurrency dispatch across bounded worker pool
    - Confirmation and permission gating
    - Cooperative cancellation and timeout enforcement
    - Structured GraphExecutionResult synthesis and observability events
    
    Cooperative Timeout Contract:
    The scheduler NEVER forcibly kills Python worker threads (ThreadPoolExecutor
    cannot safely terminate arbitrary running Python threads without risking
    interpreter corruption or unreleased OS locks).
    Instead, deterministic cooperative timeout semantics are strictly enforced:
        timeout/deadline exceeded
                ↓
        cancellation requested with timeout reason
                ↓
        CancellationToken becomes cancelled
                ↓
        cooperative tool execution observes cancellation (or timeout flag)
                ↓
        tool exits/returns gracefully
                ↓
        resource locks released in worker finally block
                ↓
        task reaches TaskStatus.TIMEOUT
    A scheduler timeout guarantees resource release and state transition to TIMEOUT
    without falsely claiming thread termination.
    """

    def __init__(
        self,
        tool_calling_layer: Optional[ToolCallingLayer] = None,
        resource_manager: Optional[ResourceManager] = None,
        max_workers: int = 4,
        event_sink: Optional[Callable[[SystemEvent], None]] = None,
    ) -> None:
        self.tool_calling_layer = tool_calling_layer or ToolCallingLayer(create_default_tool_registry())
        self.resource_manager = resource_manager or ResourceManager.get_instance()
        self.execution_agent = ExecutionAgent()
        self.verifier_agent = VerifierAgent()
        self.max_workers = max_workers
        self.event_sink = event_sink

        self._lock = threading.RLock()
        self._executor = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="sam-worker")
        
        # State registries
        self._graphs: Dict[str, TaskGraph] = {}
        self._tasks: Dict[str, Task] = {}
        self._graph_to_tasks: Dict[str, Set[str]] = {}
        self._task_to_graph: Dict[str, str] = {}
        
        # Execution control and synchronization
        self._graph_cancellations: Dict[str, CancellationTokenSource] = {}
        self._task_cancellations: Dict[str, CancellationTokenSource] = {}
        self._graph_events: Dict[str, threading.Event] = {}
        self._graph_results: Dict[str, GraphExecutionResult] = {}
        self._active_futures: Dict[str, Future] = {}
        self._in_flight_tasks: Set[str] = set()
        
        # Worker tracking
        self._worker_statuses: Dict[str, WorkerStatus] = {
            f"worker_{i}": WorkerStatus(worker_id=f"worker_{i}") for i in range(self.max_workers)
        }
        self._shutdown = False
        self._completion_callbacks: Dict[str, Callable] = {}

    # -----------------------------------------------------------------------
    # Public Scheduling API (IScheduler Implementation)
    # -----------------------------------------------------------------------

    def submit_task(
        self,
        task: Task,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ScheduleResult:
        """
        Submits a single independent task for execution by encapsulating it in a 1-node TaskGraph.
        """
        graph = TaskGraph(graph_id=f"graph_{task.task_id}", session_id=task.session_id)
        graph.add_task(task)
        return self.submit_graph(graph, cancellation_token=cancellation_token)

    def submit_graph(
        self,
        graph: TaskGraph,
        cancellation_token: Optional[CancellationToken] = None,
        request_id: Optional[str] = None,
        on_complete: Optional[Callable] = None,
    ) -> ScheduleResult:
        """
        Submits a TaskGraph (DAG) for concurrent, dependency-aware execution.
        """
        with self._lock:
            if self._shutdown:
                return ScheduleResult(
                    graph_id=getattr(graph, "graph_id", "unknown"),
                    status="REJECTED",
                    accepted=False,
                    error="Scheduler is shut down.",
                )

            # Adapt TaskGraphContract if necessary
            if not hasattr(graph, "validate"):
                from core.orchestrator import _contract_to_task_graph
                graph = _contract_to_task_graph(graph)

            # Validate graph integrity (checks cycles and non-existent dependencies)
            graph.validate()

            graph_id = graph.graph_id
            # Never replace live or completed execution state on resubmission.
            # Task IDs are global keys in this scheduler, including across graphs.
            if graph_id in self._graphs or any(
                task.task_id in self._tasks for task in graph.get_all_tasks()
            ):
                return ScheduleResult(
                    graph_id=graph_id, status="REJECTED", accepted=False,
                    error="Graph or task ID has already been submitted.",
                )
            self._graphs[graph_id] = graph
            if on_complete is not None:
                self._completion_callbacks[graph_id] = on_complete
            self._graph_to_tasks[graph_id] = set()
            self._graph_events[graph_id] = threading.Event()

            # Setup cancellation hierarchy
            cts = CancellationTokenSource(name=f"CTS_{graph_id}")
            if cancellation_token:
                cancellation_token.register_callback(lambda reason: cts.cancel(reason))
            self._graph_cancellations[graph_id] = cts

            # Initialize GraphExecutionResult
            g_result = GraphExecutionResult(
                graph_id=graph_id,
                status="RUNNING",
                started_at=time.time(),
            )
            self._graph_results[graph_id] = g_result

            # Register tasks
            for task in graph.get_all_tasks():
                self._tasks[task.task_id] = task
                self._task_to_graph[task.task_id] = graph_id
                self._graph_to_tasks[graph_id].add(task.task_id)

                task_cts = CancellationTokenSource(name=f"CTS_{task.task_id}")
                cts.token.register_callback(lambda r, tcts=task_cts: tcts.cancel(r))
                self._task_cancellations[task.task_id] = task_cts
                task.cancellation_token = task_cts.token

                self._emit_event(SystemEventType.TASK_CREATED, task, {"graph_id": graph_id})

            # Evaluate and dispatch initially ready tasks
            for task in graph.get_all_tasks():
                if task.is_terminal and task.result is not None:
                    self._record_task_termination(task, task.result)
            self._evaluate_and_dispatch(graph_id)

            return ScheduleResult(
                graph_id=graph_id,
                request_id=request_id or f"req_{uuid.uuid4().hex[:8]}",
                status="ACCEPTED",
                accepted=True,
            )

    def execute_graph(
        self,
        graph: TaskGraph,
        cancellation_token: Optional[CancellationToken] = None,
        timeout: Optional[float] = None,
    ) -> GraphExecutionResult:
        """
        Synchronously executes a full TaskGraph and blocks until all tasks reach terminal states.
        Returns the finalized GraphExecutionResult.
        """
        submission = self.submit_graph(graph, cancellation_token=cancellation_token)
        if not submission.accepted:
            raise ValueError(submission.error or "Graph submission rejected")
        event = self._graph_events[graph.graph_id]

        completed = event.wait(timeout=timeout)
        if not completed:
            self.cancel_graph(graph.graph_id, reason=f"Graph execution timed out after {timeout}s.")
            event.wait(timeout=2.0)

        with self._lock:
            res = self._graph_results[graph.graph_id]
            if not completed and res.status == "RUNNING":
                res.status = "TIMEOUT"
            return res

    def execute_task(
        self,
        task: Task,
        cancellation_token: Optional[CancellationToken] = None,
        timeout: Optional[float] = None,
    ) -> ActionResult:
        """
        Convenience synchronous executor for a single Task.
        """
        graph = TaskGraph(graph_id=f"single_{task.task_id}", session_id=task.session_id)
        graph.add_task(task)
        g_res = self.execute_graph(graph, cancellation_token=cancellation_token, timeout=timeout)
        return g_res.task_results.get(task.task_id) or ActionResult.execution_failure(
            action=task.tool_name or task.goal,
            error=task.error or "Task failed without producing ActionResult",
            task_id=task.task_id,
        )

    def confirm_task(self, task_id: str) -> bool:
        """
        Transitions a task waiting for confirmation into READY and admits it for execution.
        """
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return False

            if task.status == TaskStatus.WAITING_FOR_CONFIRMATION:
                task.confirmation_state = "CONFIRMED"
                task.transition_to(TaskStatus.READY, reason="User confirmation received", force=True)
                graph_id = self._task_to_graph.get(task_id)
                if graph_id:
                    self._evaluate_and_dispatch(graph_id)
                return True
            return False

    def cancel_task(self, task_id: str, reason: str = "Cancelled by user") -> bool:
        """
        Requests cancellation of a specific task.
        """
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return False

            if task.task_id in self._task_cancellations:
                self._task_cancellations[task.task_id].cancel(reason)

            if task.status in (
                TaskStatus.RECEIVED,
                TaskStatus.CLASSIFIED,
                TaskStatus.PLANNING,
                TaskStatus.READY,
                TaskStatus.WAITING_FOR_DEPENDENCY,
                TaskStatus.WAITING_FOR_RESOURCE,
                TaskStatus.WAITING_FOR_CONFIRMATION,
            ):
                task.transition_to(TaskStatus.CANCELLED, reason=reason, force=True)
                task.error = reason
                self._record_task_termination(task, ActionResult.execution_failure(
                    action=task.tool_name or task.goal,
                    error=reason,
                    error_type="CancelledError",
                    task_id=task.task_id,
                ))
                graph_id = self._task_to_graph.get(task_id)
                if graph_id:
                    self._propagate_dependency_failure(graph_id, task_id, "CANCELLED", reason)
                    self._evaluate_and_dispatch(graph_id)
            return True

    def cancel_graph(self, graph_id: str, reason: str = "Cancelled by user") -> bool:
        """
        Requests cancellation of an entire task graph.
        """
        with self._lock:
            if graph_id in self._graph_cancellations:
                self._graph_cancellations[graph_id].cancel(reason)

            tasks = [self._tasks[tid] for tid in self._graph_to_tasks.get(graph_id, set()) if tid in self._tasks]
            for t in tasks:
                if not t.is_terminal:
                    self.cancel_task(t.task_id, reason=reason)
            return True

    def inspect_task(self, task_id: str) -> Optional[Task]:
        with self._lock:
            return self._tasks.get(task_id)

    def inspect_graph(self, graph_id: str) -> Optional[TaskGraph]:
        with self._lock:
            return self._graphs.get(graph_id)

    def get_active_tasks(self) -> List[Task]:
        with self._lock:
            return [t for t in self._tasks.values() if not t.is_terminal]

    def get_worker_statuses(self) -> List[WorkerStatus]:
        with self._lock:
            return list(self._worker_statuses.values())

    def shutdown(self, wait: bool = True) -> None:
        """
        Stops the scheduler and shuts down worker pools cleanly.
        """
        with self._lock:
            self._shutdown = True
            for cts in self._graph_cancellations.values():
                cts.cancel("Scheduler shutting down")
        self._executor.shutdown(wait=wait)

    # -----------------------------------------------------------------------
    # Internal Dispatch and Evaluation Loop
    # -----------------------------------------------------------------------

    def _evaluate_and_dispatch(self, graph_id: str) -> None:
        """
        Evaluates graph dependencies and dispatches newly ready tasks to worker pool.
        Must be called whenever task states change.
        """
        with self._lock:
            graph = self._graphs.get(graph_id)
            if not graph:
                return

            # Find all tasks ready to run
            ready_tasks = graph.get_ready_tasks()

            for task in ready_tasks:
                if task.task_id in self._in_flight_tasks or task.is_terminal:
                    continue

                # 1. Check Confirmation gating
                if (
                    task.permission_level in ("CONFIRMATION_REQUIRED", "DANGEROUS")
                    or task.confirmation_state == "PENDING"
                ) and task.confirmation_state != "CONFIRMED":
                    task.transition_to(
                        TaskStatus.WAITING_FOR_CONFIRMATION,
                        reason="Awaiting user confirmation",
                        force=True,
                    )
                    self._emit_event(SystemEventType.PERMISSION_REQUIRED, task, {
                        "prompt": f"Confirmation required for '{task.tool_name or task.goal}'"
                    })
                    continue

                # 2. Check Cancellation
                if task.cancellation_token and task.cancellation_token.is_cancelled:
                    task.transition_to(TaskStatus.CANCELLED, reason="Cancelled before execution", force=True)
                    self._record_task_termination(task, ActionResult.execution_failure(
                        action=task.tool_name or task.goal,
                        error="Task cancelled before execution",
                        error_type="CancelledError",
                        task_id=task.task_id,
                    ))
                    self._propagate_dependency_failure(graph_id, task.task_id, "CANCELLED", "Cancelled before execution")
                    continue

                # 3. Transition to READY & Dispatch
                task.transition_to(TaskStatus.READY, force=True)
                self._emit_event(SystemEventType.TASK_READY, task, {})
                self._in_flight_tasks.add(task.task_id)

                # Submit to worker pool
                future = self._executor.submit(self._execute_task_worker, task)
                self._active_futures[task.task_id] = future

            # Check if entire graph has reached terminal state
            self._check_graph_completion(graph_id)

    def _execute_task_worker(self, task: Task) -> None:
        """
        Worker execution thread for a single Task.
        Acquires resources, invokes ToolCallingLayer, handles retries, and records result.
        """
        task_id = task.task_id
        graph_id = self._task_to_graph.get(task_id, "")
        resource_grant: Optional[ResourceGrant] = None
        start_mono = time.monotonic()
        resource_wait_ms = 0.0
        tool_exec_ms = 0.0
        timeout_timer: Optional[threading.Timer] = None
        dispatch_claim: Optional[Dict[str, Any]] = None

        try:
            # 1. Resource Acquisition
            if task.required_resources:
                task.transition_to(TaskStatus.WAITING_FOR_RESOURCE, force=True)
                self._emit_event(SystemEventType.RESOURCE_WAIT, task, {
                    "resources": task.required_resources
                })

                t_res_start = time.monotonic()
                try:
                    resource_grant = self.resource_manager.acquire(
                        task_id=task_id,
                        resource_ids=task.required_resources,
                        mode=LockMode.EXCLUSIVE,
                        timeout=task.timeout,
                        cancellation_token=task.cancellation_token,
                    )
                except ResourceTimeoutError as rte:
                    task.transition_to(TaskStatus.TIMEOUT, reason=str(rte), force=True)
                    action_res = ActionResult.execution_failure(
                        action=task.tool_name or task.goal,
                        error=f"Resource acquisition timed out: {str(rte)}",
                        error_type="ResourceTimeoutError",
                        task_id=task_id,
                    )
                    self._handle_task_outcome(task, action_res, graph_id)
                    return
                except CancellationError as ce:
                    task.transition_to(TaskStatus.CANCELLED, reason=str(ce), force=True)
                    action_res = ActionResult.execution_failure(
                        action=task.tool_name or task.goal,
                        error=f"Cancelled while waiting for resources: {str(ce)}",
                        error_type="CancelledError",
                        task_id=task_id,
                    )
                    self._handle_task_outcome(task, action_res, graph_id)
                    return
                finally:
                    resource_wait_ms = (time.monotonic() - t_res_start) * 1000.0

                self._emit_event(SystemEventType.RESOURCE_ACQUIRED, task, {
                    "resources": task.required_resources
                })

            # 2. Execution Start
            task.transition_to(TaskStatus.EXECUTING, force=True)
            self._emit_event(SystemEventType.TASK_STARTED, task, {})

            # Cooperative execution timeout timer
            timed_out_flag = threading.Event()
            timeout_timer: Optional[threading.Timer] = None
            if task.timeout and task.timeout > 0:
                def _on_task_timeout():
                    timed_out_flag.set()
                    if task.cancellation_token:
                        task.cancellation_token.cancel(f"Task execution timed out after {task.timeout}s")
                timeout_timer = threading.Timer(task.timeout, _on_task_timeout)
                timeout_timer.daemon = True
                timeout_timer.start()

            # Phase 7: Atomic dispatch claim with fencing and duplicate prevention
            dispatch_claim: Optional[Dict[str, Any]] = None
            try:
                from core.task_state_store import TaskStateStore
                store = TaskStateStore.get_instance()
                worker_id = threading.current_thread().name
                step_id = getattr(task, "step_id", "") or task_id
                dispatch_claim = store.claim_dispatch(
                    task_id=task_id,
                    step_id=step_id,
                    attempt_id=f"exec_{task_id}_1",
                    worker_id=worker_id,
                    lease_duration=max(60.0, (task.timeout or 30.0) * 2),
                )
                if dispatch_claim is None:
                    logger.warning(f"[DeterministicScheduler] Step {task_id}:{step_id} already claimed by an active worker. Skipping duplicate dispatch.")
                    self._emit_event(SystemEventType.ORCHESTRATOR_DISPATCH_FENCED, task, {
                        "task_id": task_id,
                        "step_id": step_id,
                        "reason": "DUPLICATE_CLAIM_REJECTED",
                    })
                    self._handle_task_outcome(task, ActionResult.execution_failure(
                        action=task.tool_name or task.goal,
                        error="Dispatch ownership could not be acquired",
                        error_type="DispatchClaimRejected", task_id=task_id,
                    ), graph_id)
                    return
                self._emit_event(SystemEventType.ORCHESTRATOR_DISPATCH_CLAIMED, task, {
                    "claim_id": dispatch_claim["claim_id"],
                    "worker_id": worker_id,
                    "generation": dispatch_claim["generation"],
                })
            except Exception as ce:
                # No durable ownership means no authority to dispatch a tool.
                raise RuntimeError("Durable dispatch claim failed") from ce

            # 3. Tool Calling Layer Invocation with Retries
            max_retries = task.retry_policy.get("max_retries", 0)
            backoff_s = task.retry_policy.get("backoff_s", 0.5)
            attempt = 0
            final_res: Optional[ActionResult] = None

            while attempt <= max_retries:
                attempt += 1
                attempt_id = f"exec_{task_id}_{attempt}"
                task.attempt_id = attempt_id

                if task.cancellation_token and task.cancellation_token.is_cancelled:
                    is_to = timed_out_flag.is_set() or "timed out" in (task.cancellation_token.cancellation_reason or "").lower()
                    final_res = ActionResult.execution_failure(
                        action=task.tool_name or task.goal,
                        error=f"Task {'timed out' if is_to else 'cancelled'} during execution: {task.cancellation_token.cancellation_reason}",
                        error_type="TimeoutError" if is_to else "CancelledError",
                        task_id=task_id,
                    )
                    break

                task_ctx = TaskContext(
                    task_id=task_id,
                    session_id=task.session_id,
                    turn_id=task.turn_id,
                    goal=task.goal,
                    parameters=dict(task.tool_arguments),
                    metadata={"confirmation_state": task.confirmation_state},
                )

                # Parameter derivation and caller-controlled flag cleansing via ExecutionAgent
                cleaned_params = self.execution_agent.prepare_execution(
                    task, context=task_ctx, cancellation_token=task.cancellation_token
                )

                req = ToolCallRequest(
                    call_id=f"call_{task_id}_{attempt}",
                    task_id=task_id,
                    session_id=task.session_id,
                    turn_id=task.turn_id,
                    tool_name=task.tool_name or task.goal,
                    arguments=cleaned_params,
                    idempotency_key=task.idempotency_key,
                    timeout=task.timeout,
                    cancellation_token=task.cancellation_token,
                    correlation_id=task.task_id,
                    metadata={"attempt_id": attempt_id},
                )

                self._emit_event(SystemEventType.STEP_EXECUTION_REQUESTED, task, {
                    "call_id": req.call_id,
                    "tool": req.tool_name,
                    "attempt": attempt,
                    "attempt_id": attempt_id,
                })
                self._emit_event(SystemEventType.STEP_EXECUTION_STARTED, task, {
                    "call_id": req.call_id,
                    "tool": req.tool_name,
                    "attempt": attempt,
                    "attempt_id": attempt_id,
                })
                self._emit_event(SystemEventType.TOOL_CALL, task, {
                    "call_id": req.call_id,
                    "tool": req.tool_name,
                    "attempt": attempt,
                })

                t_tool_start = time.monotonic()
                try:
                    if task.parent_task_id:
                        from contracts.agents.execution import StepExecutionRequest
                        from execution.agents.execution_agent import ExecutorContext
                        identity = task.input_context
                        assigned = StepExecutionRequest(
                            task_id=task_id, step_id=task.step_id, attempt_id=attempt_id,
                            plan_id=identity["plan_id"], plan_version=identity["plan_version"],
                            tool_name=task.tool_name, parameters=cleaned_params,
                            timeout_seconds=max(1.0, task.timeout), cancellation_deadline=time.time() + task.timeout,
                            session_id=task.session_id, correlation_id=identity["correlation_id"],
                            metadata={"parent_task_id": task.parent_task_id, "turn_id": task.turn_id},
                        )
                        self.execution_agent._registry = self.tool_calling_layer.registry
                        store.set_step_activity(task.parent_task_id, task.step_id, "executing", task.tool_name)
                        report = self.execution_agent.execute_step(
                            assigned, context=ExecutorContext(task_id=task_id, step_id=task.step_id,
                                attempt_id=attempt_id, plan_id=identity["plan_id"], plan_version=identity["plan_version"]),
                            calling_layer=self.tool_calling_layer, cancellation_token=task.cancellation_token,
                            current_task_id=task_id, known_plan_versions={identity["plan_version"]},
                        )
                        store.persist_lifecycle_event(task.parent_task_id, "EXECUTION_REPORT", {
                            **identity, "child_task_id": task_id, "report": report.to_dict(),
                        })
                        res = report.to_action_result()
                    else:
                        # Compatibility for isolated legacy callers; production plans always have a parent.
                        res = self.tool_calling_layer.execute_call(req, context=task_ctx)
                    tool_exec_ms += (time.monotonic() - t_tool_start) * 1000.0
                except Exception as exc:
                    tool_exec_ms += (time.monotonic() - t_tool_start) * 1000.0
                    res = ActionResult.execution_failure(
                        action=task.tool_name or task.goal,
                        error=str(exc),
                        error_type=type(exc).__name__,
                        task_id=task_id,
                    )
                    if task.parent_task_id:
                        # Persistence or execution exception after entering the
                        # assigned boundary cannot establish that nothing happened.
                        res["execution_status"] = ExecutionStatus.OUTCOME_UNKNOWN.value

                # Augment result via ExecutionAgent
                res = self.execution_agent.evaluate_result(task, res, task_ctx)

                self._emit_event(SystemEventType.TOOL_RESULT, task, {
                    "call_id": req.call_id,
                    "success": res.success,
                    "verification_status": res.verification_status,
                })

                final_res = res

                # Check for OUTCOME_UNKNOWN: Never blind-retry!
                is_unknown = (
                    getattr(res, "is_outcome_unknown", False)
                    or getattr(res, "execution_status", "") == ExecutionStatus.OUTCOME_UNKNOWN.value
                    or "OUTCOME_UNKNOWN" in str(getattr(res, "execution_status", ""))
                )
                if is_unknown:
                    self._emit_event(SystemEventType.STEP_OUTCOME_UNKNOWN, task, {
                        "call_id": req.call_id,
                        "tool": req.tool_name,
                        "attempt": attempt,
                        "attempt_id": attempt_id,
                    })
                    break

                if res.success:
                    self._emit_event(SystemEventType.STEP_EXECUTION_COMPLETED, task, {
                        "call_id": req.call_id,
                        "tool": req.tool_name,
                        "attempt_id": attempt_id,
                    })
                    break

                self._emit_event(SystemEventType.STEP_EXECUTION_FAILED, task, {
                    "call_id": req.call_id,
                    "error": res.error,
                    "error_type": res.error_type,
                    "attempt": attempt,
                    "attempt_id": attempt_id,
                })

                # Determine if error is retryable
                non_retryable_errors = {
                    "SecurityPermissionDenied",
                    "SecurityViolationError",
                    "InvalidArgumentsError",
                    "CancelledError",
                    "ToolNotFoundError",
                    "UNKNOWN_CONTACT",
                }
                if res.error_type in non_retryable_errors or attempt > max_retries:
                    break

                # Sleep with backoff before next attempt
                time.sleep(backoff_s * (2 ** (attempt - 1)))

            # Disarm execution timeout timer once execution loop completes
            if timeout_timer is not None:
                timeout_timer.cancel()

            # 4. Process Final Outcome
            self._handle_task_outcome(task, final_res, graph_id, is_timeout=timed_out_flag.is_set())

        except Exception as exc:
            logger.error(f"[Scheduler] Critical worker exception on task '{task_id}': {exc}\n{traceback.format_exc()}")
            action_res = ActionResult.execution_failure(
                action=task.tool_name or task.goal,
                error=f"Internal scheduler exception: {str(exc)}",
                error_type=type(exc).__name__,
                task_id=task_id,
            )
            self._handle_task_outcome(task, action_res, graph_id)

        finally:
            if timeout_timer is not None:
                timeout_timer.cancel()

            # Phase 7: Finalize dispatch claim upon worker completion
            if dispatch_claim:
                try:
                    from core.task_state_store import TaskStateStore
                    store = TaskStateStore.get_instance()
                    c_status = (
                        "COMPLETED" if task.status == TaskStatus.COMPLETED
                        else ("CANCELLED" if task.status == TaskStatus.CANCELLED else "FAILED")
                    )
                    store.finalize_claim(
                        dispatch_claim["claim_id"],
                        status=c_status,
                        generation=dispatch_claim["generation"],
                    )
                except Exception as fce:
                    logger.debug(f"[DeterministicScheduler] Finalize claim error: {fce}")

            # 5. Always Release Resources
            if resource_grant:
                try:
                    self.resource_manager.release(resource_grant)
                    self._emit_event(SystemEventType.RESOURCE_RELEASED, task, {
                        "resources": task.required_resources
                    })
                except Exception as exc:
                    logger.debug(f"[Scheduler] Error releasing resource grant: {exc}")

            # 6. Clean up in-flight status and trigger downstream evaluation
            with self._lock:
                self._in_flight_tasks.discard(task_id)
                self._active_futures.pop(task_id, None)

            if graph_id:
                self._evaluate_and_dispatch(graph_id)

    def _handle_task_outcome(
        self,
        task: Task,
        res: ActionResult,
        graph_id: str,
        is_timeout: bool = False,
    ) -> None:
        """
        Updates task lifecycle state based on ActionResult, enforces authoritative verification gate,
        and notifies dependencies.
        """
        task.result = res

        # 1. OUTCOME_UNKNOWN handling: Never blind-retry; attempt read-only verification before routing to recovery
        is_unknown = (
            getattr(res, "is_outcome_unknown", False)
            or getattr(res, "execution_status", "") == ExecutionStatus.OUTCOME_UNKNOWN.value
            or "OUTCOME_UNKNOWN" in str(getattr(res, "execution_status", ""))
        )
        if is_unknown:
            self._emit_event(SystemEventType.STEP_OUTCOME_UNKNOWN, task, {
                "task_id": task.task_id,
                "tool": task.tool_name,
            })
            # Attempt read-only verification before considering recovery
            self._emit_event(SystemEventType.STEP_VERIFICATION_STARTED, task, {
                "reason": "verifying_outcome_unknown",
                "attempt_id": getattr(task, "attempt_id", ""),
            })
            verified_res = self._verify_assigned_step(task, res)
            if verified_res.verified and verified_res.verification_status == VerificationStatus.VERIFIED.value:
                task.result = verified_res
                task.transition_to(TaskStatus.COMPLETED, force=True)
                self._emit_event(SystemEventType.STEP_VERIFICATION_COMPLETED, task, {"status": "VERIFIED"})
                self._emit_event(SystemEventType.VERIFICATION, task, {"status": "VERIFIED"})
                self._emit_event(SystemEventType.TASK_COMPLETED, task, {"result": verified_res.to_dict()})
                self._record_task_termination(task, verified_res)
                self._persist_verified_artifact(task, verified_res)
                return
            else:
                task.result = verified_res
                err_msg = "Execution outcome uncertain and could not be verified by read-only probe"
                task.transition_to(TaskStatus.FAILED, reason=err_msg, force=True)
                task.error = err_msg
                task.error_type = "OutcomeUnknownError"
                self._emit_event(SystemEventType.STEP_VERIFICATION_INCONCLUSIVE, task, {"outcome": "INCONCLUSIVE"})
                self._emit_event(SystemEventType.TASK_RECOVERY_REQUIRED, task, {"reason": "OUTCOME_UNKNOWN_UNVERIFIED"})
                self._emit_event(SystemEventType.TASK_FAILED, task, {"error": task.error, "error_type": "OutcomeUnknownError"})
                self._record_task_termination(task, verified_res)
                if graph_id:
                    self._propagate_dependency_failure(graph_id, task.task_id, "FAILED", task.error)
                return

        # 2. Success Gate: Check if verification is required
        if res.success:
            tool_name = task.tool_name or task.goal or ""
            is_read_only = False
            try:
                tool_instance, _, _, _, _ = self.tool_calling_layer.resolve_tool_and_operation(tool_name)
                if tool_instance and hasattr(tool_instance, "permission_level"):
                    is_read_only = (tool_instance.permission_level == PermissionLevel.READ_ONLY)
            except Exception:
                is_read_only = False

            explicit_verification = (
                getattr(task, "requires_verification", False)
                or (hasattr(task, "metadata") and isinstance(task.metadata, dict) and task.metadata.get("requires_verification", False))
                or bool(hasattr(task, "metadata") and isinstance(task.metadata, dict) and task.metadata.get("expected_postconditions"))
            )

            needs_verification = bool(task.parent_task_id) or explicit_verification or (not is_read_only)

            if needs_verification:
                # Transition to VERIFYING before COMPLETED
                task.transition_to(TaskStatus.VERIFYING, force=True)
                self._emit_event(SystemEventType.STEP_VERIFICATION_STARTED, task, {
                    "tool": tool_name,
                    "attempt_id": getattr(task, "attempt_id", ""),
                })
                self._emit_event(SystemEventType.VERIFICATION, task, {"status": "STARTED"})

                verified_res = self._verify_assigned_step(task, res)
                task.result = verified_res

                if verified_res.verified and verified_res.verification_status == VerificationStatus.VERIFIED.value:
                    task.transition_to(TaskStatus.COMPLETED, force=True)
                    self._emit_event(SystemEventType.STEP_VERIFICATION_COMPLETED, task, {"status": "VERIFIED"})
                    self._emit_event(SystemEventType.VERIFICATION, task, {"status": "VERIFIED"})
                    self._emit_event(SystemEventType.TASK_COMPLETED, task, {"result": verified_res.to_dict()})
                    self._record_task_termination(task, verified_res)
                    self._persist_verified_artifact(task, verified_res)
                elif verified_res.verification_status == VerificationStatus.FAILED.value:
                    err_msg = f"Verification failed: {verified_res.error or 'Post-condition not satisfied'}"
                    task.transition_to(TaskStatus.FAILED, reason=err_msg, force=True)
                    task.error = err_msg
                    task.error_type = "VerificationFailedError"
                    self._emit_event(SystemEventType.STEP_VERIFICATION_FAILED, task, {"error": task.error})
                    self._emit_event(SystemEventType.TASK_FAILED, task, {"error": task.error, "error_type": task.error_type})
                    self._record_task_termination(task, verified_res)
                    if graph_id:
                        self._propagate_dependency_failure(graph_id, task.task_id, "FAILED", task.error)
                else:
                    # Inconclusive outcome
                    err_msg = f"Verification inconclusive: {verified_res.error or 'Evidence inconclusive'}"
                    task.transition_to(TaskStatus.FAILED, reason=err_msg, force=True)
                    task.error = err_msg
                    task.error_type = "InconclusiveVerificationError"
                    self._emit_event(SystemEventType.STEP_VERIFICATION_INCONCLUSIVE, task, {"error": task.error})
                    self._emit_event(SystemEventType.TASK_FAILED, task, {"error": task.error, "error_type": task.error_type})
                    self._record_task_termination(task, verified_res)
                    if graph_id:
                        self._propagate_dependency_failure(graph_id, task.task_id, "FAILED", task.error)
            else:
                # Read-only operation without explicit verification requirement
                task.transition_to(TaskStatus.COMPLETED, force=True)
                self._emit_event(SystemEventType.TASK_COMPLETED, task, {"result": res.to_dict()})
                self._record_task_termination(task, res)

        elif res.status in ("WAITING_FOR_CONFIRMATION", "WAITING_USER"):
            task.transition_to(TaskStatus.WAITING_FOR_CONFIRMATION, force=True)
            self._emit_event(SystemEventType.PERMISSION_REQUIRED, task, {"prompt": res.message})
        elif (
            is_timeout
            or res.error_type in ("ResourceTimeoutError", "TimeoutError", "ExecutionTimeoutError")
            or (task.cancellation_token and "timed out" in (task.cancellation_token.cancellation_reason or "").lower())
        ):
            task.transition_to(TaskStatus.TIMEOUT, reason=res.message, force=True)
            task.error = res.message
            task.error_type = res.error_type or "TimeoutError"
            self._emit_event(SystemEventType.TASK_FAILED, task, {"error": res.message, "status": "TIMEOUT"})
            self._record_task_termination(task, res)
            if graph_id:
                self._propagate_dependency_failure(graph_id, task.task_id, "FAILED", res.message)
        elif res.error_type == "CancelledError" or (task.cancellation_token and task.cancellation_token.is_cancelled):
            task.transition_to(TaskStatus.CANCELLED, reason=res.message, force=True)
            self._emit_event(SystemEventType.TASK_CANCELLED, task, {"reason": res.message})
            self._record_task_termination(task, res)
            if graph_id:
                self._propagate_dependency_failure(graph_id, task.task_id, "CANCELLED", res.message)
        else:
            task.transition_to(TaskStatus.FAILED, reason=res.message, force=True)
            task.error = res.message
            task.error_type = res.error_type
            self._emit_event(SystemEventType.STEP_EXECUTION_FAILED, task, {"error": res.message, "error_type": res.error_type})
            self._emit_event(SystemEventType.TASK_FAILED, task, {"error": res.message, "error_type": res.error_type})
            self._record_task_termination(task, res)
            if graph_id:
                self._propagate_dependency_failure(graph_id, task.task_id, "FAILED", res.message)

    def _verify_assigned_step(self, task, result):
        if not task.parent_task_id:
            return self.verifier_agent.verify_task(task, result)
        from contracts.agents.execution import StepExecutionReport
        from contracts.agents.verification import VerificationRequest
        from core.task_state_store import get_task_state_store
        identity = task.input_context
        report = StepExecutionReport.from_action_result(result, task.task_id, task.step_id, task.attempt_id)
        request = VerificationRequest(
            task_id=task.task_id, step_id=task.step_id, attempt_id=task.attempt_id,
            plan_id=identity["plan_id"], plan_version=identity["plan_version"],
            tool_name=task.tool_name, execution_report=report, original_objective=task.goal,
            domain=task.tool_name.split(".")[0],
            metadata={"parameters": task.tool_arguments, "parent_task_id": task.parent_task_id},
        )
        get_task_state_store().set_step_activity(task.parent_task_id, task.step_id, "verifying", task.tool_name)
        verification = self.verifier_agent.verify(request, cancellation_token=task.cancellation_token)
        task.verification = verification.to_dict()
        get_task_state_store().persist_lifecycle_event(task.parent_task_id, "VERIFICATION_REPORT", {
            **identity, "child_task_id": task.task_id, "report": verification.to_dict(),
        })
        return verification.to_action_result(result)

    def _persist_verified_artifact(self, task: Task, res: ActionResult) -> None:
        """Persists verified artifacts to TaskStateStore if available."""
        try:
            from core.task_state_store import TaskStateStore
            store = TaskStateStore.get_instance()
            if store:
                artifact_content = res.get("verified_artifact") or res.get("artifact") or res.get("data")
                if artifact_content is not None:
                    store.record_task_artifact(
                        task_id=task.task_id,
                        artifact_type=task.tool_name or "execution_artifact",
                        content=artifact_content,
                        metadata={
                            "verified": True,
                            "attempt_id": getattr(task, "attempt_id", ""),
                            "timestamp": time.time(),
                        },
                    )
        except Exception as exc:
            logger.debug(f"[Scheduler] Artifact persistence notice: {exc}")

    def _propagate_dependency_failure(
        self,
        graph_id: str,
        failed_task_id: str,
        failure_type: str,
        reason: str,
    ) -> None:
        """
        Recursively marks all downstream dependent tasks as blocked/failed when a prerequisite fails.
        """
        with self._lock:
            graph = self._graphs.get(graph_id)
            if not graph:
                return

            dependents = graph.get_dependents(failed_task_id)
            for dep in dependents:
                if not dep.is_terminal:
                    block_msg = f"Prerequisite task '{failed_task_id}' {failure_type.lower()}: {reason}"
                    if failure_type == "CANCELLED":
                        dep.transition_to(TaskStatus.CANCELLED, reason=block_msg, force=True)
                        dep.error = block_msg
                        dep.error_type = "CancelledError"
                    else:
                        dep.transition_to(TaskStatus.FAILED, reason=block_msg, force=True)
                        dep.error = block_msg
                        dep.error_type = "DependencyFailedError"
                    
                    dep_res = ActionResult.execution_failure(
                        action=dep.tool_name or dep.goal,
                        error=block_msg,
                        error_type="DependencyFailedError" if failure_type != "CANCELLED" else "CancelledError",
                        task_id=dep.task_id,
                    )
                    dep.result = dep_res
                    self._record_task_termination(dep, dep_res, blocked=True)
                    # Recurse downstream
                    self._propagate_dependency_failure(graph_id, dep.task_id, failure_type, reason)

    def _record_task_termination(
        self,
        task: Task,
        res: ActionResult,
        blocked: bool = False,
    ) -> None:
        """
        Records the finalized outcome of a task into its parent GraphExecutionResult.
        """
        with self._lock:
            graph_id = self._task_to_graph.get(task.task_id)
            if not graph_id or graph_id not in self._graph_results:
                return

            g_res = self._graph_results[graph_id]
            if task.task_id in g_res.task_results:
                return
            if task.parent_task_id:
                from core.task_state_store import get_task_state_store
                get_task_state_store().set_step_activity(task.parent_task_id, task.step_id, None)
                get_task_state_store().persist_lifecycle_event(task.parent_task_id, "STEP_RESULT", {
                    **task.input_context, "task_id": task.task_id,
                    "attempt_id": getattr(task, "attempt_id", ""), "result": res.to_dict(),
                })
            g_res.task_results[task.task_id] = res

            if task.status == TaskStatus.COMPLETED:
                if task.task_id not in g_res.completed_tasks:
                    g_res.completed_tasks.append(task.task_id)
            elif task.status == TaskStatus.CANCELLED:
                if task.task_id not in g_res.cancelled_tasks:
                    g_res.cancelled_tasks.append(task.task_id)
            elif task.status in (TaskStatus.FAILED, TaskStatus.TIMEOUT, TaskStatus.REJECTED):
                if task.task_id not in g_res.failed_tasks:
                    g_res.failed_tasks.append(task.task_id)

            if blocked and task.task_id not in g_res.blocked_tasks:
                g_res.blocked_tasks.append(task.task_id)

    def _check_graph_completion(self, graph_id: str) -> None:
        """
        Checks if all tasks in a graph have reached terminal states and finalizes GraphExecutionResult.
        """
        with self._lock:
            graph = self._graphs.get(graph_id)
            if not graph or graph_id not in self._graph_results:
                return

            graph_task_ids = self._graph_to_tasks.get(graph_id, set())
            if any(tid in self._in_flight_tasks for tid in graph_task_ids):
                return

            tasks = [self._tasks[tid] for tid in graph_task_ids if tid in self._tasks]
            g_res = self._graph_results[graph_id]
            all_terminal = len(tasks) > 0 and all(t.is_terminal for t in tasks)
            all_recorded = all(t.task_id in g_res.task_results for t in tasks)

            if all_terminal and all_recorded:
                if g_res.completed_at is None:
                    g_res.completed_at = time.time()
                    g_res.duration_ms = (g_res.completed_at - g_res.started_at) * 1000.0

                    if g_res.failed_tasks:
                        g_res.status = "FAILED"
                    elif g_res.cancelled_tasks:
                        g_res.status = "CANCELLED"
                    else:
                        g_res.status = "COMPLETED"

                    # Calculate concurrency telemetry
                    seq_total = sum(r.get("duration_ms", 0.0) for r in g_res.task_results.values())
                    par_total = g_res.duration_ms
                    speedup = round(seq_total / max(par_total, 1.0), 2)
                    g_res.telemetry = {
                        "sequential_total_ms": round(seq_total, 2),
                        "parallel_total_ms": round(par_total, 2),
                        "speedup_ratio": speedup,
                        "task_count": len(tasks),
                    }

                    # Signal completion event
                    callback = self._completion_callbacks.pop(graph_id, None)
                    if callback is not None:
                        callback(g_res)
                    event = self._graph_events.get(graph_id)
                    if event and not event.is_set():
                        event.set()

    def _emit_event(
        self,
        event_type: SystemEventType,
        task: Task,
        payload: Dict[str, Any],
    ) -> None:
        """
        Emits an observable SystemEvent without triggering recursive scheduling loops.
        """
        event = SystemEvent.create(
            event_type=event_type,
            payload={**payload, "task_id": task.task_id, "goal": task.goal, "tool": task.tool_name},
            session_id=task.session_id,
            turn_id=task.turn_id,
            task_id=task.task_id,
            source="DeterministicScheduler",
        )
        if self.event_sink:
            try:
                self.event_sink(event)
            except Exception as exc:
                logger.debug(f"[Scheduler] Event sink notification error: {exc}")
