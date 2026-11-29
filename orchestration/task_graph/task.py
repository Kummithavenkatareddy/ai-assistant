"""
Canonical Task data structure and lifecycle enforcement for Sam V2.
"""

from __future__ import annotations
import time
import threading
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any

from orchestration.task_graph.states import TaskPriority, TaskStatus, is_legal_transition
from orchestration.task_graph.errors import InvalidStateTransitionError
from contracts.execution_identity import generate_task_id, generate_idempotency_key
from core.cancellation.token import CancellationToken
from contracts.action_result import ActionResult


@dataclass
class Task:
    """
    Canonical unit of executable work within the Sam V2 Task Graph.
    Enforces strong typing and explicit state transition boundaries.
    """
    task_id: str = field(default_factory=generate_task_id)
    parent_task_id: Optional[str] = None
    session_id: str = "default_session"
    turn_id: str = "default_turn"
    step_id: str = ""
    goal: str = ""
    task_type: str = "ACTION"  # ACTION | CHAT | COMPLEX
    priority: TaskPriority = TaskPriority.USER_COMMAND
    status: TaskStatus = TaskStatus.RECEIVED

    # Dependency relationships (task_id references)
    dependencies: List[str] = field(default_factory=list)
    dependents: List[str] = field(default_factory=list)

    # Tool & Agent assignment
    assigned_agent: str = "ExecutionAgent"
    tool_name: str = ""
    required_tools: List[str] = field(default_factory=list)
    tool_arguments: Dict[str, Any] = field(default_factory=dict)
    required_resources: List[str] = field(default_factory=list)
    permission_level: str = "SAFE"  # SAFE | CONFIRMATION_REQUIRED | DANGEROUS
    confirmation_state: Optional[str] = None  # None | PENDING | CONFIRMED | REJECTED

    # Execution controls
    timeout: float = 30.0
    retry_policy: Dict[str, Any] = field(default_factory=lambda: {"max_retries": 1, "backoff_s": 1.0})
    cancellation_token: CancellationToken = field(default_factory=CancellationToken)
    idempotency_key: str = field(default_factory=lambda: f"idem_{time.time_ns()}")

    # Contexts & Results
    input_context: Dict[str, Any] = field(default_factory=dict)
    execution_context: Dict[str, Any] = field(default_factory=dict)
    result: Optional[ActionResult] = None
    verification: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    error_type: Optional[str] = None

    # Timestamps
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    completed_at: Optional[float] = None

    def __post_init__(self):
        # Sync required_tools and tool_name
        if self.required_tools and not self.tool_name:
            self.tool_name = self.required_tools[0]
        elif self.tool_name and not self.required_tools:
            self.required_tools = [self.tool_name]

        # Ensure priority is instance of TaskPriority
        if not isinstance(self.priority, TaskPriority):
            if isinstance(self.priority, int):
                self.priority = TaskPriority(self.priority)
            else:
                self.priority = TaskPriority[str(self.priority)]

        # Ensure status is instance of TaskStatus
        if not isinstance(self.status, TaskStatus):
            self.status = TaskStatus(str(self.status))

        # Ensure cancellation token has a readable name
        if self.cancellation_token and self.cancellation_token.name == "RootToken":
            self.cancellation_token._name = f"Token_{self.task_id}"

        # Initialize idempotency key with tool info if available
        if self.tool_name and self.idempotency_key.startswith("idem_"):
            self.idempotency_key = generate_idempotency_key(self.task_id, self.tool_name)

    @property
    def is_terminal(self) -> bool:
        """Returns True if the task has reached a terminal state."""
        return self.status.is_terminal

    @property
    def is_active(self) -> bool:
        """Returns True if the task is actively executing or planning."""
        return self.status.is_active

    def transition_to(
        self,
        new_status: TaskStatus,
        reason: Optional[str] = None,
        force: bool = False,
    ) -> None:
        """
        Authoritative state transition method.
        Validates transition legality against LEGAL_TASK_TRANSITIONS unless force=True.
        Raises InvalidStateTransitionError if transition is forbidden.
        """
        if not isinstance(new_status, TaskStatus):
            new_status = TaskStatus(str(new_status))

        if not force and not is_legal_transition(self.status, new_status):
            raise InvalidStateTransitionError(
                task_id=self.task_id,
                current_state=self.status.value,
                target_state=new_status.value,
                reason=reason,
            )

        prev_status = self.status
        self.status = new_status

        # Timestamp tracking
        now = time.time()
        if new_status == TaskStatus.EXECUTING and self.started_at is None:
            self.started_at = now
        elif new_status.is_terminal and self.completed_at is None:
            self.completed_at = now

        # Synchronize canonical task state store
        try:
            from persistence.task_state_store import TaskStateStore
            from contracts.task_state import GRAPH_TO_CANONICAL_STATUS_MAP
            can_state = GRAPH_TO_CANONICAL_STATUS_MAP.get(new_status.value)
            if can_state:
                TaskStateStore.get_instance().transition_canonical_task(
                    self.task_id, target_state=can_state, reason=reason
                )
        except Exception:
            pass

    def __lt__(self, other: "Task") -> bool:
        """Ordering for priority queues: lower priority value executes first, then created_at."""
        if not isinstance(other, Task):
            return NotImplemented
        if self.priority != other.priority:
            return self.priority.value < other.priority.value
        return self.created_at < other.created_at

    def to_dict(self) -> Dict[str, Any]:
        """Serializes task state for observability and event publishing."""
        return {
            "task_id": self.task_id,
            "parent_task_id": self.parent_task_id,
            "step_id": self.step_id,
            "input_context": dict(self.input_context),
            "retry_policy": dict(self.retry_policy),
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "goal": self.goal,
            "task_type": self.task_type,
            "priority": self.priority.name,
            "status": self.status.value,
            "dependencies": list(self.dependencies),
            "dependents": list(self.dependents),
            "assigned_agent": self.assigned_agent,
            "tool_name": self.tool_name,
            "tool_arguments": dict(self.tool_arguments),
            "required_resources": list(self.required_resources),
            "permission_level": self.permission_level,
            "confirmation_state": self.confirmation_state,
            "timeout": self.timeout,
            "idempotency_key": self.idempotency_key,
            "result": dict(self.result) if self.result is not None else None,
            "verification": self.verification,
            "error": self.error,
            "error_type": self.error_type,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
        }
