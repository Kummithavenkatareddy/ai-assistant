"""
Main Agent Intent Decision Contract for Sam V2 Multi-Agent Architecture.
contracts/agents/intent.py

Defines the typed intent decision produced by the Main Agent when processing user utterances.
Invariants:
- Categorizes intent into CHAT, ACTIONABLE_TASK, TASK_CONTROL, CLARIFICATION_REQUIRED, or IGNORE.
- Strict confidence bounds in [0.0, 1.0].
- Preserves 100% bidirectional compatibility with contracts.decision_routing.InteractionDecision.
- CRITICAL: Intent classification is NOT permission authorization. An intent proposal never authorizes execution.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional, Union
from pydantic import BaseModel, Field, field_validator, model_validator

from contracts.decision_routing import InteractionDecision, InteractionType


class IntentType(str, Enum):
    """Authoritative intent classifications produced by the Main Agent."""
    CHAT = "CHAT"
    ACTIONABLE_TASK = "ACTIONABLE_TASK"
    TASK_CONTROL = "TASK_CONTROL"
    TASK_MODIFICATION = "TASK_MODIFICATION"
    CLARIFICATION_REQUIRED = "CLARIFICATION_REQUIRED"
    MEMORY_OPERATION = "MEMORY_OPERATION"
    IGNORE = "IGNORE"


# Mapping between IntentType and legacy Layer-1 InteractionType
INTENT_TO_INTERACTION_TYPE_MAP: Dict[IntentType, InteractionType] = {
    IntentType.CHAT: InteractionType.CHAT,
    IntentType.ACTIONABLE_TASK: InteractionType.TASK,
    IntentType.TASK_CONTROL: InteractionType.TASK_CONTROL,
    IntentType.TASK_MODIFICATION: InteractionType.TASK,
    IntentType.CLARIFICATION_REQUIRED: InteractionType.CLARIFICATION,
    IntentType.MEMORY_OPERATION: InteractionType.CHAT,
    IntentType.IGNORE: InteractionType.IGNORE,
}

INTERACTION_TO_INTENT_TYPE_MAP: Dict[InteractionType, IntentType] = {
    InteractionType.CHAT: IntentType.CHAT,
    InteractionType.TASK: IntentType.ACTIONABLE_TASK,
    InteractionType.TASK_CONTROL: IntentType.TASK_CONTROL,
    InteractionType.CLARIFICATION: IntentType.CLARIFICATION_REQUIRED,
    InteractionType.IGNORE: IntentType.IGNORE,
}


class MemoryTargetSpec(BaseModel):
    """Typed single target within a memory retrieval or mutation decision."""
    operation: str = Field(default="RECALL", description="REMEMBER | UPDATE | FORGET | RECALL | CLARIFY")
    slot: str = Field(default="", description="Normalized canonical preference slot/category")
    raw_slot: str = Field(default="", description="Raw category phrase from utterance before normalization")
    value: str = Field(default="", description="Extracted preference value when applicable")
    query: str = Field(default="", description="Search/lookup phrase for recall")
    needs_clarification: bool = Field(default=False)
    clarification_reason: str = Field(default="")

    model_config = {"extra": "forbid", "frozen": False}


class MemoryDecisionPayload(BaseModel):
    """Typed memory decision supporting validated single mutations and multi-target recall."""
    operation: str = Field(default="RECALL", description="REMEMBER | UPDATE | FORGET | RECALL | CLARIFY")
    targets: List[MemoryTargetSpec] = Field(default_factory=list, description="Ordered, deduplicated targets (max 6)")
    needs_clarification: bool = Field(default=False)
    clarification_reason: str = Field(default="")
    context_inherited: bool = Field(default=False)
    raw_transcript: str = Field(default="", description="Verbatim original utterance preserved separately")

    model_config = {"extra": "forbid", "frozen": False}


class IntentDecisionContract(BaseModel):
    """
    Strongly-typed intent decision contract.
    Answers: 'What does the user want?' without executing or authorizing actions.
    """
    intent_type: IntentType = Field(..., description="Canonical category of the user interaction")
    confidence: float = Field(..., ge=0.0, le=1.0, description="Confidence score clamped to [0.0, 1.0]")
    normalized_user_request: str = Field(..., description="Cleaned, standardized user prompt text")
    original_text: str = Field(..., description="Raw text received from user or STT transcript")
    session_id: str = Field(..., description="Runtime interaction session ID")
    conversation_id: str = Field(default="default_conversation", description="High-level conversation thread ID")
    active_task_id: Optional[str] = Field(default=None, description="Active task ID if referencing an existing task")
    target_task_id: Optional[str] = Field(default=None, description="Target task ID for modification or control")
    modification_details: Dict[str, Any] = Field(default_factory=dict, description="Modification slots or delta parameters")
    classification_reason: str = Field(default="", description="Diagnostic reason code or explanation for classification")
    user_facing_clarification: Optional[str] = Field(
        default=None,
        description="Clarification prompt for user when intent is CLARIFICATION_REQUIRED"
    )
    requires_context_resolution: bool = Field(
        default=False,
        description="Whether ambiguous references require retrieval from task or memory context"
    )
    memory_decision: Optional[MemoryDecisionPayload] = Field(
        default=None,
        description="Typed memory decision for single mutations or multi-target recall",
    )
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Diagnostic telemetry and metadata")

    model_config = {
        "extra": "forbid",
        "frozen": False,
        "populate_by_name": True,
    }

    @property
    def is_authorization(self) -> bool:
        """
        SECURITY INVARIANT: An intent decision is NEVER an execution authorization.
        Always returns False.
        """
        return False

    @model_validator(mode="after")
    def validate_clarification_requirement(self) -> IntentDecisionContract:
        """If CLARIFICATION_REQUIRED is selected, user_facing_clarification should be present."""
        if self.intent_type == IntentType.CLARIFICATION_REQUIRED:
            if not self.user_facing_clarification or not self.user_facing_clarification.strip():
                # Set a safe default clarification if none provided
                self.user_facing_clarification = "Could you please clarify what you would like me to do?"
        return self

    def to_dict(self) -> Dict[str, Any]:
        """Serializes contract to a provider-agnostic dictionary."""
        return self.model_dump(mode="json", exclude_none=False)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> IntentDecisionContract:
        """Constructs contract from dictionary."""
        return cls.model_validate(data)

    def to_interaction_decision(self) -> InteractionDecision:
        """
        Adapts this typed IntentDecisionContract to the legacy Layer1 InteractionDecision
        consumed by existing production routers and assistants.
        """
        target_type = INTENT_TO_INTERACTION_TYPE_MAP.get(self.intent_type, InteractionType.CHAT)
        meta = dict(self.metadata)
        meta["requires_context_resolution"] = self.requires_context_resolution
        meta["classification_reason"] = self.classification_reason
        if self.intent_type == IntentType.TASK_MODIFICATION:
            meta["is_modification"] = True
        if self.modification_details:
            meta["modification_details"] = self.modification_details
        if self.target_task_id:
            meta["target_task_id"] = self.target_task_id
        if self.user_facing_clarification:
            meta["user_facing_clarification"] = self.user_facing_clarification
        if self.conversation_id:
            meta["conversation_id"] = self.conversation_id
        if self.memory_decision is not None:
            meta["memory_decision"] = self.memory_decision.model_dump(mode="json")

        effective_task_id = self.target_task_id or self.active_task_id

        return InteractionDecision(
            interaction_type=target_type,
            confidence=self.confidence,
            normalized_text=self.normalized_user_request,
            original_text=self.original_text,
            reason=self.classification_reason or f"Classified as {self.intent_type.value}",
            session_id=self.session_id,
            turn_id=str(self.metadata.get("turn_id") or "default_turn"),
            active_task_id=effective_task_id,
            metadata=meta,
        )

    @classmethod
    def from_interaction_decision(
        cls,
        decision: InteractionDecision,
        conversation_id: str = "default_conversation",
    ) -> IntentDecisionContract:
        """
        Adapts a legacy Layer1 InteractionDecision into a strongly-typed IntentDecisionContract.
        """
        meta = dict(decision.metadata) if decision.metadata else {}
        intent = INTERACTION_TO_INTENT_TYPE_MAP.get(decision.interaction_type, IntentType.CHAT)
        if decision.interaction_type == InteractionType.TASK and meta.get("is_modification"):
            intent = IntentType.TASK_MODIFICATION

        clarification = meta.get("user_facing_clarification")
        conv_id = meta.get("conversation_id", conversation_id)
        req_res = meta.get("requires_context_resolution", False)
        target_tid = meta.get("target_task_id") or decision.active_task_id
        mod_details = meta.get("modification_details", {})
        raw_mem_dec = meta.get("memory_decision")
        mem_dec = MemoryDecisionPayload.model_validate(raw_mem_dec) if isinstance(raw_mem_dec, dict) else None

        return cls(
            intent_type=intent,
            confidence=decision.confidence,
            normalized_user_request=decision.normalized_text,
            original_text=decision.original_text,
            session_id=decision.session_id,
            conversation_id=conv_id,
            active_task_id=decision.active_task_id,
            target_task_id=target_tid,
            modification_details=mod_details,
            classification_reason=decision.reason,
            user_facing_clarification=clarification,
            requires_context_resolution=req_res,
            memory_decision=mem_dec,
            metadata=meta,
        )


__all__ = [
    "IntentType",
    "INTENT_TO_INTERACTION_TYPE_MAP",
    "INTERACTION_TO_INTENT_TYPE_MAP",
    "MemoryTargetSpec",
    "MemoryDecisionPayload",
    "IntentDecisionContract",
]

