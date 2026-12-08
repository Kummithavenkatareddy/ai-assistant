"""Desktop application capability specification (Phase 9R-C8)."""

from __future__ import annotations

from contracts.capability import (
    ApplicationCapability,
    ApplicationRegistrationType,
    CapabilityActionSpec,
)


def get_desktop_capability() -> ApplicationCapability:
    """Returns canonical capability specification for generic desktop operations."""
    desktop = ApplicationCapability(
        app_name="desktop",
        registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
        display_name="Desktop Environment",
        aliases=["desktop", "windows", "window_manager"],
    )
    desktop.register_action(CapabilityActionSpec(
        action_name="open_app",
        description="Launch or focus a desktop application",
        required_inputs=["app_name"],
        executor_delegate="DeterministicScheduler",
        verification_strategy="process_window_check",
        tool_name="desktop.open_app",
    ))
    desktop.register_action(CapabilityActionSpec(
        action_name="window_control",
        description="Focus, maximize, minimize, restore, or close an active window",
        required_inputs=["operation"],
        executor_delegate="DeterministicScheduler",
        verification_strategy="process_window_check",
        tool_name="desktop.window_control",
    ))
    desktop.register_action(CapabilityActionSpec(
        action_name="media_control",
        description="Send OS media control keys",
        required_inputs=["action"],
        executor_delegate="DeterministicScheduler",
        verification_strategy="process_window_check",
        tool_name="desktop.media_control",
    ))
    return desktop


__all__ = ["get_desktop_capability"]
