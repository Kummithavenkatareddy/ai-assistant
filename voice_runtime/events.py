"""
Voice Runtime Event Definitions for Sam.

Defines the explicit boundary event between Voice Providers and Sam's Core/UnifiedInputPipeline.
Governing Invariant: Only FINAL transcripts enter UnifiedInputPipeline.
Partial transcripts are informational only and never execute Sam commands.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Dict, Any, Optional


@dataclass(frozen=True)
class VoiceInputEvent:
    """
    Structured event representing speech recognition output at the provider boundary.
    
    Attributes:
        session_id: Unique identifier for the persistent voice session.
        turn_id: Monotonically increasing or unique turn identifier within the session.
        transcript: Recognized speech text.
        language: Language code (e.g. 'en', 'en-IN', 'auto').
        timestamp: Epoch timestamp of the recognition event.
        is_final: True if this is the final transcript for the turn; False for partials.
        source: Always 'VOICE'.
        provider: 'LOCAL', 'GEMINI', or 'SARVAM'.
        metadata: Optional provider-specific diagnostic metadata.
    """
    session_id: str
    turn_id: str
    transcript: str
    language: str = "en"
    timestamp: float = field(default_factory=time.time)
    is_final: bool = True
    source: str = "VOICE"
    provider: str = "LOCAL"
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def turn_key(self) -> str:
        """Composite idempotency key for this turn."""
        return f"{self.session_id}:{self.turn_id}"

    def to_dict(self) -> Dict[str, Any]:
        """Converts the event to a JSON-serializable dictionary."""
        return {
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "transcript": self.transcript,
            "language": self.language,
            "timestamp": self.timestamp,
            "is_final": self.is_final,
            "source": self.source,
            "provider": self.provider,
            "metadata": dict(self.metadata),
        }
