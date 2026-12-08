"""Utilities capability specification (Phase 9R-C8)."""

from __future__ import annotations

from contracts.capability import (
    ApplicationCapability,
    ApplicationRegistrationType,
    CapabilityActionSpec,
)


def get_utilities_capability() -> ApplicationCapability:
    """Returns canonical capability specification for utility tools (e.g. weather)."""
    util = ApplicationCapability(
        app_name="weather",
        registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
        display_name="Weather Utility",
        aliases=["weather", "utilities"],
    )
    util.register_action(CapabilityActionSpec(
        action_name="query",
        description="Query current weather for a city or location",
        required_inputs=["location"],
        executor_delegate="DeterministicScheduler",
        verification_strategy="read_only",
        tool_name="weather.query",
    ))
    return util


__all__ = ["get_utilities_capability"]
