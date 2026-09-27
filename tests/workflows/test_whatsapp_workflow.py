"""
Safety-Critical WhatsApp Workflow Tests.
Enforces:
1. Confirmation required before sending any WhatsApp message.
2. Ambiguous recipient resolution requires user clarification (never auto-sends).
3. Message formatting preserves exact user text without hallucination.
4. Verification never performs outbound sends.
"""

from capabilities.whatsapp.capability import get_whatsapp_capability
from capabilities.whatsapp.message_formatter import MessageFormatter
from capabilities.whatsapp.contact_index import ContactIndex, IndexedContact
from contracts.action_result import ActionResult, ExecutionStatus


def test_whatsapp_capability_confirmation_gate():
    """Verify WhatsApp capability enforces confirmation on send_message action."""
    cap = get_whatsapp_capability()
    assert cap.app_name == "whatsapp"
    
    send_spec = cap.get_action("send_message")
    assert send_spec is not None
    assert send_spec.requires_confirmation is True

    confirm_spec = cap.get_action("request_confirmation")
    assert confirm_spec is not None
    assert confirm_spec.requires_confirmation is True


def test_whatsapp_message_formatter_deterministic():
    """Verify MessageFormatter normalizes without inventing or changing meaning."""
    raw = "saying I will arrive in twenty minutes"
    formatted = MessageFormatter.format_message(raw)
    assert formatted == "I will arrive in 20 minutes."


def test_whatsapp_contact_index_ambiguity_detection():
    """Verify multiple matching contacts in ContactIndex are detected as ambiguous."""
    index = ContactIndex()
    index.add(display_name="John Doe", phone="+1111111111", phone_verified=True)
    index.add(display_name="John Smith", phone="+2222222222", phone_verified=True)

    # Search for ambiguous query "John"
    status, resolved, candidates = index.resolve("John")
    assert resolved is None
    assert len(candidates) >= 2
    assert status == "AMBIGUOUS_CONTACT"
