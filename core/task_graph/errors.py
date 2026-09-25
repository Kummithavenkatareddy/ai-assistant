"""
Typed exceptions for Sam V2 Task Graph and Task Lifecycle.
"""

from typing import Optional


class TaskGraphError(Exception):
    """Base exception for all task graph and task lifecycle errors."""
    pass


class TaskNotFoundError(TaskGraphError):
    """Raised when a referenced task_id does not exist in the graph."""
    def __init__(self, task_id: str):
        super().__init__(f"Task '{task_id}' not found in TaskGraph.")
        self.task_id = task_id


class DuplicateTaskError(TaskGraphError):
    """Raised when attempting to add a task with an existing task_id."""
    def __init__(self, task_id: str):
        super().__init__(f"Task with id '{task_id}' already exists in TaskGraph.")
        self.task_id = task_id


class InvalidStateTransitionError(TaskGraphError):
    """Raised when an illegal lifecycle state transition is attempted."""
    def __init__(self, task_id: str, current_state: str, target_state: str, reason: Optional[str] = None):
        msg = f"Invalid state transition for task '{task_id}': '{current_state}' -> '{target_state}'."
        if reason:
            msg += f" Reason: {reason}"
        super().__init__(msg)
        self.task_id = task_id
        self.current_state = current_state
        self.target_state = target_state
        self.reason = reason


class CyclicDependencyError(TaskGraphError):
    """Raised when a cycle is detected in the TaskGraph dependencies."""
    def __init__(self, cycle_path: list[str]):
        super().__init__(f"Cyclic dependency detected in TaskGraph along path: {' -> '.join(cycle_path)}")
        self.cycle_path = cycle_path


class InvalidGraphError(TaskGraphError):
    """Raised when the graph fails structural validation."""
    pass
