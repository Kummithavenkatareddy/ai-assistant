"""
Centralized Pending Interaction Manager for Sam.

Tracks and manages multi-turn conversational interactions (e.g., clarification questions,
missing slot prompts) so that user follow-ups cleanly resume the active Goal rather than
being ingested as detached, conflicting tasks.
"""

import re
import time
import uuid
import threading
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any, Tuple

from logs.logger import logger


# ---------------------------------------------------------------------------
# Question-type constants for structured pending interactions
# ---------------------------------------------------------------------------
QUESTION_TYPE_AMBIGUOUS_CONTACT = "AMBIGUOUS_CONTACT"
QUESTION_TYPE_GROUP_CONFIRMATION = "GROUP_CONFIRMATION"
QUESTION_TYPE_MISSING_PARAMETER = "MISSING_PARAMETER"
QUESTION_TYPE_CONFIRMATION = "CONFIRMATION"
QUESTION_TYPE_CLARIFICATION = "CLARIFICATION"


@dataclass
class PendingInteraction:
    goal_id: str
    task_id: Optional[str] = None
    workflow_id: Optional[str] = None
    request_id: Optional[str] = None
    session_id: str = "default_session"
    original_request: str = ""
    objective: str = ""
    question: str = ""
    prompt_question: str = ""
    missing_slots: List[str] = field(default_factory=list)
    required_slots: List[str] = field(default_factory=list)
    known_entities: Dict[str, Any] = field(default_factory=dict)
    
    # Extended typed fields
    required_inputs: List[str] = field(default_factory=list)
    resolved_inputs: Dict[str, Any] = field(default_factory=dict)
    missing_inputs: List[str] = field(default_factory=list)
    expected_input_types: Dict[str, str] = field(default_factory=dict)
    next_expected_input: Optional[str] = None
    next_expected_action: Optional[str] = None
    completion_criteria: str = ""
    ownership_state: str = "WAITING_FOR_USER"
    semantic_description: str = ""
    workflow_type: str = "GENERIC"

    action: Optional[str] = None
    current_state: str = "WAITING_FOR_USER"
    current_step: Optional[str] = None
    waiting_for: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    expires_at: float = field(default_factory=lambda: time.time() + 300.0)
    status: str = "WAITING_FOR_USER"
    resolved: bool = False

    # ------------------------------------------------------------------
    # Explicit typed interaction context (new — Phase PIM hardening)
    # ------------------------------------------------------------------
    # Unique ID for this interaction (independent of goal_id / task_id)
    interaction_id: str = field(default_factory=lambda: f"pi_{uuid.uuid4().hex[:12]}")
    # Structural type of the pending question
    # One of: AMBIGUOUS_CONTACT, GROUP_CONFIRMATION, MISSING_PARAMETER, CONFIRMATION, CLARIFICATION
    question_type: str = QUESTION_TYPE_CLARIFICATION
    # For AMBIGUOUS_CONTACT: ordered list of candidate names shown to the user
    candidates: List[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.prompt_question and self.question:
            self.prompt_question = self.question
        elif not self.question and self.prompt_question:
            self.question = self.prompt_question

        if not self.objective and self.original_request:
            self.objective = self.original_request
        elif not self.original_request and self.objective:
            self.original_request = self.objective

        if not self.required_slots and self.missing_slots:
            self.required_slots = list(self.missing_slots)

        if not self.required_inputs and self.required_slots:
            self.required_inputs = list(self.required_slots)
        elif not self.required_slots and self.required_inputs:
            self.required_slots = list(self.required_inputs)

        if not self.missing_inputs and self.missing_slots:
            self.missing_inputs = list(self.missing_slots)
        elif not self.missing_slots and self.missing_inputs:
            self.missing_slots = list(self.missing_inputs)

        if not self.resolved_inputs and self.known_entities:
            self.resolved_inputs = dict(self.known_entities)
        elif not self.known_entities and self.resolved_inputs:
            self.known_entities = dict(self.resolved_inputs)

        if not self.next_expected_input and self.waiting_for:
            self.next_expected_input = self.waiting_for
        elif not self.waiting_for and self.next_expected_input:
            self.waiting_for = self.next_expected_input

        if not self.next_expected_input and self.missing_inputs:
            self.next_expected_input = self.missing_inputs[0]

        if not self.expected_input_types and self.missing_inputs:
            from core.slot_types import SlotValidator
            for slot_name in self.missing_inputs:
                self.expected_input_types[slot_name] = SlotValidator.infer_slot_type(slot_name).value

    @property
    def is_expired(self) -> bool:
        return time.time() > self.expires_at

    def to_dict(self) -> Dict[str, Any]:
        """Serializes the PendingInteraction to a dictionary."""
        return {
            "goal_id": self.goal_id,
            "task_id": self.task_id,
            "workflow_id": self.workflow_id,
            "request_id": self.request_id,
            "session_id": self.session_id,
            "original_request": self.original_request,
            "objective": self.objective,
            "question": self.question,
            "prompt_question": self.prompt_question,
            "missing_slots": list(self.missing_slots),
            "required_slots": list(self.required_slots),
            "known_entities": dict(self.known_entities),
            "required_inputs": list(self.required_inputs),
            "resolved_inputs": dict(self.resolved_inputs),
            "missing_inputs": list(self.missing_inputs),
            "expected_input_types": dict(self.expected_input_types),
            "next_expected_input": self.next_expected_input,
            "next_expected_action": self.next_expected_action,
            "completion_criteria": self.completion_criteria,
            "ownership_state": self.ownership_state,
            "semantic_description": self.semantic_description,
            "workflow_type": self.workflow_type,
            "action": self.action,
            "current_state": self.current_state,
            "current_step": self.current_step,
            "waiting_for": self.waiting_for,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "status": self.status,
            "resolved": self.resolved,
            # Typed interaction fields
            "interaction_id": self.interaction_id,
            "question_type": self.question_type,
            "candidates": list(self.candidates),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PendingInteraction":
        """Deserializes a dictionary to a PendingInteraction."""
        if not data:
            return cls(goal_id="unknown")
        return cls(
            goal_id=data.get("goal_id", "unknown"),
            task_id=data.get("task_id"),
            workflow_id=data.get("workflow_id"),
            request_id=data.get("request_id"),
            session_id=data.get("session_id", "default_session"),
            original_request=data.get("original_request", ""),
            objective=data.get("objective", data.get("original_request", "")),
            question=data.get("question", ""),
            prompt_question=data.get("prompt_question", ""),
            missing_slots=list(data.get("missing_slots", [])),
            required_slots=list(data.get("required_slots", [])),
            known_entities=dict(data.get("known_entities", {})),
            required_inputs=list(data.get("required_inputs", data.get("required_slots", []))),
            resolved_inputs=dict(data.get("resolved_inputs", data.get("known_entities", {}))),
            missing_inputs=list(data.get("missing_inputs", data.get("missing_slots", []))),
            expected_input_types=dict(data.get("expected_input_types", {})),
            next_expected_input=data.get("next_expected_input", data.get("waiting_for")),
            next_expected_action=data.get("next_expected_action"),
            completion_criteria=data.get("completion_criteria", ""),
            ownership_state=data.get("ownership_state", "WAITING_FOR_USER"),
            semantic_description=data.get("semantic_description", ""),
            workflow_type=data.get("workflow_type", "GENERIC"),
            action=data.get("action"),
            current_state=data.get("current_state", "WAITING_FOR_USER"),
            current_step=data.get("current_step"),
            waiting_for=data.get("waiting_for"),
            created_at=float(data.get("created_at", time.time())),
            expires_at=float(data.get("expires_at", time.time() + 300.0)),
            status=data.get("status", "WAITING_FOR_USER"),
            resolved=bool(data.get("resolved", False)),
            interaction_id=data.get("interaction_id") or f"pi_{uuid.uuid4().hex[:12]}",
            question_type=data.get("question_type", QUESTION_TYPE_CLARIFICATION),
            candidates=list(data.get("candidates", [])),
        )

    def to_task_context(self) -> Any:
        from core.task_context import TaskContext
        return TaskContext.from_pending_interaction(self)

    @classmethod
    def from_task_context(cls, task_ctx: Any) -> "PendingInteraction":
        return task_ctx.to_pending_interaction()


class PendingInteractionManager:
    """Thread-safe singleton managing conversational clarification states per session."""

    _instance: Optional["PendingInteractionManager"] = None
    _class_lock = threading.Lock()

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending_by_session: Dict[str, PendingInteraction] = {}

    @classmethod
    def get_instance(cls) -> "PendingInteractionManager":
        with cls._class_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @property
    def _pending(self) -> Optional[PendingInteraction]:
        """Backward-compatible property returning the most recent active pending interaction."""
        return self.get_active()

    def register(self, interaction: PendingInteraction) -> None:
        """Registers a new pending clarification interaction and indexes it semantically."""
        sid = interaction.session_id or "default_session"
        with self._lock:
            existing = self._pending_by_session.get(sid)
            if existing and not existing.is_expired and not existing.resolved:
                if existing.goal_id != interaction.goal_id:
                    logger.warning(
                        f"[PENDING] already_active interaction_id={existing.interaction_id} "
                        f"goal_id={existing.goal_id} while registering new goal_id={interaction.goal_id}. "
                        f"Replacing (only one active clarification per session is supported)."
                    )
            self._pending_by_session[sid] = interaction
            logger.info(
                f"[PENDING] created "
                f"interaction_id={interaction.interaction_id} "
                f"goal_id={interaction.goal_id} "
                f"task_id={interaction.task_id} "
                f"question_type={interaction.question_type} "
                f"session_id={sid} "
                f"missing_slots={interaction.missing_slots} "
                f"candidates={interaction.candidates} "
                f"question={interaction.question!r}"
            )
        try:
            from core.task_context_index import get_task_context_index
            get_task_context_index().index_task(interaction)
        except Exception as e:
            logger.debug(f"[PendingInteraction] Indexing error (ignored): {e}")

    def get_active(self, session_id: Optional[str] = None) -> Optional[PendingInteraction]:
        """Returns the active pending interaction for the given session if present and not expired or resolved."""
        with self._lock:
            if session_id:
                pending = self._pending_by_session.get(session_id)
                if pending is None:
                    return None
                if pending.is_expired or pending.resolved or pending.status in ("RESOLVED", "CANCELLED", "COMPLETED", "SUCCEEDED", "FAILED", "SESSION_ENDED"):
                    logger.debug(f"[PendingInteraction] Active interaction for goal_id={pending.goal_id} in session={session_id} is terminal/expired.")
                    self._pending_by_session.pop(session_id, None)
                    return None
                return pending
            else:
                active_list = list(self._pending_by_session.values())
                if not active_list:
                    return None
                active_list.sort(key=lambda p: p.created_at, reverse=True)
                for pending in active_list:
                    if not (pending.is_expired or pending.resolved or pending.status in ("RESOLVED", "CANCELLED", "COMPLETED", "SUCCEEDED", "FAILED", "SESSION_ENDED")):
                        return pending
                    else:
                        self._pending_by_session.pop(pending.session_id, None)
                return None

    def resolve(self, goal_id: str, session_id: Optional[str] = None) -> None:
        """Marks the pending interaction for goal_id as resolved."""
        with self._lock:
            sessions_to_check = [session_id] if session_id and session_id in self._pending_by_session else list(self._pending_by_session.keys())
            for sid in sessions_to_check:
                pending = self._pending_by_session.get(sid)
                if pending and pending.goal_id == goal_id:
                    pending.resolved = True
                    pending.status = "RESOLVED"
                    pending.current_state = "RESOLVED"
                    logger.info(
                        f"[PENDING] resolved "
                        f"interaction_id={pending.interaction_id} "
                        f"goal_id={goal_id} session={sid}"
                    )
                    self._pending_by_session.pop(sid, None)
        try:
            from core.task_context_index import get_task_context_index
            get_task_context_index().remove_task(goal_id)
        except Exception:
            pass

    def cancel(self, goal_id: str, session_id: Optional[str] = None) -> None:
        """Cancels the pending interaction for goal_id."""
        with self._lock:
            sessions_to_check = [session_id] if session_id and session_id in self._pending_by_session else list(self._pending_by_session.keys())
            for sid in sessions_to_check:
                pending = self._pending_by_session.get(sid)
                if pending and pending.goal_id == goal_id:
                    pending.resolved = True
                    pending.status = "CANCELLED"
                    pending.current_state = "CANCELLED"
                    logger.info(
                        f"[PENDING] cancelled "
                        f"interaction_id={pending.interaction_id} "
                        f"goal_id={goal_id} session={sid}"
                    )
                    self._pending_by_session.pop(sid, None)
        try:
            from core.task_context_index import get_task_context_index
            get_task_context_index().remove_task(goal_id)
        except Exception:
            pass

    def on_session_end(self, session_id: Optional[str] = None) -> None:
        """Immediately releases ownership and clears active pending interactions on session termination."""
        with self._lock:
            if session_id:
                pending = self._pending_by_session.pop(session_id, None)
                if pending:
                    logger.info(f"[PendingInteraction] Session {session_id} ended. Releasing ownership for goal_id={pending.goal_id}.")
                    pending.resolved = True
                    pending.status = "SESSION_ENDED"
                    pending.current_state = "SESSION_ENDED"
            else:
                for sid, pending in list(self._pending_by_session.items()):
                    pending.resolved = True
                    pending.status = "SESSION_ENDED"
                    pending.current_state = "SESSION_ENDED"
                self._pending_by_session.clear()

    def clear(self, session_id: Optional[str] = None) -> None:
        """Clears any pending interaction."""
        with self._lock:
            if session_id:
                self._pending_by_session.pop(session_id, None)
            else:
                self._pending_by_session.clear()

    def try_resolve_follow_up(self, input_text: str, session_id: Optional[str] = None) -> Tuple[bool, Optional[PendingInteraction], Dict[str, Any]]:
        """
        Attempts to resolve an active pending interaction with the user's input.
        Delegates task ownership decision directly to the central Orchestrator.

        Returns:
            (is_follow_up, pending_interaction, filled_slots)
        """
        pending = self.get_active(session_id=session_id)
        if not pending:
            return False, None, {}

        logger.info(
            f"[PENDING] awaiting_response "
            f"interaction_id={pending.interaction_id} "
            f"goal_id={pending.goal_id} "
            f"question_type={pending.question_type} "
            f"input={input_text!r}"
        )

        try:
            from core.orchestrator import get_orchestrator
            orchestrator = get_orchestrator()
            belongs, filled_slots, reason = orchestrator.evaluate_task_ownership(input_text, pending)
            if reason == "CANCEL":
                logger.info(
                    f"[PENDING] cancelled "
                    f"interaction_id={pending.interaction_id} "
                    f"goal_id={pending.goal_id} reason=user_cancel"
                )
                self.cancel(pending.goal_id, session_id=session_id)
                return False, None, {}
            if belongs and filled_slots:
                logger.info(
                    f"[PENDING] response_received "
                    f"interaction_id={pending.interaction_id} "
                    f"goal_id={pending.goal_id} "
                    f"filled={filled_slots} reason={reason}"
                )
                return True, pending, filled_slots
        except Exception as e:
            logger.warning(f"[PendingInteraction] Error in orchestrator task ownership evaluation: {e}")

        return False, None, {}


def get_pending_interaction_manager() -> PendingInteractionManager:
    return PendingInteractionManager.get_instance()
