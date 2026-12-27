"""
Canonical Deterministic DAG Scheduler Runtime for Sam V2.
Orchestrates dependency-aware, resource-arbitrated, parallel task execution.
"""

from __future__ import annotations
from collections import OrderedDict
import contextvars
import threading
import time
import uuid
import traceback
from concurrent.futures import ThreadPoolExecutor, Future
from typing import Dict, List, Optional, Set, Any, Callable

from orchestration.task_graph.task import Task
from orchestration.task_graph.task_graph import TaskGraph
from orchestration.task_graph.states import TaskStatus, TaskPriority
from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from execution.resources.resource_manager import ResourceManager
from execution.resources.resource import ResourceGrant, LockMode
from execution.resources.errors import ResourceTimeoutError, ResourceError
from core.cancellation.token import CancellationToken, CancellationTokenSource, CancellationError
from interaction.sessions.context import TaskContext
from core.system_events.event import SystemEvent
from core.system_events.event_types import SystemEventType
from orchestration.scheduling.interfaces import IScheduler
from orchestration.scheduling.models import (
    ScheduleRequest,
    ScheduleResult,
    GraphExecutionResult,
    WorkerStatus,
)
from contracts.action_schema import ToolCallRequest
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.registry import create_default_tool_registry_via_factory
from contracts.schemas import PermissionLevel
from agents.execution_agent import ExecutionAgent
from agents.verifier_agent import VerifierAgent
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
        execution_agent: Optional[ExecutionAgent] = None,
        verifier_agent: Optional[VerifierAgent] = None,
        task_store: Optional[Any] = None,
        max_retained_terminal_graphs: int = 16,
        max_retired_graph_results: int = 64,
        max_retired_graph_ids: int = 1024,
    ) -> None:
        self.tool_calling_layer = tool_calling_layer or ToolCallingLayer(create_default_tool_registry_via_factory())
        self.resource_manager = resource_manager or ResourceManager.get_instance()
        self.execution_agent = execution_agent if execution_agent is not None else ExecutionAgent(registry=self.tool_calling_layer.registry, calling_layer=self.tool_calling_layer)
        self.verifier_agent = verifier_agent if verifier_agent is not None else VerifierAgent()
        self._task_store = task_store
        self.max_workers = max_workers
        self.event_sink = event_sink
        self._max_retained_terminal_graphs = max(0, int(max_retained_terminal_graphs))
        self._max_retired_graph_results = max(1, int(max_retired_graph_results))
        self._max_retired_graph_ids = max(16, int(max_retired_graph_ids))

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
        self._fenced_parents: Set[str] = set()
        self._fenced_graph_ids: Set[str] = set()

        # Phase 9F (GAP-15 / WP3 / WP4): bounded terminal-graph retention & settlement waiters
        self._terminal_graph_order: OrderedDict[str, float] = OrderedDict()
        self._retired_graph_results: OrderedDict[str, GraphExecutionResult] = OrderedDict()
        self._retired_graph_ids: OrderedDict[str, float] = OrderedDict()
        self._settlement_waiters: Dict[str, Set[threading.Event]] = {}
        self._test_barrier_hook: Optional[Callable[[str, Dict[str, Any]], None]] = None

    def set_test_barrier_hook(self, hook: Optional[Callable[[str, Dict[str, Any]], None]]) -> None:
        """Optional test-only deterministic synchronization barrier callback `(stage, info)`."""
        self._test_barrier_hook = hook

    def _fire_barrier(self, stage: str, info: Optional[Dict[str, Any]] = None) -> None:
        hook = self._test_barrier_hook
        if callable(hook):
            hook(stage, dict(info or {}))

    def register_settlement_waiter(self, parent_task_id: str, event: threading.Event) -> None:
        """Registers an event notified whenever an in-flight worker for parent_task_id finishes."""
        if not parent_task_id or event is None:
            return
        with self._lock:
            self._settlement_waiters.setdefault(parent_task_id, set()).add(event)
            if not self.has_in_flight_for_parent(parent_task_id):
                event.set()

    def unregister_settlement_waiter(self, parent_task_id: str, event: threading.Event) -> None:
        with self._lock:
            bucket = self._settlement_waiters.get(parent_task_id)
            if bucket:
                bucket.discard(event)
                if not bucket:
                    self._settlement_waiters.pop(parent_task_id, None)

    def _notify_settlement_waiters(self, parent_task_id: Optional[str]) -> None:
        if not parent_task_id:
            return
        with self._lock:
            waiters = list(self._settlement_waiters.get(parent_task_id, ()))
        for ev in waiters:
            ev.set()

    def _is_step_plan_eligible(self, task: Task) -> Tuple[bool, str]:
        """Verifies in-memory and durable SQLite plan eligibility before dispatch/execution."""
        pid = getattr(task, "parent_task_id", None)
        identity = task.input_context if isinstance(task.input_context, dict) else {}
        gid = self._task_to_graph.get(task.task_id, "") or str(identity.get("plan_id") or "")
        pver = identity.get("plan_version")
        if pid and pid in self._fenced_parents:
            return False, "PARENT_MODIFICATION_FENCED"
        if gid and gid in self._fenced_graph_ids:
            return False, f"GRAPH_FENCED:{gid}"
        if pid:
            try:
                store = self._get_task_store()
                checker = getattr(store, "is_plan_eligible", None)
                if callable(checker):
                    res = checker(pid, plan_id=str(identity.get("plan_id") or gid or "") or None, plan_version=pver)
                    if isinstance(res, tuple) and len(res) >= 2 and res[0] is False:
                        return False, str(res[1])
            except Exception:
                pass
        return True, "ELIGIBLE"

    def clear_parent_fence(self, parent_task_id: str) -> None:
        """Clears in-memory parent fence after replacement plan activation and sweeps settled prior graphs."""
        with self._lock:
            self._fenced_parents.discard(parent_task_id)
            self._sweep_retired_graphs_locked(keep_recent=self._max_retained_terminal_graphs)

    def fence_parent_plan(
        self,
        parent_task_id: str,
        plan_id: Optional[str] = None,
        reason: str = "Plan superseded by task modification",
    ) -> Dict[str, Any]:
        """Fences old plan dispatch, cancels unclaimed steps, signals in-flight work, and preserves completed/unknown."""
        cancelled_unclaimed: List[str] = []
        in_flight_signalled: List[str] = []
        completed_steps: List[str] = []
        uncertain_steps: List[str] = []
        waiting_approval_steps: List[str] = []
        touched_graphs: Set[str] = set()

        with self._lock:
            if parent_task_id:
                self._fenced_parents.add(parent_task_id)
            if plan_id:
                self._fenced_graph_ids.add(plan_id)

            matching = [
                t for t in self._tasks.values()
                if (t.parent_task_id == parent_task_id or t.task_id == parent_task_id)
                and (not plan_id or self._task_to_graph.get(t.task_id) == plan_id or (isinstance(t.input_context, dict) and t.input_context.get("plan_id") == plan_id))
            ]
            for task in matching:
                tid = task.task_id
                gid = self._task_to_graph.get(tid)
                if gid:
                    touched_graphs.add(gid)
                    self._fenced_graph_ids.add(gid)
                    # Detach obsolete graph finalization callback so old graph unwind never finalizes parent.
                    self._completion_callbacks.pop(gid, None)

                if task.status == TaskStatus.COMPLETED:
                    completed_steps.append(tid)
                    continue
                if task.status == TaskStatus.OUTCOME_UNKNOWN:
                    uncertain_steps.append(tid)
                    continue
                if task.is_terminal:
                    continue

                if tid in self._task_cancellations:
                    self._task_cancellations[tid].cancel(reason)
                elif task.cancellation_token is not None:
                    task.cancellation_token.cancel(reason)

                if tid in self._in_flight_tasks or task.status in (TaskStatus.EXECUTING, TaskStatus.VERIFYING):
                    in_flight_signalled.append(tid)
                else:
                    if task.status == TaskStatus.WAITING_FOR_CONFIRMATION:
                        waiting_approval_steps.append(tid)
                    task.transition_to(TaskStatus.CANCELLED, reason=reason, force=True)
                    task.error = reason
                    task.error_type = "SupersededPlanError"
                    self._record_task_termination(task, ActionResult.execution_failure(
                        action=task.tool_name or task.goal,
                        error=reason,
                        error_type="SupersededPlanError",
                        task_id=tid,
                    ))
                    cancelled_unclaimed.append(tid)
                    if gid:
                        self._propagate_dependency_failure(gid, tid, "CANCELLED", reason)

            for gid in touched_graphs:
                if gid in self._graph_cancellations:
                    self._graph_cancellations[gid].cancel(reason)
                self._evaluate_and_dispatch(gid)

        return {
            "found": bool(matching),
            "fenced_graphs": sorted(touched_graphs),
            "completed_steps": completed_steps,
            "uncertain_steps": uncertain_steps,
            "cancelled_unclaimed": cancelled_unclaimed,
            "waiting_approval_steps": waiting_approval_steps,
            "in_flight_signalled": in_flight_signalled,
        }

    def _get_task_store(self):
        if self._task_store is not None:
            return self._task_store
        from persistence.task_state_store import get_task_state_store
        return get_task_state_store()

    @property
    def is_shutdown(self) -> bool:
        with self._lock:
            return bool(self._shutdown)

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
                from orchestration.planning.graph_builder import contract_to_task_graph as _contract_to_task_graph
                graph = _contract_to_task_graph(graph)

            # Validate graph integrity (checks cycles and non-existent dependencies)
            graph.validate()

            graph_id = graph.graph_id
            # WP0: Never admit work belonging to a cancelled or terminal parent task.
            try:
                store = self._get_task_store()
                parent_ids = {t.parent_task_id for t in graph.get_all_tasks() if getattr(t, "parent_task_id", None)}
                for pid in parent_ids:
                    if pid in self._fenced_parents:
                        return ScheduleResult(
                            graph_id=graph_id,
                            status="REJECTED",
                            accepted=False,
                            error=f"Parent task '{pid}' is currently fenced for plan modification.",
                        )
                    pstate = store.get_canonical_task(pid)
                    if pstate and pstate.status in ("CANCELLED", "FAILED", "COMPLETED", "EXPIRED", "PARTIALLY_COMPLETED", "OUTCOME_UNKNOWN"):
                        return ScheduleResult(
                            graph_id=graph_id,
                            status="REJECTED",
                            accepted=False,
                            error=f"Parent task '{pid}' is already {pstate.status}.",
                        )
                    checker = getattr(store, "is_plan_eligible", None)
                    first_ctx = next((t.input_context for t in graph.get_all_tasks() if isinstance(getattr(t, "input_context", None), dict) and t.parent_task_id == pid), {})
                    if callable(checker) and first_ctx.get("plan_id"):
                        elig = checker(pid, plan_id=str(first_ctx.get("plan_id")), plan_version=first_ctx.get("plan_version"))
                        if isinstance(elig, tuple) and len(elig) >= 2 and elig[0] is False:
                            return ScheduleResult(
                                graph_id=graph_id,
                                status="REJECTED",
                                accepted=False,
                                error=f"Plan '{first_ctx.get('plan_id')}' rejected at graph admission: {elig[1]}",
                            )
            except Exception as pid_err:
                logger.debug(f"[DeterministicScheduler] Parent guard check note: {pid_err}")

            # Never replace live or retired execution state on resubmission.
            # Task IDs and retired graph IDs (even after LRU tombstone eviction) must not regain dispatch authority.
            plan_inactive = False
            try:
                get_plan_fn = getattr(store, "get_task_plan_by_id", None)
                if callable(get_plan_fn):
                    plan_row = get_plan_fn(graph_id)
                    if isinstance(plan_row, dict) and (
                        not bool(plan_row.get("is_active", False))
                        or str(plan_row.get("status") or "").upper()
                        in ("FENCED", "SUPERSEDED", "COMPLETED", "FAILED", "CANCELLED")
                    ):
                        plan_inactive = True
            except Exception:
                pass
            if (
                plan_inactive
                or graph_id in self._graphs
                or graph_id in self._retired_graph_ids
                or any(task.task_id in self._tasks for task in graph.get_all_tasks())
            ):
                return ScheduleResult(
                    graph_id=graph_id, status="REJECTED", accepted=False,
                    error="Graph or task ID has already been submitted, superseded, or retired.",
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
            res = self._graph_results.get(graph.graph_id) or self._retired_graph_results.get(graph.graph_id)
            if res is None:
                res = GraphExecutionResult(graph_id=graph.graph_id, status="TIMEOUT" if not completed else "UNKNOWN")
            if not completed and res.status == "RUNNING":
                res.status = "TIMEOUT"
            return res

    def get_graph_result(self, graph_id: str) -> Optional[GraphExecutionResult]:
        """Returns active or bounded historical GraphExecutionResult for graph_id."""
        with self._lock:
            return self._graph_results.get(graph_id) or self._retired_graph_results.get(graph_id)

    def _can_retire_graph_locked(self, graph_id: str) -> bool:
        if graph_id not in self._graphs or graph_id not in self._graph_results:
            return False
        g_res = self._graph_results[graph_id]
        if g_res.completed_at is None:
            return False
        if self._completion_callbacks.get(graph_id) is not None:
            return False
        task_ids = self._graph_to_tasks.get(graph_id, set())
        for tid in task_ids:
            if tid in self._in_flight_tasks or tid in self._active_futures:
                return False
            t = self._tasks.get(tid)
            if t is None:
                continue
            if not t.is_terminal or t.status in (TaskStatus.OUTCOME_UNKNOWN, TaskStatus.WAITING_FOR_CONFIRMATION):
                return False
            pid = getattr(t, "parent_task_id", None)
            if pid and pid in self._fenced_parents:
                return False
        return True

    def _retire_graph_locked(self, graph_id: str) -> bool:
        if not self._can_retire_graph_locked(graph_id):
            return False
        g_res = self._graph_results.pop(graph_id, None)
        if g_res is not None:
            self._retired_graph_results[graph_id] = g_res
            self._retired_graph_results.move_to_end(graph_id)
            while len(self._retired_graph_results) > self._max_retired_graph_results:
                self._retired_graph_results.popitem(last=False)

        self._retired_graph_ids[graph_id] = time.time()
        self._retired_graph_ids.move_to_end(graph_id)
        while len(self._retired_graph_ids) > self._max_retired_graph_ids:
            self._retired_graph_ids.popitem(last=False)

        self._graphs.pop(graph_id, None)
        self._graph_events.pop(graph_id, None)
        self._graph_cancellations.pop(graph_id, None)
        self._completion_callbacks.pop(graph_id, None)
        self._fenced_graph_ids.discard(graph_id)
        self._terminal_graph_order.pop(graph_id, None)

        task_ids = self._graph_to_tasks.pop(graph_id, set())
        for tid in task_ids:
            self._tasks.pop(tid, None)
            if self._task_to_graph.get(tid) == graph_id:
                self._task_to_graph.pop(tid, None)
            self._task_cancellations.pop(tid, None)
            self._active_futures.pop(tid, None)
        return True

    def _sweep_retired_graphs_locked(self, *, keep_recent: Optional[int] = None) -> int:
        cap = self._max_retained_terminal_graphs if keep_recent is None else max(0, int(keep_recent))
        retired = 0
        candidates = list(self._terminal_graph_order.keys())
        while len(candidates) > cap:
            oldest_gid = candidates.pop(0)
            if self._retire_graph_locked(oldest_gid):
                retired += 1
            elif oldest_gid not in self._graphs:
                self._terminal_graph_order.pop(oldest_gid, None)
        return retired

    def retire_graph(self, graph_id: str) -> bool:
        """Explicitly retires a single settled terminal graph if all safety conditions hold."""
        with self._lock:
            return self._retire_graph_locked(graph_id)

    def sweep_retired_graphs(self, *, keep_recent: int = 0) -> int:
        """Retires settled terminal graphs beyond ``keep_recent`` while preserving active/unresolved work."""
        with self._lock:
            return self._sweep_retired_graphs_locked(keep_recent=keep_recent)

    def get_retention_stats(self) -> Dict[str, int]:
        """Returns exact counts of all mutable scheduler collections for diagnostics & benchmarks."""
        with self._lock:
            return {
                "graphs": len(self._graphs),
                "tasks": len(self._tasks),
                "graph_to_tasks": len(self._graph_to_tasks),
                "task_to_graph": len(self._task_to_graph),
                "graph_cancellations": len(self._graph_cancellations),
                "task_cancellations": len(self._task_cancellations),
                "graph_events": len(self._graph_events),
                "graph_results": len(self._graph_results),
                "active_futures": len(self._active_futures),
                "in_flight_tasks": len(self._in_flight_tasks),
                "completion_callbacks": len(self._completion_callbacks),
                "fenced_parents": len(self._fenced_parents),
                "fenced_graph_ids": len(self._fenced_graph_ids),
                "terminal_graph_order": len(self._terminal_graph_order),
                "retired_graph_results": len(self._retired_graph_results),
                "retired_graph_ids": len(self._retired_graph_ids),
                "settlement_waiters": sum(len(v) for v in self._settlement_waiters.values()),
            }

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

    def confirm_task(self, task_id: str, approval_id: Optional[str] = None) -> bool:
        """
        Transitions a task waiting for confirmation into READY and admits it for execution.
        Refuses resumption if the parent task is cancelled or terminal.
        """
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return False

            if task.cancellation_token and task.cancellation_token.is_cancelled:
                return False

            if getattr(task, "parent_task_id", None):
                try:
                    parent = self._get_task_store().get_canonical_task(task.parent_task_id)
                    if parent and parent.status in ("CANCELLED", "FAILED", "COMPLETED", "EXPIRED", "PARTIALLY_COMPLETED"):
                        return False
                except Exception:
                    pass

            if task.status == TaskStatus.WAITING_FOR_CONFIRMATION:
                ok_elig, elig_reason = self._is_step_plan_eligible(task)
                if not ok_elig:
                    logger.warning(f"[DeterministicScheduler] Refusing confirm_task for fenced/stale step '{task_id}': {elig_reason}")
                    return False
                task.confirmation_state = "CONFIRMED"
                if approval_id:
                    task.execution_context["approved_approval_id"] = approval_id
                task.execution_context.pop("pending_approval_id", None)
                task.transition_to(TaskStatus.READY, reason="User confirmation received", force=True)
                self._emit_event(SystemEventType.CONFIRMATION_RECEIVED, task, {
                    "approval_id": approval_id,
                    "step_id": getattr(task, "step_id", ""),
                })
                graph_id = self._task_to_graph.get(task_id)
                if graph_id:
                    self._sync_parent_after_resumption(graph_id, task)
                    self._evaluate_and_dispatch(graph_id)
                return True
            return False

    def reject_task(self, task_id: str, reason: str = "Approval rejected by user", error_type: str = "ApprovalRejectedError") -> bool:
        """
        Transitions a task waiting for confirmation into REJECTED/TERMINAL, blocks its dependents,
        and preserves independent sibling steps for accurate parent aggregation.
        """
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return False
            if task.status != TaskStatus.WAITING_FOR_CONFIRMATION:
                return False
            task.confirmation_state = "REJECTED"
            if error_type in ("ApprovalExpiredError", "TimeoutError"):
                task.transition_to(TaskStatus.TIMEOUT, reason=reason, force=True)
            else:
                task.transition_to(TaskStatus.REJECTED, reason=reason, force=True)
            task.error = reason
            task.error_type = error_type
            res = ActionResult.execution_failure(
                action=task.tool_name or task.goal,
                error=reason,
                error_type=error_type,
                task_id=task.task_id,
                tool_name=task.tool_name,
            )
            res["error_code"] = "APPROVAL_EXPIRED" if error_type == "ApprovalExpiredError" else "APPROVAL_REJECTED"
            task.result = res
            self._emit_event(SystemEventType.TASK_FAILED, task, {
                "error": reason,
                "error_type": error_type,
                "status": task.status.value,
            })
            self._record_task_termination(task, res)
            graph_id = self._task_to_graph.get(task_id)
            if graph_id:
                self._propagate_dependency_failure(graph_id, task_id, "FAILED", reason)
                self._sync_parent_after_step_change(graph_id)
                self._evaluate_and_dispatch(graph_id)
            return True

    def cancel_task(self, task_id: str, reason: str = "Cancelled by user") -> bool:
        """
        Requests cancellation of a specific step task, or delegates to cancel_parent_task
        when given a canonical parent task_id.
        """
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                info = self.cancel_parent_task(task_id, reason=reason)
                return bool(info["found"])

            if task.status == TaskStatus.OUTCOME_UNKNOWN:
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
            ) and task.task_id not in self._in_flight_tasks:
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

    def cancel_parent_task(self, parent_task_id: str, reason: str = "Cancelled by user") -> Dict[str, Any]:
        """
        Cooperatively cancels queued steps and signals active workers belonging to
        parent_task_id without overwriting COMPLETED or OUTCOME_UNKNOWN steps.
        """
        cancelled_queued: List[str] = []
        in_flight_signalled: List[str] = []
        already_terminal: List[str] = []
        uncertain: List[str] = []
        touched_graphs: Set[str] = set()

        with self._lock:
            matching = [
                t for t in self._tasks.values()
                if t.parent_task_id == parent_task_id or t.task_id == parent_task_id
            ]
            for task in matching:
                tid = task.task_id
                gid = self._task_to_graph.get(tid)
                if gid:
                    touched_graphs.add(gid)

                if task.status == TaskStatus.OUTCOME_UNKNOWN:
                    uncertain.append(tid)
                    continue
                if task.is_terminal:
                    already_terminal.append(tid)
                    continue

                if tid in self._task_cancellations:
                    self._task_cancellations[tid].cancel(reason)
                elif task.cancellation_token is not None:
                    task.cancellation_token.cancel(reason)

                if tid in self._in_flight_tasks or task.status in (TaskStatus.EXECUTING, TaskStatus.VERIFYING):
                    in_flight_signalled.append(tid)
                elif task.status in (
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
                        task_id=tid,
                    ))
                    cancelled_queued.append(tid)
                    if gid:
                        self._propagate_dependency_failure(gid, tid, "CANCELLED", reason)

            for gid in touched_graphs:
                if not uncertain and not in_flight_signalled and gid in self._graph_cancellations:
                    self._graph_cancellations[gid].cancel(reason)
                self._evaluate_and_dispatch(gid)

        return {
            "found": bool(matching),
            "cancelled_queued": cancelled_queued,
            "in_flight_signalled": in_flight_signalled,
            "already_terminal": already_terminal,
            "uncertain": uncertain,
        }

    def has_in_flight_for_parent(self, parent_task_id: str) -> bool:
        """Returns True if any step for parent_task_id is currently executing in the worker pool."""
        with self._lock:
            for tid in self._in_flight_tasks:
                t = self._tasks.get(tid)
                if t and (t.parent_task_id == parent_task_id or t.task_id == parent_task_id):
                    return True
        return False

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

    def cancel_all(self, reason: str = "Emergency stop") -> Dict[str, Any]:
        """Cancels all active graphs and non-terminal tasks across the scheduler."""
        with self._lock:
            graph_ids = list(self._graphs.keys())
            task_ids = [t.task_id for t in self._tasks.values() if not t.is_terminal]
        for gid in graph_ids:
            try:
                self.cancel_graph(gid, reason=reason)
            except Exception:
                pass
        for tid in task_ids:
            try:
                self.cancel_task(tid, reason=reason)
            except Exception:
                pass
        return {"cancelled_graphs": len(graph_ids), "cancelled_tasks": len(task_ids)}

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
            return [
                WorkerStatus(
                    worker_id=ws.worker_id,
                    is_busy=ws.is_busy,
                    current_task_id=ws.current_task_id,
                    current_tool_name=ws.current_tool_name,
                    started_at=ws.started_at,
                )
                for ws in self._worker_statuses.values()
            ]

    def _claim_worker_slot(self, task: Task) -> Optional[str]:
        """Claim an idle WorkerStatus telemetry slot under scheduler lock."""
        with self._lock:
            for ws in self._worker_statuses.values():
                if not ws.is_busy:
                    ws.is_busy = True
                    ws.current_task_id = task.task_id
                    ws.current_tool_name = task.tool_name or task.goal
                    ws.started_at = time.time()
                    return ws.worker_id
        return None

    def _release_worker_slot(self, worker_id: Optional[str]) -> None:
        """Release a WorkerStatus telemetry slot back to IDLE."""
        if not worker_id:
            return
        with self._lock:
            ws = self._worker_statuses.get(worker_id)
            if ws is not None:
                ws.is_busy = False
                ws.current_task_id = None
                ws.current_tool_name = None
                ws.started_at = None

    def shutdown(self, wait: bool = True) -> None:
        """
        Stops the scheduler and shuts down worker pools cleanly.
        """
        with self._lock:
            self._shutdown = True
            for cts in self._graph_cancellations.values():
                cts.cancel("Scheduler shutting down")
            all_waiters = [ev for bucket in self._settlement_waiters.values() for ev in bucket]
            self._settlement_waiters.clear()
        for ev in all_waiters:
            ev.set()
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
                if task.task_id in self._in_flight_tasks or task.is_terminal or task.status.is_settled:
                    continue

                # 1. Check Confirmation gating
                if (
                    task.permission_level in ("CONFIRMATION_REQUIRED", "DANGEROUS")
                    or task.confirmation_state == "PENDING"
                ) and task.confirmation_state != "CONFIRMED":
                    was_waiting = (task.status == TaskStatus.WAITING_FOR_CONFIRMATION)
                    task.transition_to(
                        TaskStatus.WAITING_FOR_CONFIRMATION,
                        reason="Awaiting user confirmation",
                        force=True,
                    )
                    if not was_waiting:
                        self._ensure_pending_approval_for_step(task)
                        self._emit_event(SystemEventType.PERMISSION_REQUIRED, task, {
                            "prompt": f"Confirmation required for '{task.tool_name or task.goal}'",
                            "approval_id": task.execution_context.get("pending_approval_id"),
                        })
                    self._sync_parent_after_step_change(graph_id)
                    continue

                # 1.5 Check durable/in-memory plan eligibility (Phase 9E dispatch fencing)
                if getattr(task, "parent_task_id", None):
                    self._fire_barrier(
                        "initial_eligibility",
                        {
                            "task_id": task.task_id,
                            "parent_task_id": task.parent_task_id,
                            "graph_id": graph_id,
                        },
                    )
                ok_elig, elig_reason = self._is_step_plan_eligible(task)
                if not ok_elig:
                    task.transition_to(TaskStatus.CANCELLED, reason=f"Fenced before dispatch ({elig_reason})", force=True)
                    task.error = f"Plan fenced before dispatch: {elig_reason}"
                    task.error_type = "SupersededPlanError"
                    self._record_task_termination(task, ActionResult.execution_failure(
                        action=task.tool_name or task.goal,
                        error=task.error,
                        error_type="SupersededPlanError",
                        task_id=task.task_id,
                    ))
                    self._propagate_dependency_failure(graph_id, task.task_id, "CANCELLED", task.error)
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

                # 2.5 Check Deterministic Safety Controller before queuing worker
                try:
                    from security.safety_controller import get_safety_controller
                    _sc = get_safety_controller()
                    _tname = str(task.tool_name or "").lower()
                    _res_list = [str(r).lower() for r in (task.required_resources or ())]
                    _is_native = _tname.startswith(("desktop.", "mouse", "keyboard", "send_input"))
                    _is_fg = (
                        _is_native
                        or _tname.startswith(("browser.", "spotify.", "whatsapp.", "vscode."))
                        or any(r.startswith(("desktop", "browser", "window", "ui", "foreground", "spotify", "whatsapp")) for r in _res_list)
                    )
                    _auth = _sc.authorize_dispatch(
                        task_id=task.parent_task_id or task.task_id,
                        is_foreground_gui=_is_fg,
                        is_native_gui=_is_native,
                    )
                    if not _auth.allowed:
                        task.transition_to(TaskStatus.CANCELLED, reason=_auth.reason, force=True)
                        self._record_task_termination(task, ActionResult.execution_failure(
                            action=task.tool_name or task.goal,
                            error=_auth.reason,
                            error_type="SafetyStoppedError" if _auth.is_emergency_stop else "UserTakeoverError",
                            task_id=task.task_id,
                        ))
                        self._propagate_dependency_failure(graph_id, task.task_id, "CANCELLED", _auth.reason)
                        continue
                except ImportError:
                    pass

                # 3. Transition to READY & Dispatch
                task.transition_to(TaskStatus.READY, force=True)
                self._emit_event(SystemEventType.TASK_READY, task, {})
                self._in_flight_tasks.add(task.task_id)

                # Submit to worker pool preserving RequestContext ContextVars
                _submit_ctx = contextvars.copy_context()
                future = self._executor.submit(_submit_ctx.run, self._execute_task_worker, task)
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
        assigned_worker_id: Optional[str] = None
        _ctx_scope = None
        try:
            from core.request_context import get_request_metadata, task_scope
            _rmeta = get_request_metadata()
            if (not _rmeta.get("session_id") and task.session_id) or (task.turn_id and _rmeta.get("source") in (None, "")):
                _id_ctx = task.input_context if isinstance(task.input_context, dict) else {}
                _ctx_scope = task_scope(
                    request_id=str(_id_ctx.get("correlation_id") or "") or None,
                    task_id=task.parent_task_id or task.task_id,
                    session_id=task.session_id or None,
                    source=str(_rmeta.get("source") or _id_ctx.get("source") or "TEXT"),
                )
                _ctx_scope.__enter__()
        except Exception:
            _ctx_scope = None

        try:
            assigned_worker_id = self._claim_worker_slot(task)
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
                store = self._get_task_store()
                worker_id = threading.current_thread().name
                step_id = getattr(task, "step_id", "") or task_id
                dispatch_seq = int(task.execution_context.get("_dispatch_seq", 0)) + 1
                task.execution_context["_dispatch_seq"] = dispatch_seq
                dispatch_attempt_id = f"exec_{task_id}_{dispatch_seq}_{uuid.uuid4().hex[:6]}"
                identity_ctx = task.input_context if isinstance(task.input_context, dict) else {}
                if task.parent_task_id:
                    self._fire_barrier(
                        "dispatch_claim",
                        {
                            "task_id": task_id,
                            "parent_task_id": task.parent_task_id,
                            "step_id": step_id,
                            "plan_id": str(identity_ctx.get("plan_id") or graph_id or ""),
                            "plan_version": identity_ctx.get("plan_version"),
                        },
                    )
                dispatch_claim = store.claim_dispatch(
                    task_id=task_id,
                    step_id=step_id,
                    attempt_id=dispatch_attempt_id,
                    worker_id=worker_id,
                    lease_duration=max(60.0, (task.timeout or 30.0) * 2),
                    parent_task_id=task.parent_task_id,
                    plan_id=str(identity_ctx.get("plan_id") or graph_id or "") or None,
                    plan_version=identity_ctx.get("plan_version"),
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

            # 3. Tool Calling Layer Invocation with Retries (honor tool-level max_retries=0 cap!)
            max_retries = int(task.retry_policy.get("max_retries", 0) or 0)
            try:
                t_name = str(task.tool_name or "").strip()
                tcl = getattr(self, "tool_calling_layer", None)
                t_reg = getattr(self, "tool_registry", None) or (getattr(tcl, "registry", None) if tcl is not None else None) or (getattr(tcl, "tool_registry", None) if tcl is not None else None)
                if t_name and t_reg is not None:
                    t_obj = t_reg.get(t_name) if hasattr(t_reg, "get") else None
                    t_rp = getattr(t_obj, "retry_policy", None) if t_obj is not None else None
                    if t_rp is not None and hasattr(t_rp, "max_retries"):
                        max_retries = min(max_retries, max(0, int(t_rp.max_retries)))
            except Exception:
                pass
            backoff_s = task.retry_policy.get("backoff_s", 0.5)
            attempt = 0
            final_res: Optional[ActionResult] = None

            while attempt <= max_retries:
                attempt += 1
                attempt_seq = int(task.execution_context.get("_attempt_seq", 0)) + 1
                task.execution_context["_attempt_seq"] = attempt_seq
                attempt_id = f"exec_{task_id}_{attempt_seq}"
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

                _safety_lease_id = ""
                _safety_ctrl = None
                try:
                    from security.safety_controller import get_safety_controller
                    _safety_ctrl = get_safety_controller()
                    _tname = str(task.tool_name or "").lower()
                    _res_list = [str(r).lower() for r in (task.required_resources or ())]
                    _is_native = _tname.startswith(("desktop.", "mouse", "keyboard", "send_input"))
                    _is_fg = (
                        _is_native
                        or _tname.startswith(("browser.", "spotify.", "whatsapp.", "vscode."))
                        or any(r.startswith(("desktop", "browser", "window", "ui", "foreground", "spotify", "whatsapp")) for r in _res_list)
                    )
                    _lease_ok, _lease_obj, _lease_reason = _safety_ctrl.acquire_execution_lease(
                        task_id=task.parent_task_id or task_id,
                        surface_kind="desktop_native" if _is_native else ("foreground_gui" if _is_fg else "background"),
                        resource_ids=tuple(task.required_resources or ()),
                        session_id=task.session_id or "",
                        is_foreground_gui=_is_fg,
                    )
                    if not _lease_ok:
                        final_res = ActionResult.execution_failure(
                            action=task.tool_name or task.goal,
                            error=_lease_reason or "Foreground execution lease denied by safety controller",
                            error_type="SafetyStoppedError" if _safety_ctrl.is_emergency_stopped else "UserTakeoverError",
                            task_id=task_id,
                        )
                        final_res["retryable"] = False
                        break
                    _safety_lease_id = _lease_obj.lease_id if _lease_obj else ""
                    _auth = _safety_ctrl.authorize_dispatch(
                        task_id=task.parent_task_id or task_id,
                        is_foreground_gui=_is_fg,
                        is_native_gui=_is_native,
                        lease_id=_safety_lease_id,
                    )
                    if not _auth.allowed:
                        if _safety_lease_id:
                            _safety_ctrl.mark_executor_quiesced(_safety_lease_id, pending_operations=0)
                            _safety_ctrl.release_execution_lease(_safety_lease_id)
                            _safety_lease_id = ""
                        final_res = ActionResult.execution_failure(
                            action=task.tool_name or task.goal,
                            error=_auth.reason or "Execution blocked by safety controller",
                            error_type="SafetyStoppedError" if _auth.is_emergency_stop else "UserTakeoverError",
                            task_id=task_id,
                        )
                        final_res["retryable"] = False
                        break
                except ImportError:
                    _safety_ctrl = None

                identity_ctx = task.input_context if isinstance(task.input_context, dict) else {}
                task_ctx = TaskContext(
                    task_id=task_id,
                    session_id=task.session_id,
                    turn_id=task.turn_id,
                    goal=task.goal,
                    parameters=dict(task.tool_arguments),
                    metadata={
                        "confirmation_state": task.confirmation_state,
                        "parent_task_id": task.parent_task_id or identity_ctx.get("parent_task_id", ""),
                        "step_id": task.step_id or identity_ctx.get("step_id", ""),
                        "plan_id": identity_ctx.get("plan_id", ""),
                        "plan_version": identity_ctx.get("plan_version", ""),
                        "attempt_id": attempt_id,
                        "approval_id": task.execution_context.get("approved_approval_id"),
                        "session_id": task.session_id,
                    },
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
                identity = task.input_context if isinstance(task.input_context, dict) else {}
                missing_fields = []
                if not (task.parent_task_id and str(task.parent_task_id).strip()):
                    missing_fields.append("parent_task_id")
                if not (task.step_id and str(task.step_id).strip()):
                    missing_fields.append("step_id")
                if not (task.tool_name and str(task.tool_name).strip()):
                    missing_fields.append("tool_name")
                if not (attempt_id and str(attempt_id).strip()):
                    missing_fields.append("attempt_id")
                if not str(identity.get("plan_id") or "").strip():
                    missing_fields.append("plan_id")
                if not str(identity.get("plan_version") or "").strip():
                    missing_fields.append("plan_version")

                if missing_fields:
                    err_msg = (
                        f"Missing required canonical execution identity for step '{task_id}': "
                        f"{', '.join(missing_fields)}"
                    )
                    logger.warning(f"[DeterministicScheduler] Rejecting unauthenticated/legacy step dispatch: {err_msg}")
                    res = ActionResult.execution_failure(
                        action=task.tool_name or task.goal,
                        error=err_msg,
                        error_type="ValidationError",
                        task_id=task_id,
                    )
                    res["error_code"] = "MISSING_CANONICAL_IDENTITY"
                    tool_exec_ms += (time.monotonic() - t_tool_start) * 1000.0
                else:
                    try:
                        from contracts.agents.execution import StepExecutionRequest, ExecutionOutcome
                        from agents.execution_agent import ExecutorContext
                        parent_state = store.get_canonical_task(task.parent_task_id) if task.parent_task_id else None
                        latest_plan = store.get_latest_task_plan(task.parent_task_id) if task.parent_task_id else None
                        identity_ok = True
                        identity_err = ""
                        if parent_state is not None:
                            if parent_state.session_id and task.session_id and parent_state.session_id != task.session_id:
                                identity_ok = False
                                identity_err = f"Session mismatch: parent '{parent_state.session_id}' != child '{task.session_id}'"
                            elif parent_state.status in ("CANCELLED", "FAILED", "COMPLETED", "EXPIRED", "PARTIALLY_COMPLETED"):
                                identity_ok = False
                                identity_err = f"Parent task '{task.parent_task_id}' is already {parent_state.status}"
                        if identity_ok and task.parent_task_id:
                            ok_elig, elig_reason = self._is_step_plan_eligible(task)
                            if not ok_elig:
                                identity_ok = False
                                identity_err = f"Plan fenced or superseded before execution: {elig_reason}"
                        if identity_ok and latest_plan is not None:
                            if str(identity.get("plan_id")) != str(latest_plan.get("plan_id")) or str(identity.get("plan_version")) != str(latest_plan.get("version")):
                                identity_ok = False
                                identity_err = (
                                    f"Stale or mismatched plan identity ({identity.get('plan_id')} v{identity.get('plan_version')}) "
                                    f"vs active ({latest_plan.get('plan_id')} v{latest_plan.get('version')})"
                                )
                        if not identity_ok:
                            res = ActionResult.execution_failure(
                                action=task.tool_name or task.goal,
                                error=identity_err,
                                error_type="IdentityConsistencyError",
                                task_id=task_id,
                            )
                            res["error_code"] = "IDENTITY_CONSISTENCY_ERROR"
                            tool_exec_ms += (time.monotonic() - t_tool_start) * 1000.0
                        else:
                            assigned = StepExecutionRequest(
                                task_id=task_id, step_id=task.step_id, attempt_id=attempt_id,
                                plan_id=str(identity["plan_id"]), plan_version=str(identity["plan_version"]),
                                tool_name=task.tool_name, parameters=cleaned_params,
                                timeout_seconds=max(1.0, task.timeout), cancellation_deadline=time.time() + task.timeout,
                                session_id=task.session_id, correlation_id=identity.get("correlation_id", task.parent_task_id),
                                metadata={
                                    "parent_task_id": task.parent_task_id,
                                    "step_id": task.step_id,
                                    "turn_id": task.turn_id,
                                    "session_id": task.session_id,
                                    "plan_id": str(identity["plan_id"]),
                                    "plan_version": str(identity["plan_version"]),
                                    "attempt_id": attempt_id,
                                    "approval_id": task.execution_context.get("approved_approval_id"),
                                },
                            )
                            # Collect verified predecessor outputs for dependent step placeholder substitution
                            prereq_outputs: Dict[str, Any] = {}
                            verified_obs: List[Dict[str, Any]] = []
                            for dep_tid in (task.dependencies or []):
                                dep_node = None
                                with self._lock:
                                    dep_node = self._tasks.get(dep_tid)
                                dep_res = getattr(dep_node, "result", None) if dep_node is not None else None
                                if dep_node is not None and dep_res is not None:
                                    dep_data = getattr(dep_res, "data", None)
                                    dep_sid = str(getattr(dep_node, "step_id", None) or dep_tid)
                                    # Only pass predecessor outputs once verified (or explicitly completed read-only)
                                    if getattr(dep_res, "verified", False) or dep_node.status == TaskStatus.COMPLETED:
                                        if isinstance(dep_data, dict):
                                            for dk, dv in dep_data.items():
                                                prereq_outputs.setdefault(dk, dv)
                                                prereq_outputs[f"{dep_sid}.{dk}"] = dv
                                            prereq_outputs[f"{dep_sid}.output"] = (
                                                dep_data.get("output")
                                                or dep_data.get("result")
                                                or dep_data.get("summary")
                                                or dep_data
                                            )
                                        else:
                                            prereq_outputs[f"{dep_sid}.output"] = dep_data
                                        verified_obs.append({
                                            "step_id": dep_sid,
                                            "task_id": dep_tid,
                                            "verified": bool(getattr(dep_res, "verified", False)),
                                            "data": dep_data,
                                        })

                            self.execution_agent._registry = self.tool_calling_layer.registry
                            store.set_step_activity(task.parent_task_id, task.step_id, "executing", task.tool_name)
                            if _safety_ctrl is not None:
                                _safety_ctrl.enter_in_flight(task.parent_task_id or task_id)
                            try:
                                report = self.execution_agent.execute_step(
                                    assigned, context=ExecutorContext(
                                        task_id=task_id,
                                        step_id=task.step_id,
                                        attempt_id=attempt_id,
                                        plan_id=str(identity["plan_id"]),
                                        plan_version=str(identity["plan_version"]),
                                        assigned_step=assigned.model_dump(mode="json"),
                                        prerequisite_outputs=prereq_outputs,
                                        verified_observations=verified_obs,
                                        deadline=time.time() + max(1.0, float(task.timeout)),
                                        session_id=task.session_id,
                                        correlation_id=identity.get("correlation_id", task.parent_task_id),
                                        metadata={
                                            "parent_task_id": task.parent_task_id,
                                            "step_id": task.step_id,
                                            "plan_id": str(identity["plan_id"]),
                                            "plan_version": str(identity["plan_version"]),
                                            "attempt_id": attempt_id,
                                            "approval_id": task.execution_context.get("approved_approval_id"),
                                            "session_id": task.session_id,
                                            "safety_lease_id": _safety_lease_id,
                                        },
                                    ),
                                    calling_layer=self.tool_calling_layer, cancellation_token=task.cancellation_token,
                                    current_task_id=task_id, known_plan_versions={str(identity["plan_version"])},
                                )
                            finally:
                                if _safety_ctrl is not None:
                                    _safety_ctrl.exit_in_flight(task.parent_task_id or task_id)
                                if _safety_ctrl is not None and _safety_lease_id:
                                    _safety_ctrl.mark_executor_quiesced(_safety_lease_id, pending_operations=0)
                                    _safety_ctrl.release_execution_lease(_safety_lease_id)
                            store.persist_lifecycle_event(task.parent_task_id, "EXECUTION_REPORT", {
                                **identity, "child_task_id": task_id, "report": report.to_dict(),
                            })
                            res = report.to_action_result()
                            tool_exec_ms += (time.monotonic() - t_tool_start) * 1000.0
                    except CancellationError as ce:
                        tool_exec_ms += (time.monotonic() - t_tool_start) * 1000.0
                        res = ActionResult.execution_failure(
                            action=task.tool_name or task.goal,
                            error=str(ce),
                            error_type="CancelledError",
                            task_id=task_id,
                        )
                        res["retryable"] = False
                    except Exception as exc:
                        tool_exec_ms += (time.monotonic() - t_tool_start) * 1000.0
                        res = ActionResult.execution_failure(
                            action=task.tool_name or task.goal,
                            error=str(exc),
                            error_type=type(exc).__name__,
                            task_id=task_id,
                        )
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

                # Check for WAITING_FOR_CONFIRMATION: Halt attempt cleanly & never busy-wait or retry!
                exec_status_str = str(res.get("execution_status") or res.get("status") or "").upper()
                is_waiting_approval = (
                    exec_status_str in ("WAITING_FOR_CONFIRMATION", "WAITING_USER")
                    or str(res.get("error_code") or "").upper() == "CONFIRMATION_REQUIRED"
                )
                if is_waiting_approval:
                    break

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

                # Explicit retryable vs non-retryable failure classification (no blind retries)
                non_retryable_errors = {
                    "SecurityPermissionDenied",
                    "SecurityViolationError",
                    "InvalidArgumentsError",
                    "InvalidTargetError",
                    "InvalidParameterError",
                    "ValidationError",
                    "ValueError",
                    "MissingInputError",
                    "CapabilityUnavailableError",
                    "UnsupportedCapabilityError",
                    "AppLaunchError",
                    "NoUsableCDPSession",
                    "CHROME_EXECUTABLE_NOT_FOUND",
                    "DEFAULT_USER_DATA_DIR_FORBIDDEN",
                    "PROFILE_SELECTION_REQUIRED",
                    "CancelledError",
                    "ToolNotFoundError",
                    "UnknownToolError",
                    "UnknownOperationError",
                    "UNKNOWN_CONTACT",
                    "ConfirmationRequiredError",
                    "IdentityConsistencyError",
                    "TaskMismatchError",
                    "StaleObservationError",
                    "ApprovalBindingMismatchError",
                    "ApprovalRejectedError",
                    "ApprovalExpiredError",
                    "AttributeError",
                    "TypeError",
                    "KeyError",
                    "NameError",
                    "IndexError",
                    "UnboundLocalError",
                    "ImportError",
                    "NotImplementedError",
                    "AssertionError",
                    "InternalError",
                    "SafetyStoppedError",
                    "UserTakeoverError",
                }
                if (
                    res.error_type in non_retryable_errors
                    or res.get("retryable") is False
                    or attempt > max_retries
                    or (_safety_ctrl is not None and _safety_ctrl.is_emergency_stopped)
                ):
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
                    store = self._get_task_store()
                    if task.status == TaskStatus.WAITING_FOR_CONFIRMATION:
                        c_status = "SUSPENDED_WAITING_APPROVAL"
                    elif task.status == TaskStatus.COMPLETED:
                        c_status = "COMPLETED"
                    elif task.status == TaskStatus.CANCELLED:
                        c_status = "CANCELLED"
                    else:
                        c_status = "FAILED"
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

            # 6. Release worker telemetry slot, clean up in-flight status, and trigger downstream evaluation
            self._release_worker_slot(assigned_worker_id)
            with self._lock:
                self._in_flight_tasks.discard(task_id)
                self._active_futures.pop(task_id, None)
            if task.parent_task_id and not self.has_in_flight_for_parent(task.parent_task_id):
                self._notify_settlement_waiters(task.parent_task_id)

            if graph_id:
                self._evaluate_and_dispatch(graph_id)

            if _ctx_scope is not None:
                try:
                    _ctx_scope.__exit__(None, None, None)
                except Exception:
                    pass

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
            try:
                verified_res = self._verify_assigned_step(task, res)
            except CancellationError:
                # Preserve OUTCOME_UNKNOWN if verification was interrupted by safety stop or cancellation
                verified_res = res
            if verified_res.verified and verified_res.verification_status == VerificationStatus.VERIFIED.value:
                task.result = verified_res
                task.transition_to(TaskStatus.COMPLETED, force=True)
                self._emit_event(SystemEventType.STEP_VERIFICATION_COMPLETED, task, {"status": "VERIFIED"})
                self._emit_event(SystemEventType.VERIFICATION, task, {"status": "VERIFIED"})
                self._emit_event(SystemEventType.TASK_COMPLETED, task, {"result": verified_res.to_dict()})
                self._record_task_termination(task, verified_res)
                self._persist_verified_artifact(task, verified_res)
                if graph_id:
                    self._sync_parent_after_step_change(graph_id)
                return
            else:
                task.result = verified_res
                err_msg = "Execution outcome uncertain and could not be verified by read-only probe"
                task.transition_to(TaskStatus.OUTCOME_UNKNOWN, reason=err_msg, force=True)
                task.error = err_msg
                task.error_type = "OutcomeUnknownError"
                self._emit_event(SystemEventType.STEP_VERIFICATION_INCONCLUSIVE, task, {"outcome": "INCONCLUSIVE"})
                self._emit_event(SystemEventType.TASK_RECOVERY_REQUIRED, task, {"reason": "OUTCOME_UNKNOWN_UNVERIFIED"})
                self._record_task_termination(task, verified_res)
                if graph_id:
                    self._propagate_dependency_failure(graph_id, task.task_id, "FAILED", task.error)
                    self._sync_parent_after_step_change(graph_id)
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
            if graph_id:
                self._sync_parent_after_step_change(graph_id)

        elif str(res.get("execution_status") or res.get("status") or "").upper() in ("WAITING_FOR_CONFIRMATION", "WAITING_USER"):
            meta = dict(res.get("metadata") or {})
            data = dict(res.get("data") or {}) if isinstance(res.get("data"), dict) else {}
            approval_id = meta.get("approval_id") or data.get("approval_id")
            confirmation_id = meta.get("confirmation_id") or data.get("confirmation_id")
            task.result = res
            task.confirmation_state = "PENDING"
            if approval_id:
                task.execution_context["pending_approval_id"] = approval_id
            if confirmation_id:
                task.execution_context["confirmation_id"] = confirmation_id
            task.transition_to(TaskStatus.WAITING_FOR_CONFIRMATION, reason=res.get("message") or "Awaiting user approval", force=True)
            self._emit_event(SystemEventType.PERMISSION_REQUIRED, task, {
                "prompt": res.get("message") or res.get("error") or "Approval required",
                "approval_id": approval_id,
                "confirmation_id": confirmation_id,
                "parent_task_id": task.parent_task_id,
                "step_id": task.step_id,
            })
            if task.parent_task_id:
                try:
                    store = self._get_task_store()
                    store.set_step_activity(task.parent_task_id, task.step_id, "waiting_for_approval", task.tool_name)
                    store.persist_lifecycle_event(task.parent_task_id, "STEP_WAITING_APPROVAL", {
                        **(task.input_context if isinstance(task.input_context, dict) else {}),
                        "child_task_id": task.task_id,
                        "step_id": task.step_id,
                        "tool_name": task.tool_name,
                        "approval_id": approval_id,
                        "confirmation_id": confirmation_id,
                        "prompt": res.get("message") or res.get("error") or "",
                    })
                except Exception as st_err:
                    logger.debug(f"[Scheduler] Step waiting persistence notice: {st_err}")
            if graph_id:
                self._sync_parent_after_step_change(graph_id)
                self._evaluate_and_dispatch(graph_id)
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
        if graph_id and task.status != TaskStatus.WAITING_FOR_CONFIRMATION:
            self._sync_parent_after_step_change(graph_id)

    def _verify_assigned_step(self, task, result):
        if not task.parent_task_id:
            return self.verifier_agent.verify_task(task, result)
        from contracts.agents.execution import StepExecutionReport
        from contracts.agents.verification import VerificationLevel, VerificationRequest
        identity = task.input_context
        report = StepExecutionReport.from_action_result(result, task.task_id, task.step_id, task.attempt_id)
        req_ctx = task.input_context if isinstance(task.input_context, dict) else {}
        expected_post = list(req_ctx.get("expected_postconditions") or [])
        ver_level = VerificationLevel.LEVEL_2
        try:
            ver_reg = getattr(self.verifier_agent, "registry", None)
            verifier_obj = ver_reg.get_verifier(task.tool_name) if ver_reg else None
            if verifier_obj is not None and verifier_obj.__class__.__name__ == "ReadOnlyPayloadVerifier":
                ver_level = VerificationLevel.LEVEL_1
        except Exception:
            ver_level = VerificationLevel.LEVEL_2
        request = VerificationRequest(
            task_id=task.task_id, step_id=task.step_id, attempt_id=task.attempt_id,
            plan_id=str(identity["plan_id"]),
            plan_version=str(identity["plan_version"]),
            tool_name=task.tool_name, execution_report=report, original_objective=task.goal,
            domain=task.tool_name.split(".")[0],
            verification_level=ver_level,
            expected_postconditions=expected_post,
            metadata={"parameters": task.tool_arguments, "parent_task_id": task.parent_task_id},
        )
        self._get_task_store().set_step_activity(task.parent_task_id, task.step_id, "verifying", task.tool_name)
        verification = self.verifier_agent.verify(request, cancellation_token=task.cancellation_token)
        task.verification = verification.to_dict()
        self._get_task_store().persist_lifecycle_event(task.parent_task_id, "VERIFICATION_REPORT", {
            **identity, "child_task_id": task.task_id, "report": verification.to_dict(),
        })
        return verification.to_action_result(result)

    def _persist_verified_artifact(self, task: Task, res: ActionResult) -> None:
        """Persists verified artifacts to TaskStateStore if available."""
        try:
            store = self._get_task_store()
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
                if not dep.is_terminal and dep.status != TaskStatus.OUTCOME_UNKNOWN:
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
                self._get_task_store().set_step_activity(task.parent_task_id, task.step_id, None)
                self._get_task_store().persist_lifecycle_event(task.parent_task_id, "STEP_RESULT", {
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

    def _ensure_pending_approval_for_step(self, task: Task) -> Optional[str]:
        """Creates or retrieves a durable ApprovalManager record for a gated step before suspension."""
        try:
            from security.approval_manager import ApprovalManager, get_approval_manager
            am = None
            tcl = getattr(self, "tool_calling_layer", None)
            if tcl is not None and callable(getattr(tcl, "_get_approval_manager", None)):
                candidate = tcl._get_approval_manager()
                if isinstance(candidate, ApprovalManager):
                    am = candidate
            if am is None:
                am = get_approval_manager()
            identity = task.input_context if isinstance(task.input_context, dict) else {}
            clean_params = {
                k: v for k, v in (task.tool_arguments or {}).items()
                if not str(k).startswith("_") and k not in ("capability", "attempt_id")
            }
            tool_name = task.tool_name or task.goal or "unknown_tool"
            eff_op = tool_name.split(".", 1)[1] if "." in tool_name else tool_name
            eff_res = str(
                clean_params.get("path")
                or clean_params.get("file_path")
                or clean_params.get("source_path")
                or clean_params.get("target")
                or clean_params.get("contact")
                or clean_params.get("contact_name")
                or tool_name
            )
            prompt = f"Approval required to execute '{tool_name}'."
            risk_lvl = (
                "DANGEROUS"
                if str(getattr(task, "permission_level", "")).upper() == "DANGEROUS"
                else "CONFIRMATION_REQUIRED"
            )
            appr_id = am.create_pending_approval(
                task_id=task.task_id,
                session_id=task.session_id or "default_session",
                turn_id=task.turn_id or "turn_0",
                agent_identity=getattr(task, "assigned_agent", None) or "ExecutionAgent",
                tool_name=tool_name,
                operation=eff_op,
                canonical_resource_id=eff_res,
                arguments=clean_params,
                human_preview_text=prompt,
                risk_level=risk_lvl,
                parent_task_id=str(task.parent_task_id or identity.get("parent_task_id") or ""),
                step_id=str(task.step_id or identity.get("step_id") or ""),
                plan_id=str(identity.get("plan_id") or ""),
                plan_version=str(identity.get("plan_version") or ""),
                attempt_id=str(getattr(task, "attempt_id", "") or ""),
                request_id=str(identity.get("correlation_id") or ""),
            )
            task.execution_context["pending_approval_id"] = appr_id
            task.confirmation_state = "PENDING"
            if task.parent_task_id:
                store = self._get_task_store()
                store.set_step_activity(task.parent_task_id, task.step_id, "waiting_for_approval", tool_name)
                store.persist_lifecycle_event(task.parent_task_id, "STEP_WAITING_APPROVAL", {
                    **identity,
                    "child_task_id": task.task_id,
                    "step_id": task.step_id,
                    "tool_name": tool_name,
                    "approval_id": appr_id,
                    "prompt": prompt,
                })
            return appr_id
        except Exception as exc:
            logger.debug(f"[Scheduler] _ensure_pending_approval_for_step notice: {exc}")
            return None

    def _sync_parent_after_step_change(self, graph_id: str) -> None:
        """
        Aggregates multi-step child execution/waiting state cleanly onto canonical parent task:
        - If waiting steps exist alongside actively running/ready steps -> parent remains RUNNING.
        - If waiting steps exist and NO other steps can run/complete without user approval -> parent transitions RUNNING -> WAITING_FOR_USER.
        - Never touches terminal or OUTCOME_UNKNOWN parent states.
        """
        with self._lock:
            graph = self._graphs.get(graph_id)
            if not graph:
                return
            if graph_id in self._fenced_graph_ids:
                return
            graph_task_ids = self._graph_to_tasks.get(graph_id, set())
            tasks = [self._tasks[tid] for tid in graph_task_ids if tid in self._tasks]
            if not tasks:
                return
            parent_ids = {t.parent_task_id for t in tasks if getattr(t, "parent_task_id", None) and t.parent_task_id not in self._fenced_parents}
            if not parent_ids:
                return

            waiting_steps = [t for t in tasks if t.status == TaskStatus.WAITING_FOR_CONFIRMATION]
            active_steps = [
                t for t in tasks
                if (
                    t.task_id in self._in_flight_tasks
                    or t.status in (TaskStatus.READY, TaskStatus.EXECUTING, TaskStatus.VERIFYING, TaskStatus.WAITING_FOR_RESOURCE)
                )
            ]
            # Check if any WAITING_FOR_DEPENDENCY step could become ready right now (all its deps COMPLETED)
            unblocked_waiting_deps = [
                t for t in tasks
                if t.status in (TaskStatus.RECEIVED, TaskStatus.CLASSIFIED, TaskStatus.PLANNING, TaskStatus.WAITING_FOR_DEPENDENCY)
                and all(
                    self._tasks.get(d) and self._tasks[d].status == TaskStatus.COMPLETED
                    for d in (t.dependencies or [])
                )
            ]
            can_progress_now = bool(active_steps or unblocked_waiting_deps)

        from events.state import emit_event
        store = self._get_task_store()
        for pid in parent_ids:
            parent = store.get_canonical_task(pid)
            if not parent or parent.status in ("CANCELLED", "COMPLETED", "FAILED", "EXPIRED", "PARTIALLY_COMPLETED", "OUTCOME_UNKNOWN"):
                continue
            waiting_summary = [
                {
                    "child_task_id": t.task_id,
                    "step_id": t.step_id,
                    "tool_name": t.tool_name,
                    "approval_id": t.execution_context.get("pending_approval_id"),
                }
                for t in waiting_steps
                if t.parent_task_id == pid
            ]
            if waiting_summary and not can_progress_now and parent.status in ("RUNNING", "RECOVERING"):
                first_wait = waiting_summary[0]
                ok, _, _ = store.transition_canonical_task(
                    task_id=pid,
                    to_state="WAITING_FOR_USER",
                    from_state=parent.status,
                    reason=f"Awaiting human approval for step '{first_wait['step_id'] or first_wait['tool_name']}'",
                    updates={
                        "waiting_reason": f"Awaiting approval for {first_wait['tool_name'] or 'action'}",
                        "pending_question": f"Approval required for {first_wait['tool_name'] or 'action'}",
                        "waiting_since": time.time(),
                        "resumable": True,
                        "active_tool": first_wait["tool_name"],
                        "variables": {
                            **(parent.variables or {}),
                            "waiting_approvals": waiting_summary,
                        },
                    },
                )
                if ok:
                    store.persist_lifecycle_event(pid, "WAITING_APPROVAL", {
                        "parent_task_id": pid,
                        "waiting_approvals": waiting_summary,
                        "approval_id": first_wait.get("approval_id"),
                        "step_id": first_wait.get("step_id"),
                    })
                    emit_event("WAITING_APPROVAL", {
                        "task_id": pid,
                        "parent_task_id": pid,
                        "step_id": first_wait.get("step_id"),
                        "approval_id": first_wait.get("approval_id"),
                        "tool_name": first_wait.get("tool_name"),
                    })
            elif waiting_summary and can_progress_now and parent.status == "RUNNING":
                store.persist_lifecycle_event(pid, "WAITING_APPROVAL", {
                    "parent_task_id": pid,
                    "waiting_approvals": waiting_summary,
                    "approval_id": waiting_summary[0].get("approval_id"),
                    "step_id": waiting_summary[0].get("step_id"),
                    "concurrent_steps_running": True,
                })
                emit_event("WAITING_APPROVAL", {
                    "task_id": pid,
                    "parent_task_id": pid,
                    "step_id": waiting_summary[0].get("step_id"),
                    "approval_id": waiting_summary[0].get("approval_id"),
                    "tool_name": waiting_summary[0].get("tool_name"),
                    "concurrent_steps_running": True,
                })

    def _sync_parent_after_resumption(self, graph_id: str, resumed_task: Task) -> None:
        """Transitions parent back from WAITING_FOR_USER -> RUNNING when a suspended step is approved."""
        pid = getattr(resumed_task, "parent_task_id", None)
        if not pid:
            return
        try:
            store = self._get_task_store()
            parent = store.get_canonical_task(pid)
            if not parent:
                return
            if parent.status == "WAITING_FOR_USER":
                store.transition_canonical_task(
                    task_id=pid,
                    to_state="RUNNING",
                    from_state="WAITING_FOR_USER",
                    reason=f"Approval granted; resuming step '{resumed_task.step_id or resumed_task.task_id}'",
                    updates={
                        "waiting_reason": None,
                        "pending_question": None,
                        "waiting_since": None,
                        "active_tool": resumed_task.tool_name,
                    },
                )
            store.set_step_activity(pid, resumed_task.step_id, "executing", resumed_task.tool_name)
        except Exception as exc:
            logger.debug(f"[Scheduler] _sync_parent_after_resumption notice: {exc}")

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
            all_terminal = len(tasks) > 0 and all(
                (t.is_terminal or t.status == TaskStatus.OUTCOME_UNKNOWN) for t in tasks
            )
            all_recorded = all(t.task_id in g_res.task_results for t in tasks)

            if all_terminal and all_recorded:
                if g_res.completed_at is None:
                    g_res.completed_at = time.time()
                    g_res.duration_ms = (g_res.completed_at - g_res.started_at) * 1000.0

                    if g_res.failed_tasks:
                        g_res.status = "FAILED"
                    elif any(t.status == TaskStatus.OUTCOME_UNKNOWN for t in tasks):
                        g_res.status = "OUTCOME_UNKNOWN"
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
                    if not any(
                        t.status in (TaskStatus.OUTCOME_UNKNOWN, TaskStatus.WAITING_FOR_CONFIRMATION)
                        for t in tasks
                    ):
                        self._terminal_graph_order[graph_id] = g_res.completed_at
                        self._terminal_graph_order.move_to_end(graph_id)
                        self._sweep_retired_graphs_locked(keep_recent=self._max_retained_terminal_graphs)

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

        agent_state_map = {
            SystemEventType.STEP_EXECUTION_REQUESTED: "ASSIGNED",
            SystemEventType.STEP_EXECUTION_STARTED: "EXECUTING",
            SystemEventType.STEP_VERIFICATION_STARTED: "VERIFYING",
            SystemEventType.TASK_COMPLETED: "IDLE",
            SystemEventType.TASK_FAILED: "IDLE",
            SystemEventType.TASK_CANCELLED: "IDLE",
        }
        mapped_agent_status = agent_state_map.get(event_type)
        if mapped_agent_status:
            try:
                from events.state import emit_event
                emit_event("AGENT_STATE", {
                    "role": "ExecutionAgent",
                    "agent_id": "ExecutionAgent",
                    "status": mapped_agent_status,
                    "state": mapped_agent_status,
                    "task_id": task.task_id,
                    "action": task.tool_name or task.goal,
                })
            except Exception:
                pass
