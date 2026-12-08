"""
Canonical WhatsApp Capability Specification for Sam V2.
Consolidated into capabilities/whatsapp/capability.py during Phase E4.

Defines the declarative capability contract for WhatsApp:
- Actions: open, resolve_contact, compose_message, request_confirmation, send_message, verify_delivery
- Tool mappings: whatsapp.search_contact, whatsapp.send_message
- Input requirements, confirmation gates, and verification strategies
"""

from __future__ import annotations

from contracts.capability import (
    ApplicationCapability,
    ApplicationRegistrationType,
    CapabilityActionSpec,
)


def get_whatsapp_capability() -> ApplicationCapability:
    """Returns the canonical ApplicationCapability specification for WhatsApp Desktop."""
    whatsapp = ApplicationCapability(
        app_name="whatsapp",
        registration_type=ApplicationRegistrationType.REGISTERED_APPLICATION,
        display_name="WhatsApp Desktop",
        aliases=["whatsapp", "whats app", "wa"],
    )
    whatsapp.register_action(CapabilityActionSpec(
        action_name="open",
        description="Launch or focus WhatsApp",
        executor_delegate="AgentHarness",
        verification_strategy="process_window_check",
    ))
    whatsapp.register_action(CapabilityActionSpec(
        action_name="resolve_contact",
        description="Resolve recipient contact in WhatsApp",
        required_inputs=["recipient"],
        output_fields=["contact_resolved", "phone_or_jid"],
        executor_delegate="DeterministicScheduler",
        verification_strategy="contact_resolution_check",
        tool_name="whatsapp.search_contact",
    ))
    whatsapp.register_action(CapabilityActionSpec(
        action_name="compose_message",
        description="Compose text message in WhatsApp chat",
        required_inputs=["message"],
        optional_inputs=["recipient"],
        output_fields=["draft_ready"],
        executor_delegate="DeterministicScheduler",
        verification_strategy="chat_input_focused_check",
    ))
    whatsapp.register_action(CapabilityActionSpec(
        action_name="request_confirmation",
        description="Request explicit user confirmation before sending",
        required_inputs=["recipient", "message"],
        executor_delegate="ConfirmationManager",
        verification_strategy="user_confirmation_check",
        requires_confirmation=True,
    ))
    whatsapp.register_action(CapabilityActionSpec(
        action_name="send_message",
        description="Send composed message to WhatsApp recipient",
        required_inputs=["recipient", "message"],
        output_fields=["delivery_status"],
        executor_delegate="DeterministicScheduler",
        verification_strategy="delivery_status_check",
        requires_confirmation=True,  # Safety Invariant: confirmation required
        tool_name="whatsapp.send_message",
    ))
    whatsapp.register_action(CapabilityActionSpec(
        action_name="verify_delivery",
        description="Verify message sent and delivered in chat window",
        required_inputs=["recipient"],
        executor_delegate="DeterministicScheduler",
        verification_strategy="delivery_status_check",
    ))
    return whatsapp


__all__ = ["get_whatsapp_capability"]
