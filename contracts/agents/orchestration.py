"""
Orchestrator Control Plane Messages and Final Task Result Contracts for Sam V2 Multi-Agent Architecture.
contracts/agents/orchestration.py

Defines:
1. Control-plane interaction message types (task submission, plan request, step assignment, etc.).
2. FinalTaskResult: authoritative, immutable summary of completed, failed, cancelled, or uncertain tasks.
3. Explicit outcome taxonomy: COMPLETED, PARTIALLY_COMPLETED, FAILED, CANCELLED, OUTCOME_UNKNOWN, WAITING_FOR_USER.
4. Authoritative Orchestrator Invariant:
   Only the deterministic control plane (Orchestrator + TaskStateStore) transitions canonical task state.
   LLMs and agents produce proposals; they never mutate the canonical task state machine directly.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, field_validator, model_validator

from contracts.task_state import TaskStateEnum


class OrchestratorMessageType(str, Enum):
    """Authoritative message classifications for orchestration control plane."""
    TASK_SUBMISSION = "TASK_SUBMISSION"
    TASK_ACCEPTANCE = "TASK_ACCEPTANCE"
    PLAN_REQUEST = "PLAN_REQUEST"
    PLAN_ACCEPTANCE = "PLAN_ACCEPTANCE"
    PLAN_REJECTION = "PLAN_REJECTION"
    STEP_ASSIGNMENT = "STEP_ASSIGNMENT"
    EXECUTION_REPORT_RECEIPT = "EXECUTION_REPORT_RECEIPT"
    VERIFICATION_REQUEST = "VERIFICATION_REQUEST"
    VERIFICATION_REPORT_RECEIPT = "VERIFICATION_REPORT_RECEIPT"
    REPLAN_REQUEST = "REPLAN_REQUEST"
    CLARIFICATION_REQUEST = "CLARIFICATION_REQUEST"
    APPROVAL_REQUIRED_NOTIFICATION = "APPROVAL_REQUIRED_NOTIFICATION"
    CANCELLATION_REQUEST = "CANCELLATION_REQUEST"
    FINAL_TASK_RESULT = "FINAL_TASK_RESULT"


class FinalTaskOutcome(str, Enum):
    """
    Authoritative terminal/parking outcomes for a task.
    """
    COMPLETED = "COMPLETED"
    PARTIALLY_COMPLETED = "PARTIALLY_COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"
    WAITING_FOR_USER = "WAITING_FOR_USER"


# Mapping between FinalTaskOutcome and canonical persistent TaskStateEnum
OUTCOME_TO_TASK_STATE_MAP: Dict[FinalTaskOutcome, TaskStateEnum] = {
    FinalTaskOutcome.COMPLETED: TaskStateEnum.COMPLETED,
    FinalTaskOutcome.PARTIALLY_COMPLETED: TaskStateEnum.PARTIALLY_COMPLETED,
    FinalTaskOutcome.FAILED: TaskStateEnum.FAILED,
    FinalTaskOutcome.CANCELLED: TaskStateEnum.CANCELLED,
    FinalTaskOutcome.OUTCOME_UNKNOWN: TaskStateEnum.OUTCOME_UNKNOWN,
    FinalTaskOutcome.WAITING_FOR_USER: TaskStateEnum.WAITING_FOR_USER,
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class FinalTaskResult(BaseModel):
    """
    Authoritative end-of-task summary produced by the Orchestrator for delivery to user or caller.
    """
    task_id: str = Field(..., description="Canonical task identifier")
    session_id: str = Field(..., description="Session identifier")
    conversation_id: str = Field(default="default_conversation", description="Conversation thread identifier")
    goal: str = Field(..., description="Original goal or user command")
    outcome: FinalTaskOutcome = Field(..., description="Terminal or waiting outcome")
    summary: str = Field(..., description="User-facing concise summary of the outcome")
    completed_steps: List[str] = Field(default_factory=list, description="IDs of steps successfully executed")
    failed_steps: List[str] = Field(default_factory=list, description="IDs of steps that failed")
    verified_artifacts: List[Dict[str, Any]] = Field(default_factory=list, description="Structured artifacts verified for completed steps")
    verification_summary: Dict[str, Any] = Field(
        default_factory=dict,
        description="Summary of verification evaluations (verified count, failed count, skipped count)"
    )
    error_details: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Structured error information if outcome is FAILED or OUTCOME_UNKNOWN"
    )
    started_at_utc: str = Field(default_factory=_utc_now_iso, description="UTC start timestamp")
    completed_at_utc: str = Field(default_factory=_utc_now_iso, description="UTC completion timestamp")
    duration_seconds: float = Field(default=0.0, ge=0.0, description="Total execution duration in seconds")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Diagnostic telemetry metadata")

    model_config = {
        "extra": "forbid",
        "frozen": False,
        "populate_by_name": True,
    }

    @property
    def is_terminal(self) -> bool:
        """Returns True if the task has concluded and is not waiting for user interaction."""
        return self.outcome != FinalTaskOutcome.WAITING_FOR_USER

    @property
    def canonical_task_state(self) -> TaskStateEnum:
        """Maps outcome to authoritative TaskStateEnum."""
        return OUTCOME_TO_TASK_STATE_MAP.get(self.outcome, TaskStateEnum.FAILED)

    def to_dict(self) -> Dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=False)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> FinalTaskResult:
        return cls.model_validate(data)


class OrchestrationRequest(BaseModel):
    """Authoritative task submission request sent to the Orchestrator."""
    task_id: str = Field(default_factory=lambda: f"task_{uuid.uuid4().hex[:12]}")
    goal: str = Field(..., min_length=1, description="User command or goal description")
    session_id: str = Field(default="default_session", description="Associated session ID")
    conversation_id: str = Field(default="default_conversation", description="Conversation thread ID")
    parent_task_id: Optional[str] = Field(default=None, description="Optional parent task ID")
    priority: str = Field(default="NORMAL", description="Task priority (CRITICAL, HIGH, NORMAL, LOW)")
    parameters: Dict[str, Any] = Field(default_factory=dict, description="Task parameters or slots")
    deadline: Optional[datetime] = Field(default=None, description="Optional deadline for task completion")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Diagnostic and routing metadata")
    is_authorization: bool = Field(default=False, description="Flag invariant: request is not an authorization grant")

    model_config = {
        "extra": "forbid",
        "frozen": False,
        "populate_by_name": True,
    }

    @field_validator("metadata")
    @classmethod
    def validate_no_caller_bypass_flags(cls, v: Dict[str, Any]) -> Dict[str, Any]:
        forbidden_keys = {
            "skip_verification", "bypass_verification", "assume_verified",
            "force_verified", "trust_execution", "is_verified", "verified",
            "confirmed", "approved", "is_confirmed", "is_approved", "bypass_approval"
        }
        for key in forbidden_keys:
            if key in v and v[key] is True:
                raise ValueError(f"Security violation: caller-supplied bypass flag '{key}' is forbidden")
        return v

    def to_dict(self) -> Dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=False)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> OrchestrationRequest:
        return cls.model_validate(data)


class OrchestrationResponse(BaseModel):
    """Structured response acknowledging task acceptance, rejection, or control handling."""
    task_id: str = Field(..., description="Canonical task ID")
    status: str = Field(..., description="QUEUED, PLANNING, REJECTED, CANCELLED, CLARIFICATION_REQUIRED")
    message: str = Field(default="", description="Descriptive status message")
    accepted: bool = Field(default=True, description="Whether the request was accepted into the control plane")
    plan_id: Optional[str] = Field(default=None, description="Assigned plan ID if planning initiated")
    error: Optional[str] = Field(default=None, description="Error message if rejected")
    metadata: Dict[str, Any] = Field(default_factory=dict)

    model_config = {
        "extra": "forbid",
        "frozen": False,
        "populate_by_name": True,
    }

    def to_dict(self) -> Dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=False)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> OrchestrationResponse:
        return cls.model_validate(data)


__all__ = [
    "OrchestratorMessageType",
    "FinalTaskOutcome",
    "OUTCOME_TO_TASK_STATE_MAP",
    "FinalTaskResult",
    "OrchestrationRequest",
    "OrchestrationResponse",
]

