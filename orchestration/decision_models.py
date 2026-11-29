"""
Orchestration Decision Models, Verification Enums & Contact Name Validation.
orchestration/decision_models.py
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class OrchestrationDecisionType(str, Enum):
    NEW_TASK = "NEW_TASK"
    CONTINUE_TASK = "CONTINUE_TASK"
    INTERRUPT_TASK = "INTERRUPT_TASK"
    CLARIFICATION_REQUIRED = "CLARIFICATION_REQUIRED"
    CONVERSATION = "CONVERSATION"
    CANCEL_TASK = "CANCEL_TASK"
    NO_ACTION = "NO_ACTION"


class ExecutionRoute(str, Enum):
    """Authoritative routing categories for execution delegation."""

    DETERMINISTIC_COMMAND = "DETERMINISTIC_COMMAND"
    APPLICATION_ACTION = "APPLICATION_ACTION"
    COMPLEX_TASK = "COMPLEX_TASK"
    WORKFLOW = "WORKFLOW"
    CONVERSATION = "CONVERSATION"
    CLARIFICATION_REQUIRED = "CLARIFICATION_REQUIRED"
    TASK_CONTROL = "TASK_CONTROL"
    UNSUPPORTED = "UNSUPPORTED"


class ExecutionMode(str, Enum):
    """Execution strategy decided authoritatively by the Orchestrator."""

    DIRECT = "DIRECT"
    PLANNED = "PLANNED"
    CONVERSATIONAL = "CONVERSATIONAL"
    CONTROL = "CONTROL"


class ActionVerificationStatus(str, Enum):
    """Execution and verification outcome status recognized by the Orchestrator."""

    ACTION_ACCEPTED = "ACTION_ACCEPTED"
    ACTION_EXECUTED = "ACTION_EXECUTED"
    ACTION_VERIFIED = "ACTION_VERIFIED"
    ACTION_FAILED = "ACTION_FAILED"
    ACTION_TIMED_OUT = "ACTION_TIMED_OUT"
    ACTION_NEEDS_RETRY = "ACTION_NEEDS_RETRY"
    ACTION_NEEDS_USER = "ACTION_NEEDS_USER"
    ACTION_UNSUPPORTED = "ACTION_UNSUPPORTED"


class RecoveryDecisionType(str, Enum):
    """Deterministic recovery decision emitted by the Orchestrator after action evaluation."""

    SUCCESS = "SUCCESS"
    TRANSIENT_FAILURE = "TRANSIENT_FAILURE"
    VERIFICATION_FAILURE = "VERIFICATION_FAILURE"
    USER_REQUIRED = "USER_REQUIRED"
    UNSUPPORTED = "UNSUPPORTED"
    PERMANENT_FAILURE = "PERMANENT_FAILURE"


@dataclass
class ActionResultEvaluation:
    """Evaluation of an action execution and verification outcome."""

    status: ActionVerificationStatus
    recovery_decision: RecoveryDecisionType
    can_proceed: bool
    reason: str = ""
    retry_allowed: bool = False
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status.value if hasattr(self.status, "value") else str(self.status),
            "recovery_decision": (
                self.recovery_decision.value if hasattr(self.recovery_decision, "value") else str(self.recovery_decision)
            ),
            "can_proceed": self.can_proceed,
            "reason": self.reason,
            "retry_allowed": self.retry_allowed,
            "details": self.details,
        }


@dataclass
class OrchestrationDecision:
    """Authoritative decision emitted by the central Orchestrator."""

    decision_type: OrchestrationDecisionType
    command: str
    source: str = "TEXT"
    request_id: str = ""
    target_goal_id: Optional[str] = None
    target_task_id: Optional[str] = None
    filled_slots: Dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    intent_type: str = "UNKNOWN"
    classification: str = "ACTION"
    execution_route: ExecutionRoute = ExecutionRoute.DETERMINISTIC_COMMAND
    execution_mode: ExecutionMode = ExecutionMode.DIRECT
    delegate: str = "DeterministicScheduler"
    plan: List[Dict[str, Any]] = field(default_factory=list)
    deterministic_response: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "decision_type": self.decision_type.value,
            "command": self.command,
            "source": self.source,
            "request_id": self.request_id,
            "target_goal_id": self.target_goal_id,
            "target_task_id": self.target_task_id,
            "filled_slots": self.filled_slots,
            "reason": self.reason,
            "intent_type": self.intent_type,
            "classification": self.classification,
            "execution_route": self.execution_route.value if hasattr(self.execution_route, "value") else str(self.execution_route),
            "execution_mode": self.execution_mode.value if hasattr(self.execution_mode, "value") else str(self.execution_mode),
            "delegate": self.delegate,
            "plan": self.plan,
            "deterministic_response": self.deterministic_response,
            "metadata": self.metadata,
        }


from capabilities.whatsapp.contact_resolver import is_valid_contact_name  # noqa: F401
