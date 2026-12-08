"""
Scheduler data models for Sam V2.
"""

from dataclasses import dataclass, field
import time
import uuid
from typing import Optional, List, Dict, Any

from orchestration.task_graph.task_graph import TaskGraph
from core.cancellation.token import CancellationToken
from orchestration.task_graph.states import TaskPriority
from contracts.action_result import ActionResult


@dataclass
class ScheduleRequest:
    """Request payload submitted to the deterministic scheduler."""
    request_id: str = field(default_factory=lambda: f"sreq_{uuid.uuid4().hex[:8]}")
    graph: Optional[TaskGraph] = None
    priority: TaskPriority = TaskPriority.USER_COMMAND
    cancellation_token: Optional[CancellationToken] = None
    created_at: float = field(default_factory=time.time)
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ScheduleResult:
    """Summary result of a scheduled task graph admission."""
    graph_id: str = ""
    request_id: str = field(default_factory=lambda: f"sres_{uuid.uuid4().hex[:8]}")
    status: str = "ACCEPTED"  # ACCEPTED | COMPLETED | FAILED | CANCELLED | REJECTED
    accepted: bool = True
    completed_task_ids: List[str] = field(default_factory=list)
    failed_task_ids: List[str] = field(default_factory=list)
    skipped_task_ids: List[str] = field(default_factory=list)
    duration_ms: float = 0.0
    error: Optional[str] = None


@dataclass
class GraphExecutionResult:
    """
    Comprehensive result of a full TaskGraph execution.
    Preserves individual task ActionResults and execution telemetry.
    """
    graph_id: str
    status: str = "COMPLETED"  # COMPLETED | FAILED | CANCELLED | TIMEOUT | PARTIAL
    task_results: Dict[str, ActionResult] = field(default_factory=dict)
    completed_tasks: List[str] = field(default_factory=list)
    failed_tasks: List[str] = field(default_factory=list)
    cancelled_tasks: List[str] = field(default_factory=list)
    blocked_tasks: List[str] = field(default_factory=list)
    started_at: float = field(default_factory=time.time)
    completed_at: Optional[float] = None
    duration_ms: float = 0.0
    telemetry: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_success(self) -> bool:
        return self.status == "COMPLETED" and len(self.failed_tasks) == 0 and len(self.cancelled_tasks) == 0

    @property
    def is_cancelled(self) -> bool:
        return self.status == "CANCELLED" or (len(self.cancelled_tasks) > 0 and len(self.completed_tasks) == 0)

    @property
    def is_failed(self) -> bool:
        return self.status in ("FAILED", "TIMEOUT") or len(self.failed_tasks) > 0

    def get_result(self, task_id: str) -> Optional[ActionResult]:
        return self.task_results.get(task_id)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "graph_id": self.graph_id,
            "status": self.status,
            "is_success": self.is_success,
            "completed_tasks": list(self.completed_tasks),
            "failed_tasks": list(self.failed_tasks),
            "cancelled_tasks": list(self.cancelled_tasks),
            "blocked_tasks": list(self.blocked_tasks),
            "duration_ms": self.duration_ms,
            "task_results": {k: dict(v) for k, v in self.task_results.items()},
            "telemetry": dict(self.telemetry),
            "started_at": self.started_at,
            "completed_at": self.completed_at,
        }


@dataclass
class WorkerStatus:
    """Status telemetry for an active scheduler worker thread."""
    worker_id: str
    is_busy: bool = False
    current_task_id: Optional[str] = None
    current_tool_name: Optional[str] = None
    started_at: Optional[float] = None
