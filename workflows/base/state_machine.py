"""
Canonical Base Workflow State Machine for Sam V2.
Migrated to workflows/base/state_machine.py during Phase E8.

Provides deterministic, inspectable state machine foundation for multi-step workflows.
"""

from __future__ import annotations

import time
import uuid
from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List, Tuple, Set

from logs.logger import logger
from interaction.pending.pending_interaction import PendingInteraction, get_pending_interaction_manager
from core.task_context import TaskContext


class InvalidWorkflowTransitionError(Exception):
    """Raised when an illegal or unsupported workflow state transition is attempted."""
    pass


class WorkflowType(str, Enum):
    WHATSAPP = "WHATSAPP"
    SPOTIFY = "SPOTIFY"
    BROWSER_SEARCH = "BROWSER_SEARCH"
    CROSS_APP = "CROSS_APP"
    GENERIC = "GENERIC"


class WorkflowOutcomeStatus(str, Enum):
    """Normalized outcome status for workflow execution."""
    SUCCESS = "SUCCESS"
    RETRYABLE_FAILURE = "RETRYABLE_FAILURE"
    VERIFICATION_FAILURE = "VERIFICATION_FAILURE"
    USER_REQUIRED = "USER_REQUIRED"
    WAITING_FOR_USER = "WAITING_FOR_USER"
    WAITING_FOR_CONFIRMATION = "WAITING_FOR_CONFIRMATION"
    CANCELLED = "CANCELLED"
    TIMEOUT = "TIMEOUT"
    EXPIRED = "EXPIRED"
    PERMANENT_FAILURE = "PERMANENT_FAILURE"
    PAUSED = "PAUSED"


@dataclass
class WorkflowOutcome:
    """Normalized outcome exposed by the workflow engine to the Orchestrator."""
    workflow_id: str
    status: WorkflowOutcomeStatus
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    reason: str = ""
    history: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "status": self.status.value if hasattr(self.status, "value") else str(self.status),
            "result": self.result,
            "error": self.error,
            "reason": self.reason,
            "history": self.history,
        }


class BaseWorkflowStateMachine:
    """Base class for explicit stateful workflows."""

    def __init__(
        self,
        workflow_id: Optional[str] = None,
        goal_id: Optional[str] = None,
        session_id: str = "default_session",
        workflow_type: WorkflowType = WorkflowType.GENERIC,
        initial_state: str = "INIT",
        slots: Optional[Dict[str, Any]] = None,
        required_slots: Optional[List[str]] = None,
        missing_slots: Optional[List[str]] = None,
    ) -> None:
        self.workflow_id: str = workflow_id or f"wf_{uuid.uuid4().hex[:8]}"
        self.goal_id: str = goal_id or f"goal_{uuid.uuid4().hex[:8]}"
        self.session_id: str = session_id
        self.workflow_type: WorkflowType = workflow_type
        self.current_state: str = initial_state
        self.previous_state: Optional[str] = None
        self.step_index: int = 0
        self.slots: Dict[str, Any] = dict(slots or {})
        self.required_slots: List[str] = list(required_slots or [])
        self.missing_slots: List[str] = list(missing_slots or [])
        self.waiting_for: Optional[str] = None
        self.prompt_question: Optional[str] = None
        self.history: List[Dict[str, Any]] = []
        self.created_at: float = time.time()
        self.last_activity: float = time.time()
        self.expires_at: float = time.time() + 300.0
        self.error: Optional[str] = None
        self.result: Optional[Dict[str, Any]] = None
        self.verification_details: Dict[str, Any] = {}
        self._record_transition(None, initial_state, "Initialization")

    @property
    def is_terminal(self) -> bool:
        return self.current_state in ("COMPLETED", "FAILED", "CANCELLED", "EXPIRED")

    @property
    def is_active(self) -> bool:
        return not self.is_terminal and self.current_state not in ("PAUSED", "INTERRUPTED")

    def touch(self) -> None:
        self.last_activity = time.time()

    def _record_transition(self, from_state: Optional[str], to_state: str, reason: str = "") -> None:
        self.history.append({
            "from_state": from_state,
            "to_state": to_state,
            "timestamp": time.time(),
            "reason": reason,
        })
        self.previous_state = from_state
        self.current_state = to_state
        self.last_activity = time.time()

    def get_allowed_transitions(self) -> Set[str]:
        """Returns the set of valid states that can be transitioned to from the current state."""
        return set(self.get_valid_transitions(self.current_state))

    def get_valid_transitions(self, state: str) -> List[str]:
        """Returns the list of valid next states. Override in subclasses."""
        return ["INIT", "ACTIVE", "RUNNING", "COMPLETED", "FAILED", "CANCELLED", "EXPIRED", "WAITING_FOR_CONFIRMATION", "WAITING_FOR_USER"]

    def transition_to(self, new_state: str, reason: str = "") -> None:
        """
        Validates and performs an explicit state transition.
        Raises InvalidWorkflowTransitionError if transition is illegal.
        """
        self.touch()
        allowed = self.get_allowed_transitions()
        terminal_and_control = {"FAILED", "CANCELLED", "INTERRUPTED", "PAUSED", "EXPIRED"}

        if new_state != self.current_state and new_state not in allowed and new_state not in terminal_and_control:
            raise InvalidWorkflowTransitionError(
                f"Illegal transition for {self.workflow_type.value} from '{self.current_state}' to '{new_state}'. "
                f"Allowed transitions: {allowed}"
            )

        old = self.current_state
        self._record_transition(old, new_state, reason)
        logger.info(f"[WorkflowStateMachine:{self.workflow_type.value}] {self.workflow_id} transition: {old} -> {new_state} (reason={reason})")

    def process_input(self, user_input: str) -> Dict[str, Any]:
        """Processes user input according to the current state. Subclasses implement specific logic."""
        raise NotImplementedError

    def get_next_action(self) -> Optional[Dict[str, Any]]:
        """Returns the next executable action for the current state, if applicable."""
        return None

    def verify_step(self, action_result: Dict[str, Any]) -> Tuple[bool, str]:
        """Verifies step execution and decides whether verification passed."""
        success = bool(action_result.get("success", False))
        verified = action_result.get("verified", success)
        if success and verified:
            return True, "STEP_VERIFIED"
        return False, f"VERIFICATION_FAILED_{action_result.get('error_type', 'UNKNOWN')}"

    def interrupt(self) -> None:
        self.transition_to("INTERRUPTED", reason="USER_INTERRUPT")

    def pause(self) -> None:
        self.transition_to("PAUSED", reason="WORKFLOW_PAUSED")

    def resume(self) -> None:
        if self.current_state in ("PAUSED", "INTERRUPTED") and self.previous_state:
            self.transition_to(self.previous_state, reason="WORKFLOW_RESUMED")

    def cancel(self) -> None:
        self.transition_to("CANCELLED", reason="USER_CANCELLED")
        pim = get_pending_interaction_manager()
        pim.cancel(self.goal_id)

    def complete(self, result: Optional[Dict[str, Any]] = None) -> None:
        self.result = result or {}
        self.transition_to("COMPLETED", reason="WORKFLOW_COMPLETED_SUCCESSFULLY")
        pim = get_pending_interaction_manager()
        pim.resolve(self.goal_id)

    def fail(self, error: str) -> None:
        self.error = error
        self.transition_to("FAILED", reason=f"WORKFLOW_FAILED: {error}")
        pim = get_pending_interaction_manager()
        pim.cancel(self.goal_id)

    def to_pending_interaction(self) -> PendingInteraction:
        """Converts the workflow state into a PendingInteraction representation."""
        return PendingInteraction(
            goal_id=self.goal_id,
            task_id=self.workflow_id,
            session_id=self.session_id,
            question=self.prompt_question or "",
            prompt_question=self.prompt_question or "",
            missing_slots=list(self.missing_slots),
            required_slots=list(self.required_slots),
            known_entities=dict(self.slots),
            action=self.workflow_type.value.lower(),
            current_state=self.current_state,
            waiting_for=self.waiting_for,
            created_at=self.created_at,
            expires_at=self.expires_at,
            status=self.current_state,
            resolved=self.is_terminal,
        )

    def get_outcome(self) -> WorkflowOutcome:
        """Returns the normalized outcome of the workflow for the Orchestrator."""
        if self.current_state == "COMPLETED":
            return WorkflowOutcome(
                workflow_id=self.workflow_id,
                status=WorkflowOutcomeStatus.SUCCESS,
                result=self.result,
                reason="WORKFLOW_COMPLETED_SUCCESSFULLY",
                history=list(self.history),
            )
        elif self.current_state == "CANCELLED":
            return WorkflowOutcome(
                workflow_id=self.workflow_id,
                status=WorkflowOutcomeStatus.CANCELLED,
                error=self.error,
                reason="WORKFLOW_CANCELLED",
                history=list(self.history),
            )
        elif self.current_state in ("WAITING_FOR_USER", "WAITING_FOR_CONTACT", "WAITING_FOR_MESSAGE", "WAITING_CONFIRMATION"):
            return WorkflowOutcome(
                workflow_id=self.workflow_id,
                status=WorkflowOutcomeStatus.USER_REQUIRED,
                reason=f"WAITING_FOR_{self.waiting_for or 'USER'}",
                history=list(self.history),
            )
        elif self.current_state == "FAILED":
            err_str = str(self.error or "")
            if "VERIFICATION" in err_str or "DELIVERY_UNVERIFIED" in err_str or "NOT_READY" in err_str:
                status = WorkflowOutcomeStatus.VERIFICATION_FAILURE
            elif "TIMEOUT" in err_str:
                status = WorkflowOutcomeStatus.TIMEOUT
            elif "RETRY" in err_str:
                status = WorkflowOutcomeStatus.RETRYABLE_FAILURE
            else:
                status = WorkflowOutcomeStatus.PERMANENT_FAILURE

            return WorkflowOutcome(
                workflow_id=self.workflow_id,
                status=status,
                error=self.error,
                reason=f"WORKFLOW_FAILED_{status.value}",
                history=list(self.history),
            )
        else:
            return WorkflowOutcome(
                workflow_id=self.workflow_id,
                status=WorkflowOutcomeStatus.USER_REQUIRED,
                reason=f"WORKFLOW_ACTIVE_{self.current_state}",
                history=list(self.history),
            )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "goal_id": self.goal_id,
            "session_id": self.session_id,
            "workflow_type": self.workflow_type.value if hasattr(self.workflow_type, "value") else str(self.workflow_type),
            "current_state": self.current_state,
            "previous_state": self.previous_state,
            "slots": self.slots,
            "required_slots": self.required_slots,
            "missing_slots": self.missing_slots,
            "created_at": self.created_at,
            "last_activity": self.last_activity,
            "history": self.history,
            "error": self.error,
        }


__all__ = [
    "InvalidWorkflowTransitionError",
    "WorkflowType",
    "WorkflowOutcomeStatus",
    "WorkflowOutcome",
    "BaseWorkflowStateMachine",
]
