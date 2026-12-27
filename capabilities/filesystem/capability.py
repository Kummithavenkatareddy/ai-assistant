"""Filesystem capability specification (Phase 9R-C8)."""

from __future__ import annotations

from contracts.capability import (
    ApplicationCapability,
    ApplicationRegistrationType,
    CapabilityActionSpec,
)


def get_filesystem_capability() -> ApplicationCapability:
    """Returns canonical capability specification for local filesystem operations."""
    fs = ApplicationCapability(
        app_name="filesystem",
        registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
        display_name="Local Filesystem",
        aliases=["filesystem", "files", "file_system"],
    )
    for act, tool_name, req_conf in (
        ("list", "files.list", False),
        ("read", "files.read", False),
        ("write", "files.write", False),
        ("create", "files.create", False),
        ("move", "files.move", False),
        ("delete", "files.delete", True),
        ("discover_project", "files.discover_project", False),
    ):
        fs.register_action(CapabilityActionSpec(
            action_name=act,
            description=f"Filesystem {act} operation",
            executor_delegate="DeterministicScheduler",
            verification_strategy="filesystem_state_check",
            requires_confirmation=req_conf,
            tool_name=tool_name,
        ))
    return fs


__all__ = ["get_filesystem_capability"]
