"""Runtime-neutral Application Capability Contracts for SAM.

Defines pure structural dataclasses and enums describing application capabilities,
action specifications, and registration status without coupling to execution or drivers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple


class ApplicationRegistrationType(str, Enum):
    """Classification of an application within the capability system."""

    REGISTERED_APPLICATION = "REGISTERED_APPLICATION"
    UNREGISTERED_APPLICATION = "UNREGISTERED_APPLICATION"


@dataclass
class CapabilityActionSpec:
    """Specification of an actionable capability on an application."""

    action_name: str
    description: str = ""
    required_inputs: List[str] = field(default_factory=list)
    optional_inputs: List[str] = field(default_factory=list)
    output_fields: List[str] = field(default_factory=list)
    executor_delegate: str = "TaskScheduler"
    verification_strategy: str = "process_window_check"
    requires_confirmation: bool = False
    is_critical: bool = True
    retry_policy: Dict[str, Any] = field(default_factory=lambda: {"max_retries": 1, "retry_delay": 1.0})
    tool_name: Optional[str] = None

    def validate_inputs(self, provided_inputs: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Validate whether all required inputs are present."""
        missing = [
            inp
            for inp in self.required_inputs
            if inp not in provided_inputs or provided_inputs[inp] in (None, "")
        ]
        return (len(missing) == 0, missing)


@dataclass
class ApplicationCapability:
    """Registered application capability contract."""

    app_name: str
    registration_type: ApplicationRegistrationType = ApplicationRegistrationType.REGISTERED_APPLICATION
    display_name: str = ""
    aliases: List[str] = field(default_factory=list)
    actions: Dict[str, CapabilityActionSpec] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def supports_action(self, action_name: str) -> bool:
        """Check if this application supports the specified action."""
        normalized = action_name.strip().lower()
        return normalized in self.actions

    def get_action(self, action_name: str) -> Optional[CapabilityActionSpec]:
        """Retrieve the action specification if supported."""
        normalized = action_name.strip().lower()
        return self.actions.get(normalized)

    def register_action(self, spec: CapabilityActionSpec) -> None:
        """Register a new action specification."""
        self.actions[spec.action_name.strip().lower()] = spec


POSITIVE_KEYWORDS = (
    "yes", "yeah", "sure", "proceed", "confirm",
    "ok", "okay", "do it", "yep", "affirmative", "correct", "go ahead",
    "yes please", "yes do it", "sounds good", "please do", "looks good",
    "send it", "okay fine", "ok fine", "fine", "alright", "all right",
    "i'll do it", "ill do it", "sure thing", "yes confirm", "yeah confirm",
    "yes please confirm", "please confirm", "confirm yes", "confirm it",
    "confirm that", "yes send", "yes send it", "yes go ahead", "yes proceed",
    "yeah go ahead", "yep confirm", "sure confirm", "yes please do", "send"
)

NEGATIVE_KEYWORDS = (
    "no", "nope", "cancel", "stop", "don't", "dont",
    "reject", "never mind", "nevermind", "abort", "dismiss", "no thanks",
    "forget it", "cancel that", "cancel send", "don't send", "dont send",
    "do not send", "no cancel"
)

CONFIRMATION_POSITIVE_TOKENS = frozenset(POSITIVE_KEYWORDS)
CONFIRMATION_NEGATIVE_TOKENS = frozenset(NEGATIVE_KEYWORDS)
CONFIRMATION_TOKENS = CONFIRMATION_POSITIVE_TOKENS | CONFIRMATION_NEGATIVE_TOKENS


__all__ = [
    "ApplicationRegistrationType",
    "CapabilityActionSpec",
    "ApplicationCapability",
    "POSITIVE_KEYWORDS",
    "NEGATIVE_KEYWORDS",
    "CONFIRMATION_POSITIVE_TOKENS",
    "CONFIRMATION_NEGATIVE_TOKENS",
    "CONFIRMATION_TOKENS",
]
