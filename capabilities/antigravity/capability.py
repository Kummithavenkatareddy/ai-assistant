"""Antigravity environment capability specification (Phase 9R-C8)."""

from __future__ import annotations

from contracts.capability import (
    ApplicationCapability,
    ApplicationRegistrationType,
    CapabilityActionSpec,
)


def get_antigravity_capability() -> ApplicationCapability:
    """Returns canonical capability specification for Antigravity environment diagnostics."""
    agy = ApplicationCapability(
        app_name="antigravity",
        registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
        display_name="Antigravity Environment",
        aliases=["antigravity", "agy"],
    )
    agy.register_action(CapabilityActionSpec(
        action_name="status",
        description="Query environment diagnostics and CLI availability",
        executor_delegate="DeterministicScheduler",
        verification_strategy="read_only",
        tool_name="antigravity.status",
    ))
    return agy


__all__ = ["get_antigravity_capability"]
