"""
Canonical Layer-1 Voice Interaction Contracts for Sam / Buddy.

Defines the authoritative interaction types and decision data structures
produced immediately after STT, before subordinate task intelligence
or external reasoning is invoked.
"""

from __future__ import annotations

from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, Dict, Any


class InteractionType(str, Enum):
    """
    Canonical Layer-1 interaction types.
    Strictly categorizes what kind of interaction an utterance represents.
    """
    CHAT = "CHAT"
    TASK = "TASK"
    TASK_CONTROL = "TASK_CONTROL"
    CLARIFICATION = "CLARIFICATION"
    IGNORE = "IGNORE"


@dataclass
class InteractionDecision:
    """
    Authoritative, serializable decision structure produced by Layer1IntentRouter.
    Answers: 'What kind of interaction is this?' without executing it.
    """
    interaction_type: InteractionType
    confidence: float
    normalized_text: str
    original_text: str
    reason: str
    session_id: str
    turn_id: str
    active_task_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if isinstance(self.interaction_type, str):
            try:
                self.interaction_type = InteractionType(self.interaction_type)
            except ValueError:
                self.interaction_type = InteractionType.CHAT
        self.confidence = max(0.0, min(1.0, float(self.confidence)))

    def to_dict(self) -> Dict[str, Any]:
        """Serializes interaction decision to a provider-agnostic dictionary."""
        return {
            "interaction_type": self.interaction_type.value,
            "confidence": self.confidence,
            "normalized_text": self.normalized_text,
            "original_text": self.original_text,
            "reason": self.reason,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "active_task_id": self.active_task_id,
            "metadata": dict(self.metadata),
        }
