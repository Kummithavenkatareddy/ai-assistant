"""
Structured execution failure reporting for Buddy.

Replaces generic failure strings with typed failure metadata identifying the exact stage,
type, reason, and recoverability of failures.
"""

from dataclasses import dataclass, field
from typing import Optional, Dict, Any


@dataclass
class ExecutionFailure:
    failure_type: str  # CONFIRMATION_REJECTED, CONFIRMATION_TIMEOUT, AUDIO_LOCK_FAILED, EXECUTION_TIMEOUT, ELEMENT_NOT_FOUND, AUTOMATION_FAILED, NETWORK_ERROR
    stage: str         # CONFIRMATION, AUDIO, AUTOMATION, UI_GROUNDING, NETWORK, TIMEOUT
    reason: str
    recoverable: bool = False
    details: Dict[str, Any] = field(default_factory=dict)
    actual_exception: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "failure_type": self.failure_type,
            "stage": self.stage,
            "reason": self.reason,
            "recoverable": self.recoverable,
            "details": self.details,
            "actual_exception": self.actual_exception,
        }

    def user_friendly_message(self) -> str:
        if self.failure_type == "CONFIRMATION_REJECTED":
            return "Action cancelled by user."
        elif self.failure_type == "CONFIRMATION_TIMEOUT":
            return "Confirmation timed out."
        elif self.failure_type == "AUDIO_LOCK_FAILED":
            return "Microphone access was unavailable."
        elif self.failure_type == "EXECUTION_TIMEOUT":
            return f"Action execution timed out during stage {self.stage}."
        elif self.failure_type == "ELEMENT_NOT_FOUND":
            return f"Couldn't locate UI element: {self.reason}"
        elif self.failure_type == "AUTOMATION_FAILED":
            return f"Automation failed: {self.reason}"
        elif self.failure_type == "NETWORK_ERROR":
            return f"Network error during {self.stage}: {self.reason}"
        return self.reason
