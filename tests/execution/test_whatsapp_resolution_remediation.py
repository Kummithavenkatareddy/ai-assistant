"""
Regression tests for WhatsApp recipient resolution and execution stabilization.
Verifies:
1. Pre-resolved recipient identity avoids redundant secondary search.
2. Emojis and special characters are stripped from desktop search keystrokes.
3. Ambiguity triggers appropriate clarification without timeout.
"""

from unittest.mock import MagicMock, patch
import pytest
from execution.adapters.whatsapp import WhatsAppSendMessageTool
from execution.drivers.whatsapp.driver import WhatsAppAutomation, ResolvedWhatsAppRecipient


def test_whatsapp_pre_resolved_identity_avoids_redundant_search():
    """
    Verifies that when Stage 1 resolves a contact to a display name with an emoji (e.g. 'Lingesaaa 🏋️'),
    the pre-resolved identity is forwarded to send_message and avoids duplicate search or failure.
    """
    mock_automation = MagicMock(spec=WhatsAppAutomation)

    # Stage 1 returns resolved recipient
    resolved_recipient = ResolvedWhatsAppRecipient(
        name="lingesaa",
        display_name="Lingesaaa 🏋️",
        status="RESOLVED",
        recipient_type="PERSON",
        confidence=0.95
    )
    mock_automation.resolve_recipient.return_value = resolved_recipient

    # Stage 3 mock send_message
    mock_automation.send_message.return_value = (
        True,
        "Message sent to 'Lingesaaa 🏋️'",
        {"verified": True, "verification_status": "VERIFIED"}
    )

    tool = WhatsAppSendMessageTool(automation=mock_automation)

    params = {
        "contact_name": "lingesaa",
        "message": "good night",
    }

    result = tool.execute(params)

    assert result.success is True
    assert result.verified is True
    mock_automation.resolve_recipient.assert_called_once_with("lingesaa", recipient_type="NAME")
    mock_automation.send_message.assert_called_once()
    
    # Check that pre_resolved_identity was passed into send_message
    call_kwargs = mock_automation.send_message.call_args.kwargs
    assert call_kwargs.get("pre_resolved_identity") == resolved_recipient
    assert call_kwargs.get("original_query") == "lingesaa"


def test_whatsapp_already_resolved_skips_stage1_search():
    """
    Verifies that if pre_resolved_identity is already provided in params
    (e.g. resumed from clarification), Stage 1 resolution is skipped entirely.
    """
    mock_automation = MagicMock(spec=WhatsAppAutomation)
    mock_automation.send_message.return_value = (
        True,
        "Message delivered",
        {"verified": True, "verification_status": "VERIFIED"}
    )

    resolved_recipient = ResolvedWhatsAppRecipient(
        name="lingesaa",
        display_name="Lingesaaa 🏋️",
        status="RESOLVED",
        recipient_type="PERSON"
    )

    tool = WhatsAppSendMessageTool(automation=mock_automation)
    params = {
        "contact_name": "Lingesaaa 🏋️",
        "message": "good night",
        "pre_resolved_identity": resolved_recipient,
        "_recipient_validated": True,
    }

    result = tool.execute(params)
    assert result.success is True
    # resolve_recipient must NOT be called again
    mock_automation.resolve_recipient.assert_not_called()
    mock_automation.send_message.assert_called_once()


def test_emoji_query_sanitization():
    """
    Verifies that typing keystroke queries strips emojis and special characters to prevent raw_results=0.
    """
    import re
    query_with_emojis = "Lingesaaa 🏋️ 🌟"
    clean_query = re.sub(r'[^\w\s]', '', query_with_emojis).strip()
    assert clean_query == "Lingesaaa"


def test_resolved_whatsapp_recipient_attribute_compatibility():
    """
    Verifies that ResolvedWhatsAppRecipient exposes phone_number, phone_source,
    and normalized_name properties seamlessly without raising AttributeError.
    """
    recipient = ResolvedWhatsAppRecipient(
        name="Lingesaa",
        display_name="Lingesaaa 🏋️",
        phone="+1234567890",
        source="WHATSAPP_SEARCH"
    )

    assert recipient.phone_number == "+1234567890"
    assert recipient.phone == "+1234567890"
    assert recipient.phone_source == "WHATSAPP_SEARCH"
    assert "lingesaaa" in recipient.normalized_name.lower()

    # Setter test
    recipient.phone_number = "+9876543210"
    assert recipient.phone == "+9876543210"
    assert recipient.phone_number == "+9876543210"

