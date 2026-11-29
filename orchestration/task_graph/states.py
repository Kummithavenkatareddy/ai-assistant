"""
Task states and priority definitions for Sam V2 Task Graph.
"""

from enum import Enum
from typing import Set, Dict


class TaskPriority(int, Enum):
    """Priority levels for task scheduling."""
    CRITICAL          = 10
    USER_INTERRUPTION = 10
    HIGH              = 20
    USER_COMMAND      = 20
    NORMAL            = 30
    ACTIVE_TASK       = 30
    RECOVERY          = 40
    LOW               = 50
    BACKGROUND        = 50
    PROACTIVE         = 60
    MEMORY_EMBEDDING  = 70

    def __lt__(self, other: "TaskPriority") -> bool:
        if not isinstance(other, TaskPriority):
            return NotImplemented
        return self.value < other.value


class TaskStatus(str, Enum):
    """Canonical lifecycle states for tasks in Sam V2."""
    RECEIVED                 = "RECEIVED"
    CLASSIFIED               = "CLASSIFIED"
    PLANNING                 = "PLANNING"
    READY                    = "READY"
    WAITING_FOR_DEPENDENCY   = "WAITING_FOR_DEPENDENCY"
    WAITING_FOR_RESOURCE     = "WAITING_FOR_RESOURCE"
    WAITING_FOR_CONFIRMATION = "WAITING_FOR_CONFIRMATION"
    EXECUTING                = "EXECUTING"
    VERIFYING                = "VERIFYING"
    COMPLETED                = "COMPLETED"
    PARTIALLY_COMPLETED      = "PARTIALLY_COMPLETED"
    OUTCOME_UNKNOWN          = "OUTCOME_UNKNOWN"
    FAILED                   = "FAILED"
    CANCELLED                = "CANCELLED"
    SKIPPED                  = "SKIPPED"
    AMBIGUOUS                = "AMBIGUOUS"
    TIMEOUT                  = "TIMEOUT"
    REJECTED                 = "REJECTED"

    @property
    def is_terminal(self) -> bool:
        """Returns True if this state is a terminal end state."""
        return self in (
            TaskStatus.COMPLETED,
            TaskStatus.PARTIALLY_COMPLETED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
            TaskStatus.SKIPPED,
            TaskStatus.REJECTED,
            TaskStatus.TIMEOUT,
        )

    @property
    def is_settled(self) -> bool:
        """Returns True if this step has finished its graph run (terminal or uncertain)."""
        return self.is_terminal or self == TaskStatus.OUTCOME_UNKNOWN

    @property
    def is_active(self) -> bool:
        """Returns True if the task is actively in flight or being processed."""
        return self in (
            TaskStatus.PLANNING,
            TaskStatus.EXECUTING,
            TaskStatus.VERIFYING,
        )


# Legal forward transitions in the Sam V2 Task lifecycle
LEGAL_TASK_TRANSITIONS: Dict[TaskStatus, Set[TaskStatus]] = {
    TaskStatus.RECEIVED: {
        TaskStatus.CLASSIFIED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.CLASSIFIED: {
        TaskStatus.PLANNING,
        TaskStatus.READY,
        TaskStatus.WAITING_FOR_DEPENDENCY,
        TaskStatus.AMBIGUOUS,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.PLANNING: {
        TaskStatus.READY,
        TaskStatus.WAITING_FOR_DEPENDENCY,
        TaskStatus.AMBIGUOUS,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.AMBIGUOUS: {
        TaskStatus.READY,
        TaskStatus.PLANNING,
        TaskStatus.CANCELLED,
        TaskStatus.FAILED,
    },
    TaskStatus.WAITING_FOR_DEPENDENCY: {
        TaskStatus.READY,
        TaskStatus.WAITING_FOR_RESOURCE,
        TaskStatus.WAITING_FOR_CONFIRMATION,
        TaskStatus.SKIPPED,
        TaskStatus.CANCELLED,
        TaskStatus.FAILED,
    },
    TaskStatus.WAITING_FOR_RESOURCE: {
        TaskStatus.READY,
        TaskStatus.WAITING_FOR_CONFIRMATION,
        TaskStatus.EXECUTING,
        TaskStatus.TIMEOUT,
        TaskStatus.CANCELLED,
        TaskStatus.FAILED,
    },
    TaskStatus.WAITING_FOR_CONFIRMATION: {
        TaskStatus.READY,
        TaskStatus.EXECUTING,
        TaskStatus.REJECTED,
        TaskStatus.CANCELLED,
        TaskStatus.FAILED,
    },
    TaskStatus.READY: {
        TaskStatus.WAITING_FOR_DEPENDENCY,
        TaskStatus.WAITING_FOR_RESOURCE,
        TaskStatus.WAITING_FOR_CONFIRMATION,
        TaskStatus.EXECUTING,
        TaskStatus.CANCELLED,
        TaskStatus.FAILED,
    },
    TaskStatus.EXECUTING: {
        TaskStatus.VERIFYING,
        TaskStatus.COMPLETED,
        TaskStatus.PARTIALLY_COMPLETED,
        TaskStatus.OUTCOME_UNKNOWN,
        TaskStatus.FAILED,
        TaskStatus.TIMEOUT,
        TaskStatus.CANCELLED,
        TaskStatus.WAITING_FOR_CONFIRMATION,  # In case mid-flight confirmation is needed
    },
    TaskStatus.VERIFYING: {
        TaskStatus.COMPLETED,
        TaskStatus.PARTIALLY_COMPLETED,
        TaskStatus.OUTCOME_UNKNOWN,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.OUTCOME_UNKNOWN: {
        TaskStatus.VERIFYING,
        TaskStatus.WAITING_FOR_CONFIRMATION,
        TaskStatus.CANCELLED,
    },
    # Terminal states have no further transitions
    TaskStatus.COMPLETED: set(),
    TaskStatus.PARTIALLY_COMPLETED: set(),
    TaskStatus.FAILED: set(),
    TaskStatus.CANCELLED: set(),
    TaskStatus.SKIPPED: set(),
    TaskStatus.REJECTED: set(),
    TaskStatus.TIMEOUT: set(),
}


def is_legal_transition(current: TaskStatus, target: TaskStatus) -> bool:
    """Evaluates whether a state transition from current to target is legal."""
    if current == target:
        return True
    allowed = LEGAL_TASK_TRANSITIONS.get(current, set())
    return target in allowed
