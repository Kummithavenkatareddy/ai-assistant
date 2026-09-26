"""
Centralized Pending Interaction Manager for Sam.

Tracks and manages multi-turn conversational interactions (e.g., clarification questions,
missing slot prompts) so that user follow-ups cleanly resume the active Goal rather than
being ingested as detached, conflicting tasks.
"""

import re
import time
import threading
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any, Tuple

from logs.logger import logger


@dataclass
class PendingInteraction:
    goal_id: str
    task_id: Optional[str] = None
    request_id: Optional[str] = None
    session_id: str = "default_session"
    original_request: str = ""
    question: str = ""
    prompt_question: str = ""
    missing_slots: List[str] = field(default_factory=list)
    required_slots: List[str] = field(default_factory=list)
    known_entities: Dict[str, Any] = field(default_factory=dict)
    action: Optional[str] = None
    current_state: str = "WAITING_FOR_USER"
    current_step: Optional[str] = None
    waiting_for: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    expires_at: float = field(default_factory=lambda: time.time() + 300.0)
    status: str = "WAITING_FOR_USER"
    resolved: bool = False

    def __post_init__(self) -> None:
        if not self.prompt_question and self.question:
            self.prompt_question = self.question
        elif not self.question and self.prompt_question:
            self.question = self.prompt_question
        if not self.required_slots and self.missing_slots:
            self.required_slots = list(self.missing_slots)

    @property
    def is_expired(self) -> bool:
        return time.time() > self.expires_at

    def to_dict(self) -> Dict[str, Any]:
        """Serializes the PendingInteraction to a dictionary."""
        return {
            "goal_id": self.goal_id,
            "task_id": self.task_id,
            "request_id": self.request_id,
            "session_id": self.session_id,
            "original_request": self.original_request,
            "question": self.question,
            "prompt_question": self.prompt_question,
            "missing_slots": list(self.missing_slots),
            "required_slots": list(self.required_slots),
            "known_entities": dict(self.known_entities),
            "action": self.action,
            "current_state": self.current_state,
            "current_step": self.current_step,
            "waiting_for": self.waiting_for,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "status": self.status,
            "resolved": self.resolved,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PendingInteraction":
        """Deserializes a dictionary to a PendingInteraction."""
        if not data:
            return cls(goal_id="unknown")
        return cls(
            goal_id=data.get("goal_id", "unknown"),
            task_id=data.get("task_id"),
            request_id=data.get("request_id"),
            session_id=data.get("session_id", "default_session"),
            original_request=data.get("original_request", ""),
            question=data.get("question", ""),
            prompt_question=data.get("prompt_question", ""),
            missing_slots=list(data.get("missing_slots", [])),
            required_slots=list(data.get("required_slots", [])),
            known_entities=dict(data.get("known_entities", {})),
            action=data.get("action"),
            current_state=data.get("current_state", "WAITING_FOR_USER"),
            current_step=data.get("current_step"),
            waiting_for=data.get("waiting_for"),
            created_at=float(data.get("created_at", time.time())),
            expires_at=float(data.get("expires_at", time.time() + 300.0)),
            status=data.get("status", "WAITING_FOR_USER"),
            resolved=bool(data.get("resolved", False)),
        )

    def to_task_context(self) -> Any:
        from core.task_context import TaskContext
        return TaskContext.from_pending_interaction(self)

    @classmethod
    def from_task_context(cls, task_ctx: Any) -> "PendingInteraction":
        return task_ctx.to_pending_interaction()


class PendingInteractionManager:
    """Thread-safe singleton managing conversational clarification states."""

    _instance: Optional["PendingInteractionManager"] = None
    _class_lock = threading.Lock()

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: Optional[PendingInteraction] = None

    @classmethod
    def get_instance(cls) -> "PendingInteractionManager":
        with cls._class_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def register(self, interaction: PendingInteraction) -> None:
        """Registers a new pending clarification interaction."""
        with self._lock:
            self._pending = interaction
            logger.info(
                f"[PendingInteraction] Registered for goal_id={interaction.goal_id} "
                f"missing_slots={interaction.missing_slots} question={interaction.question!r}"
            )

    def get_active(self) -> Optional[PendingInteraction]:
        """Returns the active pending interaction if present and not expired or resolved."""
        with self._lock:
            if self._pending is None:
                return None
            if self._pending.is_expired or self._pending.resolved or self._pending.status in ("RESOLVED", "CANCELLED", "COMPLETED", "SUCCEEDED", "FAILED", "SESSION_ENDED"):
                logger.debug(f"[PendingInteraction] Active interaction for goal_id={self._pending.goal_id} is in terminal/expired state.")
                self._pending = None
                return None
            return self._pending

    def resolve(self, goal_id: str) -> None:
        """Marks the pending interaction for goal_id as resolved."""
        with self._lock:
            if self._pending and self._pending.goal_id == goal_id:
                self._pending.resolved = True
                self._pending.status = "RESOLVED"
                self._pending.current_state = "RESOLVED"
                logger.info(f"[PendingInteraction] Resolved interaction for goal_id={goal_id}.")
                self._pending = None

    def cancel(self, goal_id: str) -> None:
        """Cancels the pending interaction for goal_id."""
        with self._lock:
            if self._pending and self._pending.goal_id == goal_id:
                self._pending.resolved = True
                self._pending.status = "CANCELLED"
                self._pending.current_state = "CANCELLED"
                logger.info(f"[PendingInteraction] Cancelled interaction for goal_id={goal_id}.")
                self._pending = None

    def on_session_end(self, session_id: Optional[str] = None) -> None:
        """Immediately releases ownership and clears active pending interactions on session termination."""
        with self._lock:
            if self._pending:
                if session_id is None or self._pending.session_id == session_id:
                    logger.info(f"[PendingInteraction] Session ended. Releasing ownership for goal_id={self._pending.goal_id}.")
                    self._pending.resolved = True
                    self._pending.status = "SESSION_ENDED"
                    self._pending.current_state = "SESSION_ENDED"
                    self._pending = None

    def clear(self) -> None:
        """Clears any pending interaction."""
        with self._lock:
            self._pending = None


    def try_resolve_follow_up(self, input_text: str) -> Tuple[bool, Optional[PendingInteraction], Dict[str, Any]]:
        """
        Attempts to resolve an active pending interaction with the user's input.
        Delegates task ownership decision directly to the central Orchestrator.

        Returns:
            (is_follow_up, pending_interaction, filled_slots)
        """
        pending = self.get_active()
        if not pending:
            return False, None, {}

        try:
            from core.orchestrator import get_orchestrator
            orchestrator = get_orchestrator()
            belongs, filled_slots, reason = orchestrator.evaluate_task_ownership(input_text, pending)
            if reason == "CANCEL":
                self.cancel(pending.goal_id)
                return False, None, {}
            if belongs and filled_slots:
                logger.info(
                    f"[PendingInteraction] Successfully matched input to goal_id={pending.goal_id}: "
                    f"filled={filled_slots} (reason={reason})"
                )
                return True, pending, filled_slots
        except Exception as e:
            logger.warning(f"[PendingInteraction] Error in orchestrator task ownership evaluation: {e}")

        return False, None, {}


def get_pending_interaction_manager() -> PendingInteractionManager:
    return PendingInteractionManager.get_instance()
