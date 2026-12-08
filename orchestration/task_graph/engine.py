"""
Canonical TaskGraph Execution Engine for Sam Phase C Orchestration.

Manages the lifecycle of a TaskGraph:
- Registers and validates graphs
- Calculates READY tasks whose prerequisites are satisfied
- Tracks BLOCKED tasks waiting on prerequisites
- Tracks ACTIVE (assigned / executing / verifying) tasks
- Unlocks dependent tasks upon prerequisite completion
- Handles task failures and downstream cancellation/skipping
- Enforces strict state transitions and cancellation
- Aggregates structured TaskResults and artifacts
- Emits structured observability events
"""

from __future__ import annotations

import time
import threading
from typing import Dict, List, Optional, Set, Any

from logs.logger import logger
from events.state import emit_event
from contracts.task_graph import (
    TaskNode,
    TaskGraphContract,
    TaskDependency,
    TaskCondition,
    TaskStatus,
    TaskPriority,
    TaskResult,
    TaskArtifact,
    VerificationResult,
)
from orchestration.task_graph.validator import TaskGraphValidator, PlanValidationError


class TaskGraphEngine:
    """
    Control-plane execution controller for a single TaskGraph.
    Pure state & dependency management — does NOT directly execute tools.
    """

    def __init__(
        self,
        graph: Optional[TaskGraphContract] = None,
        validator: Optional[TaskGraphValidator] = None,
    ):
        self._validator = validator or TaskGraphValidator()
        self._lock = threading.RLock()
        self.graph: Optional[TaskGraphContract] = None
        self._tasks: Dict[str, TaskNode] = {}
        self._dependencies: Dict[str, Set[str]] = {}  # task_id -> set of prerequisite task_ids
        self._dependents: Dict[str, Set[str]] = {}    # task_id -> set of downstream task_ids
        self._results: Dict[str, TaskResult] = {}
        self._is_cancelled = False
        self.created_at = time.time()
        self.completed_at: Optional[float] = None

        if graph is not None:
            self.register_graph(graph)

    def register_graph(self, graph: TaskGraphContract) -> None:
        """Registers and validates a new TaskGraph, initializing task states."""
        with self._lock:
            # Step 1: Validate graph contracts
            self._validator.validate_graph(graph)

            self.graph = graph
            self._tasks.clear()
            self._dependencies.clear()
            self._dependents.clear()
            self._results.clear()
            self._is_cancelled = False

            for task in graph.tasks:
                self._tasks[task.task_id] = task
                self._dependencies[task.task_id] = set()
                self._dependents[task.task_id] = set()

            for task in graph.tasks:
                for dep in task.dependencies:
                    dep_id = dep.task_id
                    self._dependencies[task.task_id].add(dep_id)
                    if dep_id in self._dependents:
                        self._dependents[dep_id].add(task.task_id)

            # Initialize states: tasks without dependencies are READY; others are BLOCKED
            for task in self._tasks.values():
                prereqs = self._dependencies.get(task.task_id, set())
                if not prereqs:
                    task.status = TaskStatus.READY
                    emit_event("TASK_READY", {
                        "task_id": task.task_id,
                        "goal_id": task.goal_id,
                        "workflow_type": task.workflow_type.value,
                        "operation": task.operation,
                        "priority": task.priority,
                    })
                else:
                    task.status = TaskStatus.BLOCKED
                    emit_event("TASK_BLOCKED", {
                        "task_id": task.task_id,
                        "goal_id": task.goal_id,
                        "prerequisites": list(prereqs),
                    })

            emit_event("PLAN_VALIDATED", {
                "graph_id": graph.graph_id,
                "goal_id": graph.goal_id,
                "task_count": len(graph.tasks),
            })
            logger.info(
                f"[TaskGraphEngine] Graph '{graph.graph_id}' registered with {len(graph.tasks)} tasks. "
                f"Initial ready tasks: {[t.task_id for t in self.get_ready_tasks()]}"
            )

    def get_task(self, task_id: str) -> Optional[TaskNode]:
        with self._lock:
            return self._tasks.get(task_id)

    def get_all_tasks(self) -> List[TaskNode]:
        with self._lock:
            return list(self._tasks.values())

    def get_ready_tasks(self) -> List[TaskNode]:
        """
        Returns all unassigned tasks whose prerequisite dependencies are COMPLETED.
        Sorted deterministically by priority (lower number = higher priority), then created_at.
        """
        with self._lock:
            if self._is_cancelled:
                return []

            ready_tasks: List[TaskNode] = []
            for task_id, task in self._tasks.items():
                if task.status not in (TaskStatus.READY, TaskStatus.QUEUED):
                    continue

                prereqs = self._dependencies.get(task_id, set())
                all_satisfied = True
                for pid in prereqs:
                    ptask = self._tasks.get(pid)
                    if not ptask or ptask.status != TaskStatus.COMPLETED:
                        all_satisfied = False
                        break

                if all_satisfied:
                    ready_tasks.append(task)

            # Sort by priority, then created_at
            ready_tasks.sort(key=lambda t: (t.priority, t.created_at))
            return ready_tasks

    def get_blocked_tasks(self) -> List[TaskNode]:
        with self._lock:
            return [t for t in self._tasks.values() if t.status == TaskStatus.BLOCKED]

    def get_active_tasks(self) -> List[TaskNode]:
        with self._lock:
            return [t for t in self._tasks.values() if t.is_active]

    def mark_task_assigned(self, task_id: str, agent_id: str) -> None:
        """Marks a task as ASSIGNED to a worker agent."""
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            task.assigned_agent = agent_id
            task.transition_to(TaskStatus.ASSIGNED)
            emit_event("TASK_ASSIGNED", {
                "task_id": task.task_id,
                "goal_id": task.goal_id,
                "agent_id": agent_id,
                "operation": task.operation,
            })

    def mark_task_status(self, task_id: str, new_status: TaskStatus, reason: Optional[str] = None) -> None:
        """Transitions a task status with invariant checking."""
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            task.transition_to(new_status, reason=reason)

    def handle_task_completion(self, task_id: str, result: TaskResult) -> List[TaskNode]:
        """
        Processes successful task completion:
        1. Records result on TaskNode.
        2. Sets TaskStatus.COMPLETED.
        3. Reevaluates dependent tasks; unlocks newly executable tasks from BLOCKED -> READY.
        4. Returns list of newly READY tasks.
        """
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                logger.warning(f"[TaskGraphEngine] Completion reported for unknown task '{task_id}'")
                return []

            if task.status == TaskStatus.CANCELLED:
                logger.info(f"[TaskGraphEngine] Ignoring completion for cancelled task '{task_id}'")
                return []

            task.result = result
            target_status = result.status if isinstance(result.status, TaskStatus) else TaskStatus(str(result.status))
            task.transition_to(target_status)
            self._results[task_id] = result

            if target_status == TaskStatus.COMPLETED:
                emit_event("TASK_COMPLETED", task.to_dict())
                logger.info(f"[TaskGraphEngine] Task '{task_id}' COMPLETED. Checking dependents...")

                # Unlock dependents
                newly_ready: List[TaskNode] = []
                downstream_ids = self._dependents.get(task_id, set())

                for did in downstream_ids:
                    dtask = self._tasks.get(did)
                    if not dtask or dtask.status != TaskStatus.BLOCKED:
                        continue

                    # Check all prerequisites for dtask
                    prereqs = self._dependencies.get(did, set())
                    all_met = True
                    for pid in prereqs:
                        pt = self._tasks.get(pid)
                        if not pt or pt.status != TaskStatus.COMPLETED:
                            all_met = False
                            break

                    if all_met:
                        dtask.transition_to(TaskStatus.READY)
                        newly_ready.append(dtask)
                        emit_event("TASK_READY", {
                            "task_id": dtask.task_id,
                            "goal_id": dtask.goal_id,
                            "unlocked_by": task_id,
                        })
                        logger.info(f"[TaskGraphEngine] Unlocked dependent task '{did}' -> READY")

                # Check if all tasks in graph reached terminal state
                if self.is_terminal():
                    self.completed_at = time.time()
                    goal_id = self.graph.goal_id if self.graph else ""
                    if self.is_completed():
                        emit_event("GOAL_COMPLETED", {"goal_id": goal_id, "duration_s": self.completed_at - self.created_at})
                    elif self.has_failures():
                        emit_event("GOAL_PARTIAL" if any(t.status == TaskStatus.COMPLETED for t in self._tasks.values()) else "GOAL_FAILED", {"goal_id": goal_id})

                newly_ready.sort(key=lambda t: (t.priority, t.created_at))
                return newly_ready

            elif target_status in (TaskStatus.FAILED, TaskStatus.CANCELLED):
                # Cascade failure to downstream tasks
                self.handle_task_failure(task_id, error=result.error or "Task failed")
                return []

            elif target_status == TaskStatus.WAITING_FOR_USER:
                emit_event("TASK_WAITING_FOR_USER", {
                    "task_id": task.task_id,
                    "goal_id": task.goal_id,
                    "details": result.result,
                })
                return []

            return []

    def handle_task_failure(
        self,
        task_id: str,
        error: str,
        error_type: Optional[str] = None,
        can_retry: bool = False,
    ) -> None:
        """
        Processes task failure:
        1. Records failure and error.
        2. Sets TaskStatus.FAILED.
        3. Cascades failure / skipping to downstream tasks that strictly depend on it.
        """
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return

            task.error = error
            task.result = TaskResult(
                task_id=task_id,
                goal_id=task.goal_id,
                status=TaskStatus.FAILED,
                error=error,
                error_type=error_type,
            )
            task.transition_to(TaskStatus.FAILED, reason=error)
            self._results[task_id] = task.result
            emit_event("TASK_FAILED", {
                "task_id": task_id,
                "goal_id": task.goal_id,
                "error": error,
                "error_type": error_type,
            })
            logger.error(f"[TaskGraphEngine] Task '{task_id}' FAILED: {error}")

            # Cascade skip to downstream dependent tasks
            self._cascade_skip(task_id, reason=f"Prerequisite '{task_id}' failed: {error}")

            if self.is_terminal():
                self.completed_at = time.time()
                goal_id = self.graph.goal_id if self.graph else ""
                has_success = any(t.status == TaskStatus.COMPLETED for t in self._tasks.values())
                emit_event("GOAL_PARTIAL" if has_success else "GOAL_FAILED", {"goal_id": goal_id})

    def _cascade_skip(self, failed_task_id: str, reason: str) -> None:
        """Recursively marks all downstream dependents as SKIPPED/FAILED."""
        downstream = list(self._dependents.get(failed_task_id, set()))
        for did in downstream:
            dtask = self._tasks.get(did)
            if dtask and not dtask.is_terminal:
                dtask.error = reason
                dtask.transition_to(TaskStatus.SKIPPED, reason=reason)
                self._results[did] = TaskResult(
                    task_id=did,
                    goal_id=dtask.goal_id,
                    status=TaskStatus.SKIPPED,
                    error=reason,
                )
                emit_event("TASK_FAILED", {"task_id": did, "reason": reason, "status": "SKIPPED"})
                # Recurse
                self._cascade_skip(did, reason=f"Upstream task '{did}' skipped")

    def cancel(self, reason: str = "User cancelled") -> None:
        """Cancels the graph and all active/blocked/ready tasks."""
        with self._lock:
            self._is_cancelled = True
            for task in self._tasks.values():
                if not task.is_terminal:
                    task.error = reason
                    task.transition_to(TaskStatus.CANCELLED, reason=reason)
                    self._results[task.task_id] = TaskResult(
                        task_id=task.task_id,
                        goal_id=task.goal_id,
                        status=TaskStatus.CANCELLED,
                        error=reason,
                    )
                    emit_event("TASK_CANCELLED", {"task_id": task.task_id, "reason": reason})

            self.completed_at = time.time()
            goal_id = self.graph.goal_id if self.graph else ""
            emit_event("GOAL_FAILED", {"goal_id": goal_id, "reason": "CANCELLED"})
            logger.info(f"[TaskGraphEngine] Graph cancelled: {reason}")

    def is_terminal(self) -> bool:
        with self._lock:
            if not self._tasks:
                return True
            has_waiting_for_user = any(t.status == TaskStatus.WAITING_FOR_USER for t in self._tasks.values())
            has_active = any(t.is_active for t in self._tasks.values())
            if has_waiting_for_user and not has_active:
                return True
            return all(t.is_terminal for t in self._tasks.values())

    def is_completed(self) -> bool:
        with self._lock:
            if not self._tasks:
                return False
            return all(t.status == TaskStatus.COMPLETED for t in self._tasks.values())

    def has_failures(self) -> bool:
        with self._lock:
            return any(t.status in (TaskStatus.FAILED, TaskStatus.SKIPPED) for t in self._tasks.values())

    def collect_results(self) -> Dict[str, Any]:
        """Collects structured TaskResults and artifacts from all tasks in the graph."""
        with self._lock:
            completed_tasks: List[Dict[str, Any]] = []
            failed_tasks: List[Dict[str, Any]] = []
            all_artifacts: List[Dict[str, Any]] = []

            for task in self._tasks.values():
                td = task.to_dict()
                if task.status == TaskStatus.COMPLETED:
                    completed_tasks.append(td)
                elif task.status in (TaskStatus.FAILED, TaskStatus.SKIPPED):
                    failed_tasks.append(td)

                if task.result and task.result.artifacts:
                    for art in task.result.artifacts:
                        all_artifacts.append(art.to_dict() if hasattr(art, "to_dict") else art)

            return {
                "graph_id": self.graph.graph_id if self.graph else "unknown",
                "goal_id": self.graph.goal_id if self.graph else "unknown",
                "is_completed": self.is_completed(),
                "has_failures": self.has_failures(),
                "completed_count": len(completed_tasks),
                "failed_count": len(failed_tasks),
                "total_count": len(self._tasks),
                "completed_tasks": completed_tasks,
                "failed_tasks": failed_tasks,
                "artifacts": all_artifacts,
            }
