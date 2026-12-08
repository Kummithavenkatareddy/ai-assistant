"""Terminal capability specification (separated from generic desktop automation)."""

from __future__ import annotations

from contracts.capability import (
    ApplicationCapability,
    ApplicationRegistrationType,
    CapabilityActionSpec,
)


def get_terminal_capability() -> ApplicationCapability:
    """Returns the canonical ApplicationCapability specification for Terminal execution."""
    terminal = ApplicationCapability(
        app_name="terminal",
        registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
        display_name="Terminal / Command Shell",
        aliases=["terminal", "cmd", "powershell", "shell", "bash"],
    )
    terminal.register_action(CapabilityActionSpec(
        action_name="execute",
        description="Execute a shell command with terminal risk policy gating",
        required_inputs=["command"],
        optional_inputs=["timeout", "cwd"],
        output_fields=["stdout", "output"],
        executor_delegate="DeterministicScheduler",
        verification_strategy="process_exit_check",
        requires_confirmation=False,
        tool_name="terminal.execute",
    ))
    return terminal


__all__ = ["get_terminal_capability"]
