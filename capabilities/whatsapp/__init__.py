"""Canonical WhatsApp Capability Package (Phase 9R-C8)."""

from capabilities.whatsapp.capability import get_whatsapp_capability
from capabilities.whatsapp.contact_resolver import (
    WhatsAppContactResolver,
    normalize_name,
    normalize_phone,
    check_recipient_integrity,
    is_valid_contact_name,
)
from capabilities.whatsapp.driver import WhatsAppAutomation
from capabilities.whatsapp.tools import (
    WhatsAppSearchContactTool,
    WhatsAppSendMessageTool,
    WhatsAppReadMessagesTool,
)
from capabilities.whatsapp.verification import WhatsAppVerifier

__all__ = [
    "get_whatsapp_capability",
    "WhatsAppContactResolver",
    "normalize_name",
    "normalize_phone",
    "check_recipient_integrity",
    "is_valid_contact_name",
    "WhatsAppAutomation",
    "WhatsAppSearchContactTool",
    "WhatsAppSendMessageTool",
    "WhatsAppReadMessagesTool",
    "WhatsAppVerifier",
]
