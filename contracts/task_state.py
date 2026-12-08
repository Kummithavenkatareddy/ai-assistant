"""
Canonical Task and Session State Contracts for Sam.
contracts/task_state.py

Defines the single authoritative persistent representation for executing tasks in Sam.
Guarantees:
- Strict state machine enforcement across explicit lifecycle states.
- Authoritative execution parameters, checkpoints, verified artifacts, and recovery metadata.
- Complete architectural separation between conversation transcript messages and task state.
"""

from __future__ import annotations

import time
import json
from enum import Enum
from dataclasses import dataclass, field, asdict
from typing import Optional, Dict, Any, List, Set, Union
from contracts.execution_identity import generate_task_id, generate_session_id


class TaskStateEnum(str, Enum):
    """Authoritative explicit lifecycle states for an executing task."""
    CREATED = "CREATED"
    QUEUED = "QUEUED"
    PLANNING = "PLANNING"
    RUNNING = "RUNNING"
    WAITING_FOR_USER = "WAITING_FOR_USER"
    WAITING_FOR_RESOURCE = "WAITING_FOR_RESOURCE"
    PAUSED = "PAUSED"
    RECOVERING = "RECOVERING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"
    PARTIALLY_COMPLETED = "PARTIALLY_COMPLETED"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"


class FailureClassification(str, Enum):
    """Authoritative taxonomy of execution and planning failures."""
    TRANSIENT = "transient"
    RECOVERABLE = "recoverable"
    USER_INPUT_REQUIRED = "user_input_required"
    PERMISSION_REQUIRED = "permission_required"
    PROVIDER_FAILURE = "provider_failure"
    INVALID_ACTION = "invalid_action"
    ENVIRONMENT_FAILURE = "environment_failure"
    TERMINAL_GOAL_FAILURE = "terminal_goal_failure"


TERMINAL_TASK_STATES: frozenset[str] = frozenset({
    TaskStateEnum.COMPLETED.value,
    TaskStateEnum.FAILED.value,
    TaskStateEnum.CANCELLED.value,
    TaskStateEnum.EXPIRED.value,
    TaskStateEnum.PARTIALLY_COMPLETED.value,
})

# Permitted state transitions in the lifecycle
VALID_TASK_TRANSITIONS: Dict[str, Set[str]] = {
    TaskStateEnum.CREATED.value: {
        TaskStateEnum.QUEUED.value,
        TaskStateEnum.PLANNING.value,
        TaskStateEnum.RUNNING.value,
        TaskStateEnum.WAITING_FOR_USER.value,
        TaskStateEnum.WAITING_FOR_RESOURCE.value,
        TaskStateEnum.CANCELLED.value,
        TaskStateEnum.FAILED.value,
    },
    TaskStateEnum.QUEUED.value: {
        TaskStateEnum.PLANNING.value,
        TaskStateEnum.RUNNING.value,
        TaskStateEnum.WAITING_FOR_USER.value,
        TaskStateEnum.WAITING_FOR_RESOURCE.value,
        TaskStateEnum.CANCELLED.value,
        TaskStateEnum.FAILED.value,
    },
    TaskStateEnum.PLANNING.value: {
        TaskStateEnum.RUNNING.value,
        TaskStateEnum.WAITING_FOR_USER.value,
        TaskStateEnum.WAITING_FOR_RESOURCE.value,
        TaskStateEnum.PAUSED.value,
        TaskStateEnum.RECOVERING.value,
        TaskStateEnum.CANCELLED.value,
        TaskStateEnum.FAILED.value,
    },
    TaskStateEnum.RUNNING.value: {
        TaskStateEnum.PLANNING.value,
        TaskStateEnum.WAITING_FOR_USER.value,
        TaskStateEnum.WAITING_FOR_RESOURCE.value,
        TaskStateEnum.PAUSED.value,
        TaskStateEnum.RECOVERING.value,
        TaskStateEnum.VERIFYING.value,
        TaskStateEnum.COMPLETED.value,
        TaskStateEnum.FAILED.value,
        TaskStateEnum.CANCELLED.value,
    },
    TaskStateEnum.WAITING_FOR_USER.value: {
        TaskStateEnum.RUNNING.value,
        TaskStateEnum.PLANNING.value,
        TaskStateEnum.QUEUED.value,
        TaskStateEnum.PAUSED.value,
        TaskStateEnum.CANCELLED.value,
        TaskStateEnum.FAILED.value,
        TaskStateEnum.EXPIRED.value,
    },
    TaskStateEnum.WAITING_FOR_RESOURCE.value: {
        TaskStateEnum.RUNNING.value,
        TaskStateEnum.PLANNING.value,
        TaskStateEnum.PAUSED.value,
        TaskStateEnum.RECOVERING.value,
        TaskStateEnum.CANCELLED.value,
        TaskStateEnum.FAILED.value,
    },
    TaskStateEnum.PAUSED.value: {
        TaskStateEnum.RUNNING.value,
        TaskStateEnum.WAITING_FOR_USER.value,
        TaskStateEnum.WAITING_FOR_RESOURCE.value,
        TaskStateEnum.CANCELLED.value,
        TaskStateEnum.FAILED.value,
    },
    TaskStateEnum.RECOVERING.value: {
        TaskStateEnum.RECOVERING.value,
        TaskStateEnum.RUNNING.value,
        TaskStateEnum.PLANNING.value,
        TaskStateEnum.WAITING_FOR_USER.value,
        TaskStateEnum.WAITING_FOR_RESOURCE.value,
        TaskStateEnum.COMPLETED.value,
        TaskStateEnum.FAILED.value,
        TaskStateEnum.CANCELLED.value,
    },
    TaskStateEnum.VERIFYING.value: {
        TaskStateEnum.COMPLETED.value,
        TaskStateEnum.RUNNING.value,
        TaskStateEnum.RECOVERING.value,
        TaskStateEnum.FAILED.value,
        TaskStateEnum.CANCELLED.value,
    },
    # Terminal states have no valid onward transitions
    TaskStateEnum.COMPLETED.value: set(),
    TaskStateEnum.FAILED.value: set(),
    TaskStateEnum.CANCELLED.value: set(),
    TaskStateEnum.EXPIRED.value: set(),
}


VALID_TASK_TRANSITIONS["PARTIALLY_COMPLETED"] = set()
VALID_TASK_TRANSITIONS["OUTCOME_UNKNOWN"] = {"VERIFYING", "WAITING_FOR_USER"}
for _state in ("RUNNING", "VERIFYING", "RECOVERING"):
    VALID_TASK_TRANSITIONS[_state].update({"PARTIALLY_COMPLETED", "OUTCOME_UNKNOWN", "WAITING_FOR_USER"})
VALID_TASK_TRANSITIONS[TaskStateEnum.WAITING_FOR_USER.value].update({
    TaskStateEnum.RECOVERING.value,
    TaskStateEnum.PARTIALLY_COMPLETED.value,
    TaskStateEnum.OUTCOME_UNKNOWN.value,
})


def is_valid_task_transition(
    from_state: Union[str, TaskStateEnum],
    to_state: Union[str, TaskStateEnum]
) -> bool:
    """
    Evaluates whether a lifecycle transition between two canonical task states is permitted.
    Terminal states have zero valid forward transitions.
    """
    norm_from = from_state.value if isinstance(from_state, TaskStateEnum) else str(from_state).upper().strip()
    norm_to = to_state.value if isinstance(to_state, TaskStateEnum) else str(to_state).upper().strip()

    if norm_from in TERMINAL_TASK_STATES:
        return False
    if norm_from == norm_to:
        return True
    allowed = VALID_TASK_TRANSITIONS.get(norm_from, set())
    return norm_to in allowed


# Mapping between Canonical TaskStateEnum and TaskGraph TaskStatus
CANONICAL_TO_GRAPH_STATUS_MAP: Dict[str, str] = {
    TaskStateEnum.CREATED.value: "RECEIVED",
    TaskStateEnum.QUEUED.value: "READY",
    TaskStateEnum.PLANNING.value: "PLANNING",
    TaskStateEnum.RUNNING.value: "EXECUTING",
    TaskStateEnum.WAITING_FOR_USER.value: "WAITING_FOR_CONFIRMATION",
    TaskStateEnum.WAITING_FOR_RESOURCE.value: "WAITING_FOR_RESOURCE",
    TaskStateEnum.PAUSED.value: "READY",
    TaskStateEnum.RECOVERING.value: "EXECUTING",
    TaskStateEnum.VERIFYING.value: "VERIFYING",
    TaskStateEnum.COMPLETED.value: "COMPLETED",
    TaskStateEnum.FAILED.value: "FAILED",
    TaskStateEnum.CANCELLED.value: "CANCELLED",
    TaskStateEnum.EXPIRED.value: "TIMEOUT",
    TaskStateEnum.PARTIALLY_COMPLETED.value: "PARTIALLY_COMPLETED",
    TaskStateEnum.OUTCOME_UNKNOWN.value: "OUTCOME_UNKNOWN",
}

GRAPH_TO_CANONICAL_STATUS_MAP: Dict[str, str] = {
    "RECEIVED": TaskStateEnum.CREATED.value,
    "CLASSIFIED": TaskStateEnum.CREATED.value,
    "PLANNING": TaskStateEnum.PLANNING.value,
    "READY": TaskStateEnum.QUEUED.value,
    "WAITING_FOR_DEPENDENCY": TaskStateEnum.QUEUED.value,
    "WAITING_FOR_RESOURCE": TaskStateEnum.WAITING_FOR_RESOURCE.value,
    "WAITING_FOR_CONFIRMATION": TaskStateEnum.WAITING_FOR_USER.value,
    "EXECUTING": TaskStateEnum.RUNNING.value,
    "VERIFYING": TaskStateEnum.VERIFYING.value,
    "COMPLETED": TaskStateEnum.COMPLETED.value,
    "PARTIALLY_COMPLETED": TaskStateEnum.PARTIALLY_COMPLETED.value,
    "OUTCOME_UNKNOWN": TaskStateEnum.OUTCOME_UNKNOWN.value,
    "FAILED": TaskStateEnum.FAILED.value,
    "CANCELLED": TaskStateEnum.CANCELLED.value,
    "SKIPPED": TaskStateEnum.COMPLETED.value,
    "AMBIGUOUS": TaskStateEnum.WAITING_FOR_USER.value,
    "TIMEOUT": TaskStateEnum.FAILED.value,
    "REJECTED": TaskStateEnum.CANCELLED.value,
}

# Mapping between Canonical TaskStateEnum and execution_attempts status
CANONICAL_TO_ATTEMPT_STATUS_MAP: Dict[str, str] = {
    TaskStateEnum.RUNNING.value: "INVOKING",
    TaskStateEnum.RECOVERING.value: "PREPARING",
    TaskStateEnum.VERIFYING.value: "INVOKING",
    TaskStateEnum.COMPLETED.value: "COMPLETED",
    TaskStateEnum.FAILED.value: "FAILED",
    TaskStateEnum.CANCELLED.value: "FAILED",
    TaskStateEnum.EXPIRED.value: "TIMEOUT",
    TaskStateEnum.OUTCOME_UNKNOWN.value: "OUTCOME_UNKNOWN",
}

# Mapping between Canonical TaskStateEnum and trusted_approvals status
CANONICAL_TO_APPROVAL_STATUS_MAP: Dict[str, str] = {
    TaskStateEnum.WAITING_FOR_USER.value: "PENDING",
    TaskStateEnum.RUNNING.value: "CLAIMED",
    TaskStateEnum.COMPLETED.value: "CONSUMED",
    TaskStateEnum.CANCELLED.value: "REVOKED",
    TaskStateEnum.FAILED.value: "CONSUMED",
    TaskStateEnum.EXPIRED.value: "EXPIRED",
}

# Authoritative State Ownership Matrix: defines which component has authority to initiate state updates
STATE_OWNERSHIP_MATRIX: Dict[str, Dict[str, Any]] = {
    "MainAgent": {
        "allowed_operations": ["classify_intent"],
        "can_mutate_canonical_state": False,
        "description": "Classifies incoming text/voice into IntentDecision; does not own or mutate task state.",
    },
    "PlannerAgent": {
        "allowed_operations": ["propose_plan", "replan"],
        "can_mutate_canonical_state": False,
        "description": "Generates declarative PlanProposalContract; cannot mutate task state or execute tools.",
    },
    "ExecutorAgent": {
        "allowed_operations": ["prepare_parameters", "report_execution"],
        "can_mutate_canonical_state": False,
        "description": "Derives tool arguments and reports StepExecutionReport; does not decide task terminal state.",
    },
    "VerifierAgent": {
        "allowed_operations": ["inspect_evidence", "report_verification"],
        "can_mutate_canonical_state": False,
        "description": "Performs read-only post-condition verification and reports VerificationReport.",
    },
    "AuthoritativeOrchestrator": {
        "allowed_operations": ["submit_task", "accept_plan", "assign_step", "coordinate_approval", "finalize_task"],
        "can_mutate_canonical_state": True,
        "description": "Deterministic control plane coordinating turn lifecycle and directing TaskStateStore transitions.",
    },
    "TaskStateStore": {
        "allowed_operations": ["persist", "transition_canonical_task", "atomic_conditional_update"],
        "can_mutate_canonical_state": True,
        "description": "Authoritative database persistence layer enforcing optimistic concurrency, leases, and invariants.",
    },
    "ApprovalManager": {
        "allowed_operations": ["request_approval", "grant_approval", "issue_capability", "consume_approval"],
        "can_mutate_canonical_state": False,
        "description": "Cryptographically secured ledger authorizing sensitive actions; manages capability tokens.",
    },
}


@dataclass
class CanonicalTaskState:
    """
    Authoritative, persistent representation for an executing task in Sam.

    Maintains all execution attributes, constraints, recovery metadata,
    and verified outputs. Distinct from conversation message logs.
    """
    task_id: str = field(default_factory=generate_task_id)
    session_id: str = field(default_factory=generate_session_id)
    conversation_id: str = "default_conversation"
    parent_task_id: Optional[str] = None
    goal: str = ""
    intent: str = ""
    status: str = TaskStateEnum.CREATED.value
    priority: str = "NORMAL"
    current_milestone: Optional[str] = None
    current_state: str = TaskStateEnum.CREATED.value
    variables: Dict[str, Any] = field(default_factory=dict)
    constraints: List[str] = field(default_factory=list)
    required_resources: List[str] = field(default_factory=list)
    active_agent: Optional[str] = None
    active_tool: Optional[str] = None
    pending_question: Optional[str] = None
    pending_user_input: Optional[Any] = None
    pending_input_schema: Optional[Dict[str, Any]] = None
    waiting_reason: Optional[str] = None
    waiting_since: Optional[float] = None
    resumable: bool = True
    checkpoints: List[Dict[str, Any]] = field(default_factory=list)
    verified_artifacts: List[Dict[str, Any]] = field(default_factory=list)
    recovery_state: Dict[str, Any] = field(default_factory=dict)
    failure_classification: Optional[str] = None
    retry_count: int = 0
    task_deadline: Optional[float] = None
    context_version: int = 1
    task_version: int = 1
    active_plan_id: Optional[str] = None
    active_plan_version: int = 0
    modification_pending: bool = False
    pending_modification_id: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    completed_at: Optional[float] = None

    def __post_init__(self) -> None:
        # Normalize status to uppercase string
        if isinstance(self.status, TaskStateEnum):
            self.status = self.status.value
        else:
            self.status = str(self.status).upper()
        if not self.current_state:
            self.current_state = self.status
        if self.failure_classification and isinstance(self.variables, dict):
            self.variables["failure_classification"] = self.failure_classification
        elif isinstance(self.variables, dict) and "failure_classification" in self.variables and not self.failure_classification:
            self.failure_classification = self.variables["failure_classification"]

    @property
    def is_terminal(self) -> bool:
        """Returns True if the task has reached an irreversible terminal state."""
        return self.status in TERMINAL_TASK_STATES

    def can_transition_to(self, target_state: Union[str, TaskStateEnum]) -> bool:
        """Evaluates whether transitioning to target_state is permitted from current status."""
        target = target_state.value if isinstance(target_state, TaskStateEnum) else str(target_state).upper()
        if self.is_terminal:
            return False
        allowed = VALID_TASK_TRANSITIONS.get(self.status, set())
        return target in allowed

    def add_checkpoint(self, milestone: str, summary: str = "", metadata: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Appends a durable checkpoint representing verified milestone completion."""
        now = time.time()
        cp = {
            "checkpoint_id": f"cp_{len(self.checkpoints) + 1}",
            "milestone": milestone,
            "summary": summary,
            "timestamp": now,
            "metadata": metadata or {},
        }
        self.checkpoints.append(cp)
        self.current_milestone = milestone
        self.context_version += 1
        self.updated_at = now
        return cp

    def add_verified_artifact(self, artifact_type: str, uri_or_content: Any, metadata: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Records an independently verified artifact produced by this task."""
        now = time.time()
        art = {
            "artifact_id": f"art_{len(self.verified_artifacts) + 1}",
            "artifact_type": artifact_type,
            "content": uri_or_content,
            "timestamp": now,
            "metadata": metadata or {},
        }
        self.verified_artifacts.append(art)
        self.context_version += 1
        self.updated_at = now
        return art

    def park_waiting_for_user(
        self,
        question: str,
        reason: str = "",
        input_schema: Optional[Dict[str, Any]] = None,
        waiting_since: Optional[float] = None,
        resumable: bool = True
    ) -> None:
        """Parks the task waiting for user clarification or input."""
        now = time.time()
        self.status = TaskStateEnum.WAITING_FOR_USER.value
        self.current_state = TaskStateEnum.WAITING_FOR_USER.value
        self.pending_question = question
        self.waiting_reason = reason or "Clarification required from user"
        self.pending_user_input = None
        self.pending_input_schema = dict(input_schema) if input_schema else {}
        self.waiting_since = waiting_since if waiting_since is not None else now
        self.resumable = resumable
        self.context_version += 1
        self.updated_at = now

    def resume_from_user(self, user_input: Any, next_state: str = TaskStateEnum.RUNNING.value) -> None:
        """Resumes a parked task with user provided input and updates task variables."""
        now = time.time()
        self.status = next_state
        self.current_state = next_state
        self.pending_user_input = user_input
        self.pending_question = None
        self.waiting_reason = None
        self.pending_input_schema = None
        self.waiting_since = None
        if isinstance(user_input, dict):
            if self.variables is None:
                self.variables = {}
            self.variables.update(user_input)
        self.context_version += 1
        self.updated_at = now

    def modify_task(self, variable_updates: Dict[str, Any], invalidate_milestones: bool = True, reason: str = "") -> None:
        """Modifies task variables, invalidates affected downstream assumptions/milestones, and increments version."""
        now = time.time()
        if self.variables is None:
            self.variables = {}
        self.variables.update(variable_updates)
        if invalidate_milestones:
            self.current_milestone = None
        self.context_version += 1
        self.updated_at = now

    def record_recovery(self, reason: str, error_details: Optional[Dict[str, Any]] = None) -> None:
        """Transitions task into RECOVERING and updates retry and recovery telemetry."""
        now = time.time()
        self.status = TaskStateEnum.RECOVERING.value
        self.current_state = TaskStateEnum.RECOVERING.value
        self.retry_count += 1
        self.context_version += 1
        self.recovery_state = {
            "last_recovery_at": now,
            "reason": reason,
            "retry_count": self.retry_count,
            "details": error_details or {},
        }
        self.updated_at = now

    def to_dict(self) -> Dict[str, Any]:
        """Serializes CanonicalTaskState to a JSON-serializable dictionary."""
        vars_dict = dict(self.variables) if isinstance(self.variables, dict) else {}
        if self.failure_classification:
            vars_dict["failure_classification"] = self.failure_classification

        return {
            "task_id": self.task_id,
            "session_id": self.session_id,
            "conversation_id": self.conversation_id,
            "parent_task_id": self.parent_task_id,
            "goal": self.goal,
            "intent": self.intent,
            "status": self.status,
            "priority": self.priority,
            "current_milestone": self.current_milestone,
            "current_state": self.current_state,
            "variables": vars_dict,
            "constraints": self.constraints,
            "required_resources": self.required_resources,
            "active_agent": self.active_agent,
            "active_tool": self.active_tool,
            "pending_question": self.pending_question,
            "pending_user_input": self.pending_user_input,
            "pending_input_schema": self.pending_input_schema,
            "waiting_reason": self.waiting_reason,
            "waiting_since": self.waiting_since,
            "resumable": self.resumable,
            "checkpoints": self.checkpoints,
            "verified_artifacts": self.verified_artifacts,
            "recovery_state": self.recovery_state,
            "retry_count": self.retry_count,
            "task_deadline": self.task_deadline,
            "context_version": self.context_version,
            "task_version": self.task_version,
            "active_plan_id": self.active_plan_id,
            "active_plan_version": self.active_plan_version,
            "modification_pending": self.modification_pending,
            "pending_modification_id": self.pending_modification_id,
            "failure_classification": self.failure_classification,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "completed_at": self.completed_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CanonicalTaskState":
        """Instantiates CanonicalTaskState from a dictionary."""
        d = dict(data)
        d["task_version"] = int(d.get("task_version", 1))
        # Parse json strings if loaded from raw SQL
        for field_name in ("variables", "recovery_state", "pending_input_schema"):
            if isinstance(d.get(field_name), str):
                try:
                    d[field_name] = json.loads(d[field_name])
                except Exception:
                    d[field_name] = {}
        for field_name in ("constraints", "required_resources", "checkpoints", "verified_artifacts"):
            if isinstance(d.get(field_name), str):
                try:
                    d[field_name] = json.loads(d[field_name])
                except Exception:
                    d[field_name] = []
        if isinstance(d.get("pending_user_input"), str):
            try:
                # Try parsing as JSON object/array if it looks like one
                raw_input = d["pending_user_input"].strip()
                if (raw_input.startswith("{") and raw_input.endswith("}")) or (raw_input.startswith("[") and raw_input.endswith("]")):
                    d["pending_user_input"] = json.loads(raw_input)
            except Exception:
                pass

        return cls(
            task_id=d.get("task_id", ""),
            session_id=d.get("session_id", ""),
            conversation_id=d.get("conversation_id", "default_conversation"),
            parent_task_id=d.get("parent_task_id"),
            goal=d.get("goal", ""),
            intent=d.get("intent", ""),
            status=d.get("status", TaskStateEnum.CREATED.value),
            priority=d.get("priority", "NORMAL"),
            current_milestone=d.get("current_milestone"),
            current_state=d.get("current_state", d.get("status", TaskStateEnum.CREATED.value)),
            variables=d.get("variables") if isinstance(d.get("variables"), dict) else {},
            constraints=d.get("constraints") if isinstance(d.get("constraints"), list) else [],
            required_resources=d.get("required_resources") if isinstance(d.get("required_resources"), list) else [],
            active_agent=d.get("active_agent"),
            active_tool=d.get("active_tool"),
            pending_question=d.get("pending_question"),
            pending_user_input=d.get("pending_user_input"),
            pending_input_schema=d.get("pending_input_schema") if isinstance(d.get("pending_input_schema"), dict) else {},
            waiting_reason=d.get("waiting_reason"),
            waiting_since=float(d["waiting_since"]) if d.get("waiting_since") is not None else None,
            resumable=bool(d.get("resumable", True)),
            checkpoints=d.get("checkpoints") if isinstance(d.get("checkpoints"), list) else [],
            verified_artifacts=d.get("verified_artifacts") if isinstance(d.get("verified_artifacts"), list) else [],
            recovery_state=d.get("recovery_state") if isinstance(d.get("recovery_state"), dict) else {},
            failure_classification=d.get("failure_classification") or (d.get("variables", {}).get("failure_classification") if isinstance(d.get("variables"), dict) else None),
            retry_count=int(d.get("retry_count", 0)),
            task_deadline=d.get("task_deadline"),
            context_version=int(d.get("context_version", 1)),
            task_version=int(d.get("task_version", 1)),
            active_plan_id=d.get("active_plan_id") or None,
            active_plan_version=int(d.get("active_plan_version") or 0),
            modification_pending=bool(d.get("modification_pending", False)),
            pending_modification_id=d.get("pending_modification_id") or None,
            created_at=float(d.get("created_at", time.time())),
            updated_at=float(d.get("updated_at", time.time())),
            completed_at=d.get("completed_at"),
        )


__all__ = [
    "TaskStateEnum",
    "FailureClassification",
    "TERMINAL_TASK_STATES",
    "VALID_TASK_TRANSITIONS",
    "is_valid_task_transition",
    "CANONICAL_TO_GRAPH_STATUS_MAP",
    "GRAPH_TO_CANONICAL_STATUS_MAP",
    "CANONICAL_TO_ATTEMPT_STATUS_MAP",
    "CANONICAL_TO_APPROVAL_STATUS_MAP",
    "STATE_OWNERSHIP_MATRIX",
    "CanonicalTaskState",
]
