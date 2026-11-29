"""
Deterministic TaskGraph (DAG) implementation for Sam V2.
Encapsulates dependency resolution, cycle detection, and topological validation.
"""

from __future__ import annotations
import uuid
import time
from typing import Dict, List, Set, Optional, Any
from orchestration.task_graph.task import Task
from orchestration.task_graph.states import TaskStatus
from orchestration.task_graph.errors import (
    TaskNotFoundError,
    DuplicateTaskError,
    CyclicDependencyError,
    InvalidGraphError,
)


class TaskGraph:
    """
    Directed Acyclic Graph (DAG) of Task nodes.
    Pure data structure and validation engine — does NOT execute tasks directly.
    """

    def __init__(self, graph_id: Optional[str] = None, session_id: str = "default_session"):
        self.graph_id = graph_id or f"dag_{uuid.uuid4().hex[:8]}"
        self.session_id = session_id
        self._tasks: Dict[str, Task] = {}
        self._dependencies: Dict[str, Set[str]] = {}  # task_id -> set of prerequisite task_ids
        self._dependents: Dict[str, Set[str]] = {}    # task_id -> set of downstream task_ids
        self.created_at = time.time()

    def __len__(self) -> int:
        return len(self._tasks)

    def add_task(self, task: Task) -> Task:
        """Adds a task node to the graph."""
        if task.task_id in self._tasks:
            raise DuplicateTaskError(task.task_id)

        self._tasks[task.task_id] = task
        if task.task_id not in self._dependencies:
            self._dependencies[task.task_id] = set()
        if task.task_id not in self._dependents:
            self._dependents[task.task_id] = set()

        # Connect pre-configured dependencies on the task object
        for dep_id in task.dependencies:
            self.add_dependency(dependent_id=task.task_id, prerequisite_id=dep_id)

        return task

    def remove_task(self, task_id: str) -> None:
        """Removes a task and updates edge references."""
        if task_id not in self._tasks:
            raise TaskNotFoundError(task_id)

        # Remove from prerequisites of other tasks
        for dep_id in list(self._dependents.get(task_id, set())):
            self._dependencies[dep_id].discard(task_id)
            if dep_id in self._tasks:
                if task_id in self._tasks[dep_id].dependencies:
                    self._tasks[dep_id].dependencies.remove(task_id)

        # Remove from downstream of prerequisites
        for prereq_id in list(self._dependencies.get(task_id, set())):
            self._dependents[prereq_id].discard(task_id)
            if prereq_id in self._tasks:
                if task_id in self._tasks[prereq_id].dependents:
                    self._tasks[prereq_id].dependents.remove(task_id)

        self._dependencies.pop(task_id, None)
        self._dependents.pop(task_id, None)
        self._tasks.pop(task_id, None)

    def add_dependency(self, dependent_id: str, prerequisite_id: str) -> None:
        """
        Adds a directed dependency edge: prerequisite_id -> dependent_id
        (dependent_id requires prerequisite_id to finish before it can execute).
        """
        if dependent_id not in self._tasks:
            raise TaskNotFoundError(dependent_id)
        if prerequisite_id not in self._tasks:
            raise TaskNotFoundError(prerequisite_id)

        if dependent_id == prerequisite_id:
            raise CyclicDependencyError([dependent_id, prerequisite_id])

        self._dependencies[dependent_id].add(prerequisite_id)
        self._dependents[prerequisite_id].add(dependent_id)

        # Update task objects
        if prerequisite_id not in self._tasks[dependent_id].dependencies:
            self._tasks[dependent_id].dependencies.append(prerequisite_id)
        if dependent_id not in self._tasks[prerequisite_id].dependents:
            self._tasks[prerequisite_id].dependents.append(dependent_id)

        # Immediate cycle check
        cycle = self.detect_cycles()
        if cycle:
            # Rollback edge
            self._dependencies[dependent_id].discard(prerequisite_id)
            self._dependents[prerequisite_id].discard(dependent_id)
            self._tasks[dependent_id].dependencies.remove(prerequisite_id)
            self._tasks[prerequisite_id].dependents.remove(dependent_id)
            raise CyclicDependencyError(cycle)

    def get_task(self, task_id: str) -> Task:
        """Retrieves a task by ID."""
        if task_id not in self._tasks:
            raise TaskNotFoundError(task_id)
        return self._tasks[task_id]

    def contains_task(self, task_id: str) -> bool:
        return task_id in self._tasks

    def get_all_tasks(self) -> List[Task]:
        return list(self._tasks.values())

    def get_dependencies(self, task_id: str) -> List[Task]:
        """Returns all direct prerequisite tasks for the given task."""
        if task_id not in self._tasks:
            raise TaskNotFoundError(task_id)
        return [self._tasks[dep_id] for dep_id in self._dependencies[task_id]]

    def get_dependents(self, task_id: str) -> List[Task]:
        """Returns all direct downstream tasks waiting on the given task."""
        if task_id not in self._tasks:
            raise TaskNotFoundError(task_id)
        return [self._tasks[dep_id] for dep_id in self._dependents[task_id]]

    def get_ready_tasks(self) -> List[Task]:
        """
        Returns all unexecuted tasks whose prerequisite dependencies are all COMPLETED.
        """
        ready: List[Task] = []
        for task_id, task in self._tasks.items():
            if task.status.is_terminal or task.status.is_settled or task.status.is_active:
                continue

            prereq_ids = self._dependencies.get(task_id, set())
            all_prereqs_completed = True
            for pid in prereq_ids:
                if pid not in self._tasks or self._tasks[pid].status != TaskStatus.COMPLETED:
                    all_prereqs_completed = False
                    break

            if all_prereqs_completed:
                ready.append(task)

        # Sort ready tasks by priority then created_at
        ready.sort()
        return ready

    def get_independent_tasks(self) -> List[Task]:
        """Returns tasks that have no prerequisite dependencies in the graph."""
        independent = [
            task for task_id, task in self._tasks.items()
            if not self._dependencies.get(task_id)
        ]
        independent.sort()
        return independent

    def detect_cycles(self) -> List[str]:
        """
        Detects cycles using depth-first search.
        Returns a list representing the cycle path (e.g. ['T1', 'T2', 'T1']), or [] if acyclic.
        """
        visited: Dict[str, int] = {}  # 0: unvisited, 1: visiting, 2: visited
        parent_map: Dict[str, str] = {}
        for tid in self._tasks:
            visited[tid] = 0

        def dfs(curr: str, path: list[str]) -> Optional[list[str]]:
            visited[curr] = 1  # visiting
            path.append(curr)

            # Follow dependencies: if A depends on B, edge is B -> A
            for downstream in self._dependents.get(curr, set()):
                if visited.get(downstream) == 1:
                    # Found cycle
                    cycle_start_idx = path.index(downstream)
                    return path[cycle_start_idx:] + [downstream]
                elif visited.get(downstream) == 0:
                    result = dfs(downstream, path)
                    if result:
                        return result

            visited[curr] = 2  # visited
            path.pop()
            return None

        for node_id in self._tasks:
            if visited[node_id] == 0:
                cycle = dfs(node_id, [])
                if cycle:
                    return cycle

        return []

    def validate(self) -> bool:
        """
        Validates the graph's structural integrity:
        1. Verifies all referenced dependencies exist.
        2. Verifies acyclicity.
        Returns True on success, or raises InvalidGraphError / CyclicDependencyError.
        """
        for task_id, prereqs in self._dependencies.items():
            for pid in prereqs:
                if pid not in self._tasks:
                    raise InvalidGraphError(f"Task '{task_id}' references non-existent dependency '{pid}'.")

        cycle = self.detect_cycles()
        if cycle:
            raise CyclicDependencyError(cycle)
        return True

    def is_terminal(self) -> bool:
        """Returns True if every task in the graph has reached a terminal status."""
        if not self._tasks:
            return True
        return all(task.status.is_terminal for task in self._tasks.values())

    def is_completed(self) -> bool:
        """Returns True if all tasks in the graph have completed successfully."""
        if not self._tasks:
            return False
        return all(task.status == TaskStatus.COMPLETED for task in self._tasks.values())

    def has_failures(self) -> bool:
        """Returns True if any task failed, timed out, or was rejected."""
        return any(
            task.status in (TaskStatus.FAILED, TaskStatus.TIMEOUT, TaskStatus.REJECTED)
            for task in self._tasks.values()
        )

    def topological_sort(self) -> List[Task]:
        """
        Computes a deterministic topological ordering of all tasks.
        Raises CyclicDependencyError if graph contains cycles.
        """
        self.validate()

        in_degree: Dict[str, int] = {tid: len(deps) for tid, deps in self._dependencies.items()}
        zero_in_degree = [tid for tid, deg in in_degree.items() if deg == 0]
        # Deterministic sorting
        zero_in_degree.sort(key=lambda tid: (self._tasks[tid].priority.value, self._tasks[tid].created_at))

        sorted_tasks: List[Task] = []
        while zero_in_degree:
            curr_id = zero_in_degree.pop(0)
            sorted_tasks.append(self._tasks[curr_id])

            for downstream_id in sorted(self._dependents.get(curr_id, set())):
                in_degree[downstream_id] -= 1
                if in_degree[downstream_id] == 0:
                    zero_in_degree.append(downstream_id)
                    zero_in_degree.sort(key=lambda tid: (self._tasks[tid].priority.value, self._tasks[tid].created_at))

        if len(sorted_tasks) != len(self._tasks):
            raise InvalidGraphError("Topological sort failed to process all nodes (graph contains cycle).")

        return sorted_tasks

    def to_dict(self) -> Dict[str, Any]:
        """Serializes task graph for observability and event publishing."""
        return {
            "graph_id": self.graph_id,
            "session_id": self.session_id,
            "tasks": [task.to_dict() for task in self.topological_sort() if not self.detect_cycles()] or [t.to_dict() for t in self._tasks.values()],
            "dependencies": {k: list(v) for k, v in self._dependencies.items()},
            "is_terminal": self.is_terminal(),
            "created_at": self.created_at,
        }
