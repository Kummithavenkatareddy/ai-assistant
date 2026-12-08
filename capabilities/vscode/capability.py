"""VS Code capability specification (Phase 9R-C8)."""

from __future__ import annotations

from contracts.capability import (
    ApplicationCapability,
    ApplicationRegistrationType,
    CapabilityActionSpec,
)


def get_vscode_capability() -> ApplicationCapability:
    """Returns canonical capability specification for Visual Studio Code."""
    vscode = ApplicationCapability(
        app_name="vscode",
        registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
        display_name="Visual Studio Code",
        aliases=["vscode", "code", "vs code", "visual studio code"],
    )
    vscode.register_action(CapabilityActionSpec(
        action_name="open",
        description="Launch VS Code",
        executor_delegate="DeterministicScheduler",
        verification_strategy="process_window_check",
    ))
    vscode.register_action(CapabilityActionSpec(
        action_name="close",
        description="Close VS Code",
        executor_delegate="DeterministicScheduler",
        verification_strategy="process_closed_check",
    ))
    vscode.register_action(CapabilityActionSpec(
        action_name="open_workspace",
        description="Open workspace path in VS Code",
        required_inputs=["workspace_path"],
        executor_delegate="DeterministicScheduler",
        verification_strategy="process_window_check",
        tool_name="vscode.open_workspace",
    ))
    vscode.register_action(CapabilityActionSpec(
        action_name="get_status",
        description="Get VS Code running status",
        executor_delegate="DeterministicScheduler",
        verification_strategy="read_only",
        tool_name="vscode.get_status",
    ))
    return vscode


__all__ = ["get_vscode_capability"]
