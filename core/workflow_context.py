"""
WorkflowContext — Per-execution runtime context store.

Holds step statuses and output values for a single workflow execution.
This instance is created fresh per workflow and NEVER shared across sessions.
It is cleared after WORKFLOW_COMPLETE.
"""

from typing import Any, Optional
from logs.logger import logger


# Valid step statuses (immutable progression)
PENDING = "PENDING"
RUNNING = "RUNNING"
RETRYING = "RETRYING"
DONE = "DONE"
FAILED = "FAILED"
SKIPPED = "SKIPPED"

_VALID_STATUSES = {PENDING, RUNNING, RETRYING, DONE, FAILED, SKIPPED}


class WorkflowContext:
    """
    Per-execution context store for a single workflow run.

    - Tracks status of every step (PENDING → RUNNING → DONE/FAILED/SKIPPED).
    - Stores output values keyed by output_key so downstream steps can consume them.
    - Instance is isolated: no global state, no cross-session contamination.
    """

    def __init__(self, total_steps: int) -> None:
        self.store: dict[str, Any] = {}
        self.statuses: dict[int, str] = {}
        self.total_steps = total_steps

    def set(self, key: str, value: Any) -> None:
        """Store a value under the given output_key."""
        if key:
            self.store[key] = value
            logger.debug(f"[WorkflowContext] Stored output: key='{key}'")

    def get(self, key: str, default: Any = None) -> Any:
        """Retrieve a stored value by output_key."""
        return self.store.get(key, default)

    def set_status(self, step_id: int, status: str) -> None:
        """Update the status of a step. Status must be a valid lifecycle state."""
        if status not in _VALID_STATUSES:
            raise ValueError(f"Invalid status '{status}'. Must be one of {_VALID_STATUSES}")
        self.statuses[step_id] = status
        logger.debug(f"[WorkflowContext] Step {step_id} → {status}")

    def get_status(self, step_id: int) -> str:
        """Get the current status of a step. Defaults to PENDING if not set."""
        return self.statuses.get(step_id, PENDING)

    def is_dependency_satisfied(self, depends_on: list[int]) -> bool:
        """
        Returns True if ALL dependencies have status DONE.
        An empty depends_on list is always satisfied.
        """
        if not depends_on:
            return True
        return all(self.get_status(dep) == DONE for dep in depends_on)

    def has_failed_dependency(self, depends_on: list[int]) -> bool:
        """
        Returns True if ANY dependency has status FAILED or SKIPPED.
        This means the current step should be SKIPPED.
        """
        if not depends_on:
            return False
        return any(self.get_status(dep) in (FAILED, SKIPPED) for dep in depends_on)

    def get_summary(self) -> dict:
        """
        Return a summary of all step statuses for the WORKFLOW_COMPLETE event.
        """
        return {
            "total_steps": self.total_steps,
            "statuses": dict(self.statuses),
            "done": sum(1 for s in self.statuses.values() if s == DONE),
            "failed": sum(1 for s in self.statuses.values() if s == FAILED),
            "skipped": sum(1 for s in self.statuses.values() if s == SKIPPED),
        }

    def clear(self) -> None:
        """Clear all stored state. Called after WORKFLOW_COMPLETE."""
        self.store.clear()
        self.statuses.clear()
        logger.debug("[WorkflowContext] Context cleared.")
