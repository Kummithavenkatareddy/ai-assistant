"""
Runtime-Neutral Goal Result & Status Contracts for Sam V2.
contracts/goal.py
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List


class GoalStatus(str, Enum):
    """Lifecycle status enumeration for goals."""

    QUEUED = "QUEUED"
    PENDING = "PENDING"
    WAITING_CONFIRMATION = "WAITING_CONFIRMATION"
    PLANNING = "PLANNING"
    RUNNING = "RUNNING"
    WAITING_FOR_USER = "WAITING_FOR_USER"
    WAITING_FOR_CONTACT_SELECTION = "WAITING_FOR_CONTACT_SELECTION"
    WAITING = "WAITING"
    PAUSED = "PAUSED"
    SUCCEEDED = "SUCCEEDED"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"
    ACTION_IN_PROGRESS = "ACTION_IN_PROGRESS"


@dataclass
class GoalResult:
    """Authoritative goal-level execution and verification result."""

    goal_id: str
    status: str  # VERIFIED | COMPLETED | FAILED | WAITING_FOR_USER | CANCELLED
    intent: str = ""
    requested_query: str = ""
    completed_tasks: List[str] = field(default_factory=list)
    failed_tasks: List[str] = field(default_factory=list)
    verification: Dict[str, Any] = field(default_factory=dict)
    artifacts: Dict[str, Any] = field(default_factory=dict)
    details: str = ""
    timestamp: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goal_id": self.goal_id,
            "status": self.status,
            "intent": self.intent,
            "requested_query": self.requested_query,
            "completed_tasks": list(self.completed_tasks),
            "failed_tasks": list(self.failed_tasks),
            "verification": dict(self.verification),
            "artifacts": dict(self.artifacts),
            "details": self.details,
            "timestamp": self.timestamp,
        }


__all__ = ["GoalStatus", "GoalResult"]
