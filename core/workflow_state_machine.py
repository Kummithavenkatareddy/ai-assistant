"""
Explicit Workflow State Machines for Sam.

Provides deterministic, inspectable state machines for multi-step tasks:
1. WhatsApp Messaging Workflow (slot resolution, confirmation guard, sending, verification)
2. Spotify Playback Workflow (app launch, UI readiness verification, track search, playback verification)
3. Browser Search Workflow (browser launch, focus readiness, URL navigation / query search, load verification)

The Central Orchestrator remains the authoritative decision point for:
- create workflow
- continue workflow
- interrupt workflow
- cancel workflow
- resume workflow
- complete workflow
- fail workflow

The workflow state machine itself owns:
- current state
- required inputs / missing slots
- execution step
- verification
- transition conditions & state validation
"""

import time
import uuid
from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List, Tuple, Set

from logs.logger import logger
from core.pending_interaction import PendingInteraction, get_pending_interaction_manager
from core.task_context import TaskContext


class InvalidWorkflowTransitionError(Exception):
    """Raised when an illegal or unsupported workflow state transition is attempted."""
    pass


class WorkflowType(str, Enum):
    WHATSAPP = "WHATSAPP"
    SPOTIFY = "SPOTIFY"
    BROWSER_SEARCH = "BROWSER_SEARCH"
    GENERIC = "GENERIC"


class WorkflowOutcomeStatus(str, Enum):
    """Normalized outcome status for workflow execution."""
    SUCCESS = "SUCCESS"
    RETRYABLE_FAILURE = "RETRYABLE_FAILURE"
    VERIFICATION_FAILURE = "VERIFICATION_FAILURE"
    USER_REQUIRED = "USER_REQUIRED"
    CANCELLED = "CANCELLED"
    TIMEOUT = "TIMEOUT"
    PERMANENT_FAILURE = "PERMANENT_FAILURE"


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

    @property
    def is_terminal(self) -> bool:
        return self.current_state in ("COMPLETED", "FAILED", "CANCELLED")

    @property
    def is_active(self) -> bool:
        return not self.is_terminal and self.current_state not in ("PAUSED", "INTERRUPTED")

    def touch(self) -> None:
        self.last_activity = time.time()

    def get_allowed_transitions(self) -> Set[str]:
        """Returns the set of valid states that can be transitioned to from the current state."""
        return set()

    def transition_to(self, new_state: str, reason: str = "") -> None:
        """
        Validates and performs an explicit state transition.
        Raises InvalidWorkflowTransitionError if transition is illegal.
        """
        self.touch()
        allowed = self.get_allowed_transitions()
        # Terminal and interrupt transitions are globally allowed when active
        terminal_and_control = {"FAILED", "CANCELLED", "INTERRUPTED", "PAUSED"}

        if new_state != self.current_state and new_state not in allowed and new_state not in terminal_and_control:
            raise InvalidWorkflowTransitionError(
                f"Illegal transition for {self.workflow_type.value} from '{self.current_state}' to '{new_state}'. "
                f"Allowed transitions: {allowed}"
            )

        old = self.current_state
        self.previous_state = old
        self.current_state = new_state
        self.history.append({
            "from": old,
            "to": new_state,
            "reason": reason,
            "timestamp": time.time(),
        })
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

        return WorkflowOutcome(
            workflow_id=self.workflow_id,
            status=WorkflowOutcomeStatus.PERMANENT_FAILURE,
            error=self.error,
            reason=f"WORKFLOW_STATE_{self.current_state}",
            history=list(self.history),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "goal_id": self.goal_id,
            "session_id": self.session_id,
            "workflow_type": self.workflow_type.value,
            "current_state": self.current_state,
            "previous_state": self.previous_state,
            "step_index": self.step_index,
            "slots": dict(self.slots),
            "required_slots": list(self.required_slots),
            "missing_slots": list(self.missing_slots),
            "waiting_for": self.waiting_for,
            "prompt_question": self.prompt_question,
            "history": list(self.history),
            "created_at": self.created_at,
            "last_activity": self.last_activity,
            "expires_at": self.expires_at,
            "error": self.error,
            "result": self.result,
        }


class WhatsAppWorkflowStateMachine(BaseWorkflowStateMachine):
    """
    Explicit State Machine for WhatsApp Messaging:
    States:
    - INIT
    - WAITING_FOR_CONTACT
    - WAITING_FOR_MESSAGE
    - WAITING_CONFIRMATION
    - EXECUTING_SEND
    - VERIFYING_DELIVERY
    - COMPLETED
    - FAILED
    - CANCELLED
    - PAUSED
    - INTERRUPTED
    """

    TRANSITIONS = {
        "INIT": {"WAITING_FOR_CONTACT", "WAITING_FOR_MESSAGE", "WAITING_CONFIRMATION", "EXECUTING_SEND"},
        "WAITING_FOR_CONTACT": {"WAITING_FOR_MESSAGE", "WAITING_CONFIRMATION", "CANCELLED"},
        "WAITING_FOR_MESSAGE": {"WAITING_CONFIRMATION", "CANCELLED"},
        "WAITING_CONFIRMATION": {"EXECUTING_SEND", "CANCELLED"},
        "EXECUTING_SEND": {"VERIFYING_DELIVERY", "FAILED", "COMPLETED"},
        "VERIFYING_DELIVERY": {"COMPLETED", "FAILED", "EXECUTING_SEND"},
        "PAUSED": {"WAITING_FOR_CONTACT", "WAITING_FOR_MESSAGE", "WAITING_CONFIRMATION", "EXECUTING_SEND"},
        "INTERRUPTED": {"WAITING_FOR_CONTACT", "WAITING_FOR_MESSAGE", "WAITING_CONFIRMATION", "EXECUTING_SEND"},
        "COMPLETED": set(),
        "FAILED": set(),
        "CANCELLED": set(),
    }

    def __init__(
        self,
        workflow_id: Optional[str] = None,
        goal_id: Optional[str] = None,
        session_id: str = "default_session",
        contact: Optional[str] = None,
        message: Optional[str] = None,
        require_confirmation: bool = True,
    ) -> None:
        slots = {}
        if contact:
            slots["contact"] = contact
        if message:
            slots["message"] = message

        required_slots = ["contact", "message"]
        missing_slots = [s for s in required_slots if s not in slots]

        super().__init__(
            workflow_id=workflow_id,
            goal_id=goal_id,
            session_id=session_id,
            workflow_type=WorkflowType.WHATSAPP,
            initial_state="INIT",
            slots=slots,
            required_slots=required_slots,
            missing_slots=missing_slots,
        )
        self.require_confirmation = require_confirmation
        self._init_workflow()

    def get_allowed_transitions(self) -> Set[str]:
        return self.TRANSITIONS.get(self.current_state, set())

    def _init_workflow(self) -> None:
        """Determines initial state based on missing slots."""
        if "contact" in self.missing_slots:
            self.waiting_for = "contact"
            self.prompt_question = "Who would you like to message?"
            self.transition_to("WAITING_FOR_CONTACT", reason="MISSING_CONTACT_SLOT")
        elif "message" in self.missing_slots:
            self.waiting_for = "message"
            self.prompt_question = f"What message would you like to send to {self.slots.get('contact')}?"
            self.transition_to("WAITING_FOR_MESSAGE", reason="MISSING_MESSAGE_SLOT")
        elif self.require_confirmation:
            self.waiting_for = "confirmation"
            self.prompt_question = f"Send '{self.slots.get('message')}' to {self.slots.get('contact')} on WhatsApp?"
            self.transition_to("WAITING_CONFIRMATION", reason="AWAITING_CONFIRMATION")
        else:
            self.waiting_for = None
            self.prompt_question = None
            self.transition_to("EXECUTING_SEND", reason="ALL_SLOTS_READY")

    def process_input(self, user_input: str) -> Dict[str, Any]:
        """Processes input for WhatsApp multi-turn slots."""
        clean = (user_input or "").strip()
        lower = clean.lower().rstrip(".!?")

        if lower in ("cancel", "abort", "stop", "never mind", "no"):
            self.cancel()
            return {"status": "CANCELLED", "message": "Workflow cancelled by user."}

        if self.current_state == "WAITING_FOR_CONTACT":
            # Direct or extracted contact name
            from core.orchestrator import is_valid_contact_name
            if is_valid_contact_name(clean):
                self.slots["contact"] = clean
                self.missing_slots = [s for s in self.required_slots if s not in self.slots]
                if "message" in self.missing_slots:
                    self.waiting_for = "message"
                    self.prompt_question = f"What message would you like to send to {clean}?"
                    self.transition_to("WAITING_FOR_MESSAGE", reason="CONTACT_FILLED_AWAITING_MESSAGE")
                elif self.require_confirmation:
                    self.waiting_for = "confirmation"
                    self.prompt_question = f"Send '{self.slots.get('message')}' to {clean} on WhatsApp?"
                    self.transition_to("WAITING_CONFIRMATION", reason="CONTACT_FILLED_AWAITING_CONFIRMATION")
                else:
                    self.waiting_for = None
                    self.prompt_question = None
                    self.transition_to("EXECUTING_SEND", reason="CONTACT_FILLED_READY")
                return {"status": "CONTINUE", "slots": dict(self.slots), "next_state": self.current_state}
            return {"status": "RETRY", "message": "Please specify a valid contact name."}

        elif self.current_state == "WAITING_FOR_MESSAGE":
            if clean:
                self.slots["message"] = clean
                self.missing_slots = [s for s in self.required_slots if s not in self.slots]
                if self.require_confirmation:
                    self.waiting_for = "confirmation"
                    self.prompt_question = f"Send '{clean}' to {self.slots.get('contact')} on WhatsApp?"
                    self.transition_to("WAITING_CONFIRMATION", reason="MESSAGE_FILLED_AWAITING_CONFIRMATION")
                else:
                    self.waiting_for = None
                    self.prompt_question = None
                    self.transition_to("EXECUTING_SEND", reason="MESSAGE_FILLED_READY")
                return {"status": "CONTINUE", "slots": dict(self.slots), "next_state": self.current_state}
            return {"status": "RETRY", "message": "Please specify a message text."}

        elif self.current_state == "WAITING_CONFIRMATION":
            if lower in ("yes", "send it", "confirm", "sure", "ok", "okay", "yeah", "yep", "do it"):
                self.waiting_for = None
                self.prompt_question = None
                self.transition_to("EXECUTING_SEND", reason="CONFIRMATION_ACCEPTED")
                return {"status": "CONTINUE", "slots": dict(self.slots), "next_state": self.current_state}
            else:
                self.cancel()
                return {"status": "CANCELLED", "message": "Confirmation rejected by user."}

        return {"status": "IGNORED", "current_state": self.current_state}

    def get_next_action(self) -> Optional[Dict[str, Any]]:
        if self.current_state == "EXECUTING_SEND":
            return {
                "action": "whatsapp_send",
                "contact": self.slots.get("contact"),
                "message": self.slots.get("message"),
                "platform": "whatsapp",
            }
        return None

    def verify_step(self, action_result: Dict[str, Any]) -> Tuple[bool, str]:
        self.transition_to("VERIFYING_DELIVERY", reason="DELIVERY_VERIFICATION_CHECK")
        success = bool(action_result.get("success", False))
        verified = action_result.get("verified", True)
        if success and verified:
            self.complete(result=action_result)
            return True, "WHATSAPP_DELIVERY_VERIFIED"
        else:
            self.fail(error=str(action_result.get("error") or action_result.get("failure_reason") or "DELIVERY_UNVERIFIED"))
            return False, "WHATSAPP_DELIVERY_FAILED"


class SpotifyWorkflowStateMachine(BaseWorkflowStateMachine):
    """
    Explicit State Machine for Spotify Playback:
    States:
    - INIT
    - LAUNCHING_APP
    - VERIFYING_APP_READY (Verifies window & UI readiness; do NOT assume process launch alone is sufficient!)
    - SEARCHING_TRACK
    - TRIGGERING_PLAYBACK
    - VERIFYING_PLAYBACK
    - COMPLETED
    - FAILED
    - CANCELLED
    - PAUSED
    - INTERRUPTED
    """

    TRANSITIONS = {
        "INIT": {"LAUNCHING_APP"},
        "LAUNCHING_APP": {"VERIFYING_APP_READY", "FAILED"},
        "VERIFYING_APP_READY": {"SEARCHING_TRACK", "TRIGGERING_PLAYBACK", "FAILED"},
        "SEARCHING_TRACK": {"TRIGGERING_PLAYBACK", "FAILED"},
        "TRIGGERING_PLAYBACK": {"VERIFYING_PLAYBACK", "FAILED", "COMPLETED"},
        "VERIFYING_PLAYBACK": {"COMPLETED", "FAILED"},
        "PAUSED": {"LAUNCHING_APP", "VERIFYING_APP_READY", "SEARCHING_TRACK", "TRIGGERING_PLAYBACK"},
        "INTERRUPTED": {"LAUNCHING_APP", "VERIFYING_APP_READY", "SEARCHING_TRACK", "TRIGGERING_PLAYBACK"},
        "COMPLETED": set(),
        "FAILED": set(),
        "CANCELLED": set(),
    }

    def __init__(
        self,
        workflow_id: Optional[str] = None,
        goal_id: Optional[str] = None,
        session_id: str = "default_session",
        query: Optional[str] = None,
    ) -> None:
        slots = {}
        if query:
            slots["query"] = query

        super().__init__(
            workflow_id=workflow_id,
            goal_id=goal_id,
            session_id=session_id,
            workflow_type=WorkflowType.SPOTIFY,
            initial_state="INIT",
            slots=slots,
        )
        self.query = query
        self.transition_to("LAUNCHING_APP", reason="SPOTIFY_WORKFLOW_INITIALIZED")

    def get_allowed_transitions(self) -> Set[str]:
        return self.TRANSITIONS.get(self.current_state, set())

    def get_next_action(self) -> Optional[Dict[str, Any]]:
        if self.current_state == "LAUNCHING_APP":
            return {"action": "open_app", "target": "spotify"}
        elif self.current_state == "SEARCHING_TRACK":
            return {"action": "spotify_search", "query": self.query}
        elif self.current_state == "TRIGGERING_PLAYBACK":
            return {"action": "spotify_play", "query": self.query}
        return None

    def on_app_launched(self) -> None:
        """Step 1 complete: Process/window launch attempted -> must verify UI readiness."""
        self.transition_to("VERIFYING_APP_READY", reason="APP_LAUNCH_ATTEMPTED")

    def verify_app_ready(self, window_ready: bool, player_ready: bool) -> bool:
        """
        Explicit verification constraint:
        Do NOT assume opening a process/window means the application is ready for playback.
        Both window focus and player UI readiness must be verified.
        """
        if self.current_state != "VERIFYING_APP_READY":
            raise InvalidWorkflowTransitionError(f"Cannot verify app ready from state '{self.current_state}'")

        if window_ready and player_ready:
            if self.query:
                self.transition_to("SEARCHING_TRACK", reason="APP_READY_SEARCHING_QUERY")
            else:
                self.transition_to("TRIGGERING_PLAYBACK", reason="APP_READY_TRIGGERING_PLAYBACK")
            return True
        else:
            self.fail(error="SPOTIFY_UI_NOT_READY")
            return False

    def on_playback_triggered(self) -> None:
        self.transition_to("VERIFYING_PLAYBACK", reason="PLAYBACK_TRIGGERED")

    def verify_playback(self, is_playing: bool) -> bool:
        if is_playing:
            self.complete(result={"status": "PLAYING", "query": self.query})
            return True
        else:
            self.fail(error="PLAYBACK_VERIFICATION_FAILED")
            return False


class BrowserSearchWorkflowStateMachine(BaseWorkflowStateMachine):
    """
    Explicit State Machine for Browser & Search:
    States:
    - INIT
    - LAUNCHING_BROWSER
    - VERIFYING_BROWSER_READY
    - NAVIGATING_OR_SEARCHING
    - VERIFYING_PAGE_LOAD
    - COMPLETED
    - FAILED
    - CANCELLED
    - PAUSED
    - INTERRUPTED
    """

    TRANSITIONS = {
        "INIT": {"LAUNCHING_BROWSER"},
        "LAUNCHING_BROWSER": {"VERIFYING_BROWSER_READY", "FAILED"},
        "VERIFYING_BROWSER_READY": {"NAVIGATING_OR_SEARCHING", "FAILED"},
        "NAVIGATING_OR_SEARCHING": {"VERIFYING_PAGE_LOAD", "FAILED", "COMPLETED"},
        "VERIFYING_PAGE_LOAD": {"COMPLETED", "FAILED"},
        "PAUSED": {"LAUNCHING_BROWSER", "VERIFYING_BROWSER_READY", "NAVIGATING_OR_SEARCHING"},
        "INTERRUPTED": {"LAUNCHING_BROWSER", "VERIFYING_BROWSER_READY", "NAVIGATING_OR_SEARCHING"},
        "COMPLETED": set(),
        "FAILED": set(),
        "CANCELLED": set(),
    }

    def __init__(
        self,
        workflow_id: Optional[str] = None,
        goal_id: Optional[str] = None,
        session_id: str = "default_session",
        query: Optional[str] = None,
        url: Optional[str] = None,
    ) -> None:
        slots = {}
        if query:
            slots["query"] = query
        if url:
            slots["url"] = url

        super().__init__(
            workflow_id=workflow_id,
            goal_id=goal_id,
            session_id=session_id,
            workflow_type=WorkflowType.BROWSER_SEARCH,
            initial_state="INIT",
            slots=slots,
        )
        self.query = query
        self.url = url
        self.transition_to("LAUNCHING_BROWSER", reason="BROWSER_WORKFLOW_INITIALIZED")

    def get_allowed_transitions(self) -> Set[str]:
        return self.TRANSITIONS.get(self.current_state, set())

    def get_next_action(self) -> Optional[Dict[str, Any]]:
        if self.current_state == "LAUNCHING_BROWSER":
            return {"action": "open_app", "target": "chrome"}
        elif self.current_state == "NAVIGATING_OR_SEARCHING":
            if self.url:
                return {"action": "browser_open", "url": self.url}
            return {"action": "browser_search", "query": self.query}
        return None

    def on_browser_launched(self) -> None:
        self.transition_to("VERIFYING_BROWSER_READY", reason="BROWSER_LAUNCH_ATTEMPTED")

    def verify_browser_ready(self, browser_ready: bool) -> bool:
        if browser_ready:
            self.transition_to("NAVIGATING_OR_SEARCHING", reason="BROWSER_READY_PROCEEDING")
            return True
        else:
            self.fail(error="BROWSER_NOT_READY")
            return False

    def on_navigation_attempted(self) -> None:
        self.transition_to("VERIFYING_PAGE_LOAD", reason="NAVIGATION_ATTEMPTED")

    def verify_page_load(self, page_loaded: bool) -> bool:
        if page_loaded:
            self.complete(result={"status": "LOADED", "query": self.query, "url": self.url})
            return True
        else:
            self.fail(error="PAGE_LOAD_VERIFICATION_FAILED")
            return False
