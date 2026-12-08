"""Declarative capability specification for the Phase 13 modular reference capability."""

from __future__ import annotations

from contracts.capability import (
    ApplicationCapability,
    ApplicationRegistrationType,
    CapabilityActionSpec,
)


def get_reference_capability() -> ApplicationCapability:
    """Returns canonical ApplicationCapability spec for isolated reference capability tests."""
    ref = ApplicationCapability(
        app_name="reference",
        registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
        display_name="Modular Reference Capability",
        aliases=["reference", "ref_artifact"],
    )
    ref.register_action(CapabilityActionSpec(
        action_name="inspect",
        description="Read-only inspection of a workspace-scoped artifact",
        required_inputs=["artifact_path"],
        output_fields=["artifact_path", "content", "content_sha256"],
        executor_delegate="DeterministicScheduler",
        verification_strategy="read_only",
        tool_name="reference.inspect",
    ))
    ref.register_action(CapabilityActionSpec(
        action_name="record",
        description="Atomically record a structured workspace artifact (confirmation required on overwrite)",
        required_inputs=["artifact_path", "content"],
        optional_inputs=["overwrite"],
        output_fields=["artifact_path", "bytes_written", "content_sha256"],
        executor_delegate="DeterministicScheduler",
        verification_strategy="filesystem_state_check",
        requires_confirmation=False,
        tool_name="reference.record",
    ))
    return ref


__all__ = ["get_reference_capability"]
