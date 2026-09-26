"""
Task Context and Task Graph Node State Representations for Sam.

Provides a unified, serializable TaskContext model representing the execution state,
ownership parameters, required slots, and lifecycle of a goal or graph node.
Prepares the orchestration layer for future stateful task graphs (e.g. LangGraph)
while maintaining complete backwards-compatibility with existing Goal and PendingInteraction models.
"""

import time
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any


@dataclass
class TaskContext:
    """
    Stateful execution context for an active task or graph node.
    Captures ownership boundaries, slot requirements, and conversational state.
    """
    task_id: Optional[str] = None
    goal_id: Optional[str] = None
    request_id: Optional[str] = None
    session_id: str = "default_session"
    task_type: str = ""                    # e.g., "whatsapp_send", "open_app", "spotify_play", "browser_search"
    current_state: str = "WAITING_FOR_USER" # "QUEUED", "RUNNING", "WAITING_FOR_USER", "COMPLETED", "FAILED", "CANCELLED"
    current_step: Optional[str] = None     # Current graph node or step (e.g., "contact_selection", "message_input", "confirmation")
    waiting_for: Optional[str] = None      # Explicit slot or condition being waited on (e.g., "contact", "message", "confirmation")
    original_request: str = ""
    prompt_question: str = ""
    required_slots: List[str] = field(default_factory=list)
    missing_slots: List[str] = field(default_factory=list)
    known_entities: Dict[str, Any] = field(default_factory=dict)
    action: Optional[str] = None
    execution_route: Optional[str] = None  # e.g., "DETERMINISTIC_COMMAND", "WORKFLOW", "APPLICATION_ACTION"
    execution_mode: Optional[str] = None   # e.g., "DIRECT", "PLANNED", "CONVERSATIONAL", "CONTROL"
    is_interrupted: bool = False
    is_suspended: bool = False
    plan_id: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    last_activity: float = field(default_factory=time.time)
    expires_at: float = field(default_factory=lambda: time.time() + 300.0)
    resolved: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)

    def touch(self) -> None:
        """Updates the last activity timestamp."""
        self.last_activity = time.time()

    @property
    def is_expired(self) -> bool:
        """Returns True if the task context has exceeded its conversational expiry TTL."""
        return time.time() > self.expires_at

    @property
    def is_valid(self) -> bool:
        """Returns True if the task context is active, unexpired, and not in a terminal state."""
        if self.is_expired or self.resolved:
            return False
        terminal_states = ("RESOLVED", "CANCELLED", "COMPLETED", "SUCCEEDED", "FAILED", "SESSION_ENDED", "EXPIRED")
        return self.current_state not in terminal_states

    @property
    def can_resume(self) -> bool:
        """Returns True if the task is valid and currently waiting for user input or paused."""
        if not self.is_valid:
            return False
        resumable_states = ("WAITING_FOR_USER", "WAITING", "WAITING_CONFIRMATION", "WAITING_FOR_CONTACT_SELECTION", "PAUSED")
        return self.current_state in resumable_states

    @property
    def question(self) -> str:
        """Alias for prompt_question for backwards-compatibility."""
        return self.prompt_question

    @question.setter
    def question(self, val: str) -> None:
        self.prompt_question = val

    @property
    def status(self) -> str:
        """Alias for current_state for backwards-compatibility."""
        return self.current_state

    @status.setter
    def status(self, val: str) -> None:
        self.current_state = val

    def to_dict(self) -> Dict[str, Any]:
        """Serializes the TaskContext to a dictionary."""
        return {
            "task_id": self.task_id,
            "goal_id": self.goal_id,
            "request_id": self.request_id,
            "session_id": self.session_id,
            "task_type": self.task_type,
            "current_state": self.current_state,
            "current_step": self.current_step,
            "waiting_for": self.waiting_for,
            "original_request": self.original_request,
            "prompt_question": self.prompt_question,
            "required_slots": list(self.required_slots),
            "missing_slots": list(self.missing_slots),
            "known_entities": dict(self.known_entities),
            "action": self.action,
            "execution_route": self.execution_route,
            "execution_mode": self.execution_mode,
            "is_interrupted": self.is_interrupted,
            "is_suspended": self.is_suspended,
            "plan_id": self.plan_id,
            "created_at": self.created_at,
            "last_activity": self.last_activity,
            "expires_at": self.expires_at,
            "resolved": self.resolved,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TaskContext":
        """Deserializes a dictionary to a TaskContext."""
        if not data:
            return cls()
        return cls(
            task_id=data.get("task_id"),
            goal_id=data.get("goal_id"),
            request_id=data.get("request_id"),
            session_id=data.get("session_id", "default_session"),
            task_type=data.get("task_type", ""),
            current_state=data.get("current_state", "WAITING_FOR_USER"),
            current_step=data.get("current_step"),
            waiting_for=data.get("waiting_for"),
            original_request=data.get("original_request", ""),
            prompt_question=data.get("prompt_question") or data.get("question", ""),
            required_slots=list(data.get("required_slots", [])),
            missing_slots=list(data.get("missing_slots", [])),
            known_entities=dict(data.get("known_entities", {})),
            action=data.get("action"),
            execution_route=data.get("execution_route"),
            execution_mode=data.get("execution_mode"),
            is_interrupted=bool(data.get("is_interrupted", False)),
            is_suspended=bool(data.get("is_suspended", False)),
            plan_id=data.get("plan_id"),
            created_at=float(data.get("created_at", time.time())),
            last_activity=float(data.get("last_activity", data.get("created_at", time.time()))),
            expires_at=float(data.get("expires_at", time.time() + 300.0)),
            resolved=bool(data.get("resolved", False)),
            metadata=dict(data.get("metadata", {})),
        )

    @classmethod
    def from_pending_interaction(cls, interaction: Any) -> "TaskContext":
        """Creates a TaskContext from a PendingInteraction object."""
        if interaction is None:
            return cls()
        return cls(
            task_id=getattr(interaction, "task_id", None) or f"task_{getattr(interaction, 'goal_id', 'unknown')[:8]}",
            goal_id=getattr(interaction, "goal_id", None),
            request_id=getattr(interaction, "request_id", None),
            session_id=getattr(interaction, "session_id", "default_session"),
            task_type=getattr(interaction, "action", "") or "workflow",
            current_state=getattr(interaction, "current_state", "WAITING_FOR_USER") or getattr(interaction, "status", "WAITING_FOR_USER"),
            current_step=getattr(interaction, "current_step", None),
            waiting_for=getattr(interaction, "waiting_for", None),
            original_request=getattr(interaction, "original_request", ""),
            prompt_question=getattr(interaction, "prompt_question", "") or getattr(interaction, "question", ""),
            required_slots=list(getattr(interaction, "required_slots", [])),
            missing_slots=list(getattr(interaction, "missing_slots", [])),
            known_entities=dict(getattr(interaction, "known_entities", {})),
            action=getattr(interaction, "action", None),
            execution_route="WORKFLOW",
            execution_mode="PLANNED",
            created_at=getattr(interaction, "created_at", time.time()),
            last_activity=getattr(interaction, "created_at", time.time()),
            expires_at=getattr(interaction, "expires_at", time.time() + 300.0),
            resolved=getattr(interaction, "resolved", False),
        )

    def to_pending_interaction(self) -> Any:
        """Converts TaskContext back to a PendingInteraction."""
        from core.pending_interaction import PendingInteraction
        return PendingInteraction(
            goal_id=self.goal_id or self.task_id or "unknown_goal",
            task_id=self.task_id,
            request_id=self.request_id,
            session_id=self.session_id,
            original_request=self.original_request,
            question=self.prompt_question,
            prompt_question=self.prompt_question,
            missing_slots=list(self.missing_slots),
            required_slots=list(self.required_slots),
            known_entities=dict(self.known_entities),
            action=self.action,
            current_state=self.current_state,
            current_step=self.current_step,
            waiting_for=self.waiting_for,
            created_at=self.created_at,
            expires_at=self.expires_at,
            status=self.current_state,
            resolved=self.resolved,
        )
