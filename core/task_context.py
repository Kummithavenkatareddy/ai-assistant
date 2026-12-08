"""
Task Context and Task Graph Node State Representations for Sam.

Provides a unified, serializable TaskContext model representing the orchestration state,
ownership parameters, required slots, and conversational lifecycle of a goal or graph node.
Prepares the orchestration layer for future stateful task graphs (e.g. LangGraph)
while maintaining complete backwards-compatibility with existing Goal and PendingInteraction models.

IMPORTANT ARCHITECTURAL BOUNDARY:
This model represents the ORCHESTRATION / CONVERSATIONAL SLOT & OWNERSHIP context
(multi-turn conversation slots, missing inputs, user prompts, task ownership).
It is distinct from `interaction.sessions.context.TaskExecutionContext` (used for tool execution).
"""

import time
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any


@dataclass
class TaskContext:
    """
    Stateful execution context for an active task, goal, or workflow node.
    Captures ownership boundaries, slot requirements, typing, and conversational state.
    """
    task_id: Optional[str] = None
    goal_id: Optional[str] = None
    workflow_id: Optional[str] = None
    request_id: Optional[str] = None
    session_id: str = "default_session"
    task_type: str = ""                    # e.g., "whatsapp_send", "open_app", "spotify_play", "bus_search", "browser_search"
    workflow_type: str = "GENERIC"         # "WHATSAPP", "SPOTIFY", "BROWSER_SEARCH", "BUS_SEARCH", "GENERIC"
    current_state: str = "WAITING_FOR_USER" # "QUEUED", "RUNNING", "WAITING_FOR_USER", "COMPLETED", "FAILED", "CANCELLED", "PAUSED"
    current_step: Optional[str] = None     # Current step (e.g., "contact_selection", "date_selection", "confirmation")
    waiting_for: Optional[str] = None      # Explicit slot or condition being waited on (e.g., "travel_date", "contact", "confirmation")
    original_request: str = ""
    objective: str = ""                    # Semantic goal / objective of the task
    prompt_question: str = ""
    required_slots: List[str] = field(default_factory=list)
    missing_slots: List[str] = field(default_factory=list)
    known_entities: Dict[str, Any] = field(default_factory=dict)
    
    # Typed slots & authoritative resolved values
    required_inputs: List[str] = field(default_factory=list)
    resolved_inputs: Dict[str, Any] = field(default_factory=dict)
    missing_inputs: List[str] = field(default_factory=list)
    expected_input_types: Dict[str, str] = field(default_factory=dict) # e.g. {"travel_date": "DATE", "contact": "CONTACT"}
    next_expected_input: Optional[str] = None
    next_expected_action: Optional[str] = None
    completion_criteria: str = ""          # e.g. "Actual bus availability retrieved and presented"
    ownership_state: str = "WAITING_FOR_USER"
    semantic_description: str = ""
    embedding: Optional[List[float]] = None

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

    def __post_init__(self) -> None:
        if not self.objective and self.original_request:
            self.objective = self.original_request
        elif not self.original_request and self.objective:
            self.original_request = self.objective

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

        if not self.prompt_question and hasattr(self, "question") and getattr(self, "question", None):
            self.prompt_question = getattr(self, "question")

    def touch(self) -> None:
        """Updates the last activity timestamp."""
        self.last_activity = time.time()

    def update_resolved_input(self, slot_name: str, value: Any) -> None:
        """
        Authoritatively records a resolved slot value, removing it from missing slots
        and updating the next expected input.
        """
        self.touch()
        self.resolved_inputs[slot_name] = value
        self.known_entities[slot_name] = value
        if slot_name in self.missing_inputs:
            self.missing_inputs.remove(slot_name)
        if slot_name in self.missing_slots:
            self.missing_slots.remove(slot_name)

        if self.next_expected_input == slot_name:
            self.next_expected_input = self.missing_inputs[0] if self.missing_inputs else None
            self.waiting_for = self.next_expected_input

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
            "workflow_id": self.workflow_id,
            "request_id": self.request_id,
            "session_id": self.session_id,
            "task_type": self.task_type,
            "workflow_type": self.workflow_type,
            "current_state": self.current_state,
            "current_step": self.current_step,
            "waiting_for": self.waiting_for,
            "original_request": self.original_request,
            "objective": self.objective,
            "prompt_question": self.prompt_question,
            "required_slots": list(self.required_slots),
            "missing_slots": list(self.missing_slots),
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
            workflow_id=data.get("workflow_id"),
            request_id=data.get("request_id"),
            session_id=data.get("session_id", "default_session"),
            task_type=data.get("task_type", ""),
            workflow_type=data.get("workflow_type", "GENERIC"),
            current_state=data.get("current_state", "WAITING_FOR_USER"),
            current_step=data.get("current_step"),
            waiting_for=data.get("waiting_for"),
            original_request=data.get("original_request", ""),
            objective=data.get("objective", data.get("original_request", "")),
            prompt_question=data.get("prompt_question") or data.get("question", ""),
            required_slots=list(data.get("required_slots", [])),
            missing_slots=list(data.get("missing_slots", [])),
            known_entities=dict(data.get("known_entities", {})),
            required_inputs=list(data.get("required_inputs", data.get("required_slots", []))),
            resolved_inputs=dict(data.get("resolved_inputs", data.get("known_entities", {}))),
            missing_inputs=list(data.get("missing_inputs", data.get("missing_slots", []))),
            expected_input_types=dict(data.get("expected_input_types", {})),
            next_expected_input=data.get("next_expected_input", data.get("waiting_for")),
            next_expected_action=data.get("next_expected_action"),
            completion_criteria=data.get("completion_criteria", ""),
            ownership_state=data.get("ownership_state", data.get("current_state", "WAITING_FOR_USER")),
            semantic_description=data.get("semantic_description", ""),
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
        
        req_inputs = list(getattr(interaction, "required_inputs", []) or getattr(interaction, "required_slots", []))
        miss_inputs = list(getattr(interaction, "missing_inputs", []) or getattr(interaction, "missing_slots", []))
        res_inputs = dict(getattr(interaction, "resolved_inputs", {}) or getattr(interaction, "known_entities", {}))
        exp_types = dict(getattr(interaction, "expected_input_types", {}))

        # Infer slot types if not explicitly given
        if not exp_types and miss_inputs:
            from core.slot_types import SlotValidator
            for slot_name in miss_inputs:
                exp_types[slot_name] = SlotValidator.infer_slot_type(slot_name).value

        return cls(
            task_id=getattr(interaction, "task_id", None) or f"task_{getattr(interaction, 'goal_id', 'unknown')[:8]}",
            goal_id=getattr(interaction, "goal_id", None),
            workflow_id=getattr(interaction, "workflow_id", None),
            request_id=getattr(interaction, "request_id", None),
            session_id=getattr(interaction, "session_id", "default_session"),
            task_type=getattr(interaction, "action", "") or "workflow",
            workflow_type=getattr(interaction, "workflow_type", "GENERIC"),
            current_state=getattr(interaction, "current_state", "WAITING_FOR_USER") or getattr(interaction, "status", "WAITING_FOR_USER"),
            current_step=getattr(interaction, "current_step", None),
            waiting_for=getattr(interaction, "waiting_for", None),
            original_request=getattr(interaction, "original_request", ""),
            objective=getattr(interaction, "objective", getattr(interaction, "original_request", "")),
            prompt_question=getattr(interaction, "prompt_question", "") or getattr(interaction, "question", ""),
            required_slots=list(getattr(interaction, "required_slots", [])),
            missing_slots=list(getattr(interaction, "missing_slots", [])),
            known_entities=dict(getattr(interaction, "known_entities", {})),
            required_inputs=req_inputs,
            resolved_inputs=res_inputs,
            missing_inputs=miss_inputs,
            expected_input_types=exp_types,
            next_expected_input=getattr(interaction, "next_expected_input", getattr(interaction, "waiting_for", None)),
            next_expected_action=getattr(interaction, "next_expected_action", None),
            completion_criteria=getattr(interaction, "completion_criteria", ""),
            ownership_state=getattr(interaction, "ownership_state", "WAITING_FOR_USER"),
            semantic_description=getattr(interaction, "semantic_description", ""),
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
        from interaction.pending.pending_interaction import PendingInteraction
        return PendingInteraction(
            goal_id=self.goal_id or self.task_id or "unknown_goal",
            task_id=self.task_id,
            workflow_id=self.workflow_id,
            request_id=self.request_id,
            session_id=self.session_id,
            original_request=self.original_request,
            objective=self.objective,
            question=self.prompt_question,
            prompt_question=self.prompt_question,
            missing_slots=list(self.missing_slots),
            required_slots=list(self.required_slots),
            known_entities=dict(self.known_entities),
            required_inputs=list(self.required_inputs),
            resolved_inputs=dict(self.resolved_inputs),
            missing_inputs=list(self.missing_inputs),
            expected_input_types=dict(self.expected_input_types),
            next_expected_input=self.next_expected_input,
            next_expected_action=self.next_expected_action,
            completion_criteria=self.completion_criteria,
            ownership_state=self.ownership_state,
            semantic_description=self.semantic_description,
            action=self.action,
            workflow_type=self.workflow_type,
            current_state=self.current_state,
            current_step=self.current_step,
            waiting_for=self.waiting_for,
            created_at=self.created_at,
            expires_at=self.expires_at,
            status=self.current_state,
            resolved=self.resolved,
        )


# Semantic alias for explicit boundary typing:
OrchestrationTaskContext = TaskContext

__all__ = ["TaskContext", "OrchestrationTaskContext"]
