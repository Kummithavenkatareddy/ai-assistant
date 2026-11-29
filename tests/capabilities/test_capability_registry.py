"""
Unit tests for core/capability_registry.py and capability contracts.
"""

from capabilities.registry import CapabilityRegistry
from contracts.capability import (
    ApplicationCapability,
    ApplicationRegistrationType,
    CapabilityActionSpec,
)


def test_capability_registry_singleton_and_builtins():
    """Verify CapabilityRegistry initializes with Spotify and WhatsApp capabilities."""
    reg = CapabilityRegistry.get_instance()
    assert reg is not None

    # Check Spotify capability
    _, spotify_cap, _ = reg.resolve_application("spotify")
    assert spotify_cap is not None
    assert spotify_cap.supports_action("play")
    assert spotify_cap.supports_action("pause")

    # Check WhatsApp capability
    _, whatsapp_cap, _ = reg.resolve_application("whatsapp")
    assert whatsapp_cap is not None
    assert whatsapp_cap.supports_action("request_confirmation")
    assert whatsapp_cap.supports_action("compose_message")


def test_capability_input_validation():
    """Verify CapabilityActionSpec input validation for required vs optional slots."""
    action_spec = CapabilityActionSpec(
        action_name="send_email",
        required_inputs=["recipient", "subject"],
        optional_inputs=["cc"]
    )
    
    valid, missing = action_spec.validate_inputs({"recipient": "alice@example.com", "subject": "Hi"})
    assert valid is True
    assert len(missing) == 0

    valid, missing = action_spec.validate_inputs({"recipient": "alice@example.com"})
    assert valid is False
    assert "subject" in missing
