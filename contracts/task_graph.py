"""
Canonical TaskGraph Contract for Sam Phase C Orchestration.

Defines the dependency-neutral, strongly typed contracts for:
- Goal
- TaskGraph
- TaskNode
- TaskDependency
- TaskInput
- TaskResult
- TaskArtifact
- TaskResourceRequirement
- TaskCondition
- TaskStatus
- TaskPriority
- WorkflowType
- PendingInteraction
- AgentAssignment
- ExecutionMetadata
- VerificationResult
"""

from __future__ import annotations

import time
import uuid
from enum import Enum
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any, Set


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
    """Canonical lifecycle states for tasks in Phase C TaskGraph."""
    CREATED                  = "CREATED"
    BLOCKED                  = "BLOCKED"
    READY                    = "READY"
    QUEUED                   = "QUEUED"
    ASSIGNED                 = "ASSIGNED"
    REASONING                = "REASONING"
    WAITING_FOR_RESOURCE     = "WAITING_FOR_RESOURCE"
    WAITING_FOR_USER         = "WAITING_FOR_USER"
    READY_TO_EXECUTE         = "READY_TO_EXECUTE"
    EXECUTING                = "EXECUTING"
    VERIFYING                = "VERIFYING"
    RECOVERING               = "RECOVERING"
    COMPLETED                = "COMPLETED"
    PARTIALLY_COMPLETED      = "PARTIALLY_COMPLETED"
    OUTCOME_UNKNOWN          = "OUTCOME_UNKNOWN"
    FAILED                   = "FAILED"
    CANCELLED                = "CANCELLED"
    SKIPPED                  = "SKIPPED"

    @property
    def is_terminal(self) -> bool:
        return self in (
            TaskStatus.COMPLETED,
            TaskStatus.PARTIALLY_COMPLETED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
            TaskStatus.SKIPPED,
        )

    @property
    def is_active(self) -> bool:
        return self in (
            TaskStatus.ASSIGNED,
            TaskStatus.REASONING,
            TaskStatus.WAITING_FOR_RESOURCE,
            TaskStatus.READY_TO_EXECUTE,
            TaskStatus.EXECUTING,
            TaskStatus.VERIFYING,
            TaskStatus.RECOVERING,
        )


# Legal forward transitions in the Task lifecycle
LEGAL_TASK_TRANSITIONS: Dict[TaskStatus, Set[TaskStatus]] = {
    TaskStatus.CREATED: {
        TaskStatus.BLOCKED,
        TaskStatus.READY,
        TaskStatus.QUEUED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.BLOCKED: {
        TaskStatus.READY,
        TaskStatus.QUEUED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
        TaskStatus.SKIPPED,
    },
    TaskStatus.READY: {
        TaskStatus.QUEUED,
        TaskStatus.ASSIGNED,
        TaskStatus.WAITING_FOR_RESOURCE,
        TaskStatus.WAITING_FOR_USER,
        TaskStatus.EXECUTING,
        TaskStatus.COMPLETED,
        TaskStatus.SKIPPED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.QUEUED: {
        TaskStatus.ASSIGNED,
        TaskStatus.WAITING_FOR_RESOURCE,
        TaskStatus.WAITING_FOR_USER,
        TaskStatus.READY_TO_EXECUTE,
        TaskStatus.EXECUTING,
        TaskStatus.COMPLETED,
        TaskStatus.SKIPPED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.ASSIGNED: {
        TaskStatus.REASONING,
        TaskStatus.READY_TO_EXECUTE,
        TaskStatus.WAITING_FOR_RESOURCE,
        TaskStatus.WAITING_FOR_USER,
        TaskStatus.EXECUTING,
        TaskStatus.COMPLETED,
        TaskStatus.SKIPPED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.REASONING: {
        TaskStatus.READY_TO_EXECUTE,
        TaskStatus.WAITING_FOR_RESOURCE,
        TaskStatus.WAITING_FOR_USER,
        TaskStatus.EXECUTING,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.WAITING_FOR_RESOURCE: {
        TaskStatus.READY_TO_EXECUTE,
        TaskStatus.EXECUTING,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.WAITING_FOR_USER: {
        TaskStatus.READY,
        TaskStatus.QUEUED,
        TaskStatus.ASSIGNED,
        TaskStatus.READY_TO_EXECUTE,
        TaskStatus.EXECUTING,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.READY_TO_EXECUTE: {
        TaskStatus.EXECUTING,
        TaskStatus.WAITING_FOR_RESOURCE,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.EXECUTING: {
        TaskStatus.VERIFYING,
        TaskStatus.WAITING_FOR_USER,
        TaskStatus.RECOVERING,
        TaskStatus.COMPLETED,
        TaskStatus.PARTIALLY_COMPLETED,
        TaskStatus.OUTCOME_UNKNOWN,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.VERIFYING: {
        TaskStatus.COMPLETED,
        TaskStatus.PARTIALLY_COMPLETED,
        TaskStatus.OUTCOME_UNKNOWN,
        TaskStatus.RECOVERING,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.RECOVERING: {
        TaskStatus.READY,
        TaskStatus.EXECUTING,
        TaskStatus.COMPLETED,
        TaskStatus.PARTIALLY_COMPLETED,
        TaskStatus.OUTCOME_UNKNOWN,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.OUTCOME_UNKNOWN: {
        TaskStatus.VERIFYING,
        TaskStatus.WAITING_FOR_USER,
        TaskStatus.CANCELLED,
    },
    TaskStatus.COMPLETED: set(),
    TaskStatus.PARTIALLY_COMPLETED: set(),
    TaskStatus.FAILED: set(),
    TaskStatus.CANCELLED: set(),
    TaskStatus.SKIPPED: set(),
}


def is_legal_transition(current: TaskStatus, target: TaskStatus) -> bool:
    """Evaluates whether state transition from current to target is legal."""
    if current == target:
        return True
    allowed = LEGAL_TASK_TRANSITIONS.get(current, set())
    return target in allowed


class WorkflowType(str, Enum):
    """Canonical workflow domains recognized by Orchestrator."""
    SPOTIFY   = "spotify"
    WHATSAPP  = "whatsapp"
    BROWSER   = "browser"
    WEATHER   = "weather"
    DESKTOP   = "desktop"
    SYSTEM    = "system"
    TERMINAL  = "terminal"
    FILES     = "files"
    GENERIC   = "generic"


class TaskCondition(str, Enum):
    """Condition required on prerequisite task for downstream task to unlock."""
    COMPLETED = "COMPLETED"
    FAILED    = "FAILED"
    ANY       = "ANY"


@dataclass
class TaskResourceRequirement:
    """Declared resource constraint."""
    resource: str
    is_exclusive: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {"resource": self.resource, "is_exclusive": self.is_exclusive}


@dataclass
class TaskDependency:
    """Explicit dependency requirement between tasks."""
    task_id: str
    condition: TaskCondition = TaskCondition.COMPLETED

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "condition": self.condition.value if hasattr(self.condition, "value") else str(self.condition),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TaskDependency":
        cond_raw = data.get("condition", "COMPLETED")
        try:
            cond = TaskCondition(cond_raw)
        except ValueError:
            cond = TaskCondition.COMPLETED
        return cls(task_id=str(data.get("task_id", "")), condition=cond)


@dataclass
class TaskInput:
    """Typed inputs dictionary container for TaskNode execution."""
    parameters: Dict[str, Any] = field(default_factory=dict)

    def get(self, key: str, default: Any = None) -> Any:
        return self.parameters.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self.parameters[key] = value

    def to_dict(self) -> Dict[str, Any]:
        return dict(self.parameters)


@dataclass
class TaskArtifact:
    """Structured machine-readable artifact produced by a TaskNode."""
    artifact_id: str = field(default_factory=lambda: f"art_{uuid.uuid4().hex[:8]}")
    task_id: str = ""
    goal_id: str = ""
    name: str = ""
    artifact_type: str = "generic"  # browser_result, search_result, weather_data, playback_state, message_receipt, screenshot, file
    data: Dict[str, Any] = field(default_factory=dict)
    summary: str = ""
    url: Optional[str] = None
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "artifact_id": self.artifact_id,
            "task_id": self.task_id,
            "goal_id": self.goal_id,
            "name": self.name,
            "artifact_type": self.artifact_type,
            "data": self.data,
            "summary": self.summary,
            "url": self.url,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TaskArtifact":
        return cls(
            artifact_id=data.get("artifact_id", f"art_{uuid.uuid4().hex[:8]}"),
            task_id=data.get("task_id", ""),
            goal_id=data.get("goal_id", ""),
            name=data.get("name", ""),
            artifact_type=data.get("artifact_type", "generic"),
            data=dict(data.get("data", {})),
            summary=data.get("summary", ""),
            url=data.get("url"),
            created_at=data.get("created_at", time.time()),
        )


@dataclass
class VerificationResult:
    """Structured verification outcome."""
    verified: bool = False
    status: str = "UNVERIFIED"
    details: Dict[str, Any] = field(default_factory=dict)
    verified_at: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "verified": self.verified,
            "status": self.status,
            "details": self.details,
            "verified_at": self.verified_at,
        }


@dataclass
class TaskResult:
    """Canonical machine-readable outcome of a task execution."""
    task_id: str
    goal_id: str
    status: TaskStatus = TaskStatus.COMPLETED
    result: Dict[str, Any] = field(default_factory=dict)
    artifacts: List[TaskArtifact] = field(default_factory=list)
    sources: List[str] = field(default_factory=list)
    verification: VerificationResult = field(default_factory=VerificationResult)
    error: Optional[str] = None
    error_type: Optional[str] = None
    completed_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "goal_id": self.goal_id,
            "status": self.status.value if hasattr(self.status, "value") else str(self.status),
            "result": self.result,
            "artifacts": [a.to_dict() if hasattr(a, "to_dict") else a for a in self.artifacts],
            "sources": self.sources,
            "verification": self.verification.to_dict() if hasattr(self.verification, "to_dict") else self.verification,
            "error": self.error,
            "error_type": self.error_type,
            "completed_at": self.completed_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TaskResult":
        status_val = data.get("status", "COMPLETED")
        try:
            status = TaskStatus(status_val)
        except ValueError:
            status = TaskStatus.COMPLETED
        verif_data = data.get("verification", {})
        verif = VerificationResult(
            verified=bool(verif_data.get("verified", False)),
            status=verif_data.get("status", "UNVERIFIED"),
            details=dict(verif_data.get("details", {})),
            verified_at=verif_data.get("verified_at"),
        )
        artifacts = [
            TaskArtifact.from_dict(a) if isinstance(a, dict) else a
            for a in data.get("artifacts", [])
        ]
        return cls(
            task_id=str(data.get("task_id", "")),
            goal_id=str(data.get("goal_id", "")),
            status=status,
            result=dict(data.get("result", {})),
            artifacts=artifacts,
            sources=list(data.get("sources", [])),
            verification=verif,
            error=data.get("error"),
            error_type=data.get("error_type"),
            completed_at=data.get("completed_at", time.time()),
        )


@dataclass
class ExecutionMetadata:
    """Runtime tracking metadata for TaskNode execution."""
    agent_id: Optional[str] = None
    started_at: Optional[float] = None
    completed_at: Optional[float] = None
    duration_ms: float = 0.0
    retry_count: int = 0
    acquired_resources: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "duration_ms": self.duration_ms,
            "retry_count": self.retry_count,
            "acquired_resources": list(self.acquired_resources),
        }


@dataclass
class AgentAssignment:
    """Executable assignment dispatched from TaskScheduler to AgentPool worker."""
    task_id: str
    goal_id: str
    session_id: str
    workflow_type: WorkflowType
    operation: str
    typed_inputs: Dict[str, Any]
    required_resources: List[str]
    completion_criteria: Dict[str, Any]
    verification_policy: Dict[str, Any]
    priority: int = 50
    assigned_agent: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "goal_id": self.goal_id,
            "session_id": self.session_id,
            "workflow_type": self.workflow_type.value if hasattr(self.workflow_type, "value") else str(self.workflow_type),
            "operation": self.operation,
            "typed_inputs": self.typed_inputs,
            "required_resources": self.required_resources,
            "completion_criteria": self.completion_criteria,
            "verification_policy": self.verification_policy,
            "priority": self.priority,
            "assigned_agent": self.assigned_agent,
        }


@dataclass
class PendingInteraction:
    """
    Typed pending interaction strictly bound to goal, task, workflow domain, and slot.
    Prevents cross-workflow slot pollution.
    """
    goal_id: str
    task_id: str
    workflow_type: str
    slot_name: str
    slot_type: str
    session_id: str = "default_session"
    prompt_question: str = ""
    resolved_value: Any = None
    is_resolved: bool = False
    created_at: float = field(default_factory=time.time)
    expires_at: float = field(default_factory=lambda: time.time() + 300.0)

    @property
    def is_expired(self) -> bool:
        return time.time() > self.expires_at

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goal_id": self.goal_id,
            "task_id": self.task_id,
            "workflow_type": self.workflow_type,
            "slot": {
                "name": self.slot_name,
                "type": self.slot_type,
                "value": self.resolved_value,
            },
            "session_id": self.session_id,
            "prompt_question": self.prompt_question,
            "is_resolved": self.is_resolved,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
        }


@dataclass
class TaskNode:
    """
    Canonical TaskNode in the TaskGraph.
    Contains complete execution, dependency, resource, and verification specifications.
    """
    task_id: str
    goal_id: str
    workflow_type: WorkflowType
    operation: str
    description: str = ""
    inputs: Dict[str, Any] = field(default_factory=dict)
    dependencies: List[TaskDependency] = field(default_factory=list)
    required_resources: List[str] = field(default_factory=list)
    priority: int = 50
    status: TaskStatus = TaskStatus.CREATED
    retry_policy: Dict[str, Any] = field(default_factory=lambda: {"max_retries": 1, "backoff_s": 1.0})
    completion_criteria: Dict[str, Any] = field(default_factory=dict)
    verification_policy: Dict[str, Any] = field(default_factory=dict)
    
    # Execution & results
    session_id: str = "default_session"
    assigned_agent: Optional[str] = None
    result: Optional[TaskResult] = None
    error: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    completed_at: Optional[float] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if not isinstance(self.workflow_type, WorkflowType):
            try:
                self.workflow_type = WorkflowType(str(self.workflow_type).lower())
            except ValueError:
                self.workflow_type = WorkflowType.GENERIC

        if not isinstance(self.status, TaskStatus):
            try:
                self.status = TaskStatus(str(self.status))
            except ValueError:
                self.status = TaskStatus.CREATED

        # Ensure dependencies are instances of TaskDependency
        norm_deps: List[TaskDependency] = []
        for d in self.dependencies:
            if isinstance(d, TaskDependency):
                norm_deps.append(d)
            elif isinstance(d, dict):
                norm_deps.append(TaskDependency.from_dict(d))
            elif isinstance(d, str):
                norm_deps.append(TaskDependency(task_id=d))
        self.dependencies = norm_deps

    def transition_to(self, new_status: TaskStatus, reason: Optional[str] = None, force: bool = False) -> None:
        """Enforces legal status transition."""
        if not isinstance(new_status, TaskStatus):
            new_status = TaskStatus(str(new_status))

        # Stale guard: do not allow transitioning out of terminal states unless forced
        if not force and self.status.is_terminal and new_status != self.status:
            raise ValueError(
                f"Cannot transition terminal task '{self.task_id}' from {self.status.value} to {new_status.value}."
            )

        if not force and not is_legal_transition(self.status, new_status):
            raise ValueError(
                f"Illegal transition for task '{self.task_id}' from {self.status.value} to {new_status.value}."
            )

        self.status = new_status
        now = time.time()
        if new_status == TaskStatus.EXECUTING and self.started_at is None:
            self.started_at = now
        elif new_status.is_terminal and self.completed_at is None:
            self.completed_at = now

    @property
    def is_ready(self) -> bool:
        return self.status == TaskStatus.READY

    @property
    def is_blocked(self) -> bool:
        return self.status == TaskStatus.BLOCKED

    @property
    def is_terminal(self) -> bool:
        return self.status.is_terminal

    @property
    def is_active(self) -> bool:
        return self.status.is_active

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "goal_id": self.goal_id,
            "workflow_type": self.workflow_type.value,
            "operation": self.operation,
            "description": self.description,
            "inputs": self.inputs,
            "dependencies": [d.to_dict() for d in self.dependencies],
            "required_resources": self.required_resources,
            "priority": self.priority,
            "status": self.status.value,
            "retry_policy": self.retry_policy,
            "completion_criteria": self.completion_criteria,
            "verification_policy": self.verification_policy,
            "session_id": self.session_id,
            "assigned_agent": self.assigned_agent,
            "result": self.result.to_dict() if self.result else None,
            "error": self.error,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TaskNode":
        wf_raw = data.get("workflow_type", "generic")
        try:
            wf = WorkflowType(str(wf_raw).lower())
        except ValueError:
            wf = WorkflowType.GENERIC

        st_raw = data.get("status", "CREATED")
        try:
            st = TaskStatus(str(st_raw))
        except ValueError:
            st = TaskStatus.CREATED

        deps_raw = data.get("dependencies", [])
        deps = [
            TaskDependency.from_dict(d) if isinstance(d, dict) else TaskDependency(task_id=str(d))
            for d in deps_raw
        ]

        res_dict = data.get("result")
        res = TaskResult.from_dict(res_dict) if res_dict else None

        return cls(
            task_id=str(data.get("task_id", "")),
            goal_id=str(data.get("goal_id", "")),
            workflow_type=wf,
            operation=str(data.get("operation", "")),
            description=str(data.get("description", "")),
            inputs=dict(data.get("inputs", {})),
            dependencies=deps,
            required_resources=list(data.get("required_resources", [])),
            priority=int(data.get("priority", 50)),
            status=st,
            retry_policy=dict(data.get("retry_policy", {"max_retries": 1, "backoff_s": 1.0})),
            completion_criteria=dict(data.get("completion_criteria", {})),
            verification_policy=dict(data.get("verification_policy", {})),
            session_id=str(data.get("session_id", "default_session")),
            assigned_agent=data.get("assigned_agent"),
            result=res,
            error=data.get("error"),
            created_at=data.get("created_at", time.time()),
            started_at=data.get("started_at"),
            completed_at=data.get("completed_at"),
            metadata=dict(data.get("metadata", {})),
        )


@dataclass
class Goal:
    """User-level or orchestration-level goal enclosing one or more tasks."""
    goal_id: str = field(default_factory=lambda: f"goal_{uuid.uuid4().hex[:8]}")
    session_id: str = "default_session"
    summary: str = ""
    request_id: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    completed_at: Optional[float] = None
    status: str = "CREATED"  # CREATED, RUNNING, COMPLETED, PARTIAL, FAILED, CANCELLED

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goal_id": self.goal_id,
            "session_id": self.session_id,
            "summary": self.summary,
            "request_id": self.request_id,
            "created_at": self.created_at,
            "completed_at": self.completed_at,
            "status": self.status,
        }


@dataclass
class TaskGraphContract:
    """Structured contract representation of a TaskGraph."""
    graph_id: str = field(default_factory=lambda: f"graph_{uuid.uuid4().hex[:8]}")
    goal_id: str = ""
    session_id: str = "default_session"
    summary: str = ""
    tasks: List[TaskNode] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "graph_id": self.graph_id,
            "goal_id": self.goal_id,
            "session_id": self.session_id,
            "summary": self.summary,
            "tasks": [t.to_dict() for t in self.tasks],
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TaskGraphContract":
        tasks_data = data.get("tasks", [])
        tasks = [TaskNode.from_dict(t) if isinstance(t, dict) else t for t in tasks_data]
        return cls(
            graph_id=data.get("graph_id", f"graph_{uuid.uuid4().hex[:8]}"),
            goal_id=data.get("goal_id", ""),
            session_id=data.get("session_id", "default_session"),
            summary=data.get("summary", ""),
            tasks=tasks,
            created_at=data.get("created_at", time.time()),
        )
