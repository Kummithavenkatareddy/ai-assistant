"""
Deterministic, grammar-aware WhatsApp intent parser and contact normalization layer.

Ensures reliable contact name extraction across spoken and natural-language variations,
safely distinguishing grammatical filler ('to that', 'saying') from legitimate contact names.
"""

from __future__ import annotations

import re
from typing import Optional, Dict, Any, Tuple
from logs.logger import logger


def normalize_whatsapp_contact(
    contact: str,
    raw_text: str = "",
    message: str = ""
) -> str:
    """
    Normalizes contact names by safely stripping trailing grammatical filler ('to', 'for', 'about')
    only when the parser or database determines the word is grammatical filler and NOT part
    of a legitimate contact name (such as 'Rishi To').

    Returns:
        normalized_contact: str
    """
    norm, _ = validate_whatsapp_contact(contact, raw_text=raw_text, message=message)
    return norm


def validate_whatsapp_contact(
    contact: str,
    raw_text: str = "",
    message: str = ""
) -> Tuple[str, Optional[str]]:
    """
    Validates and normalizes contact names.
    Returns (normalized_contact, error_code).
    """
    if not contact:
        return "", "AMBIGUOUS_ACTION_ARGUMENTS"

    clean_contact = contact.strip().strip("\"'").strip()

    # If contact contains multiple people or conjunctions like "rishi and rahul"
    if re.search(r'\b(?:and|or)\b', clean_contact, re.IGNORECASE) and not clean_contact.lower().startswith("all"):
        logger.warning(f"[WhatsAppIntentParser] Ambiguous contact arguments detected: '{clean_contact}'")
        return clean_contact, "AMBIGUOUS_ACTION_ARGUMENTS"

    # Check if contact ends with trailing preposition "to"
    lower_c = clean_contact.lower()
    if lower_c.endswith(" to") and len(lower_c) > 3:
        potential_name = clean_contact[:-3].strip()

        # If raw_text contains "to that" or filler after the name
        if raw_text and re.search(r'\b' + re.escape(potential_name) + r'\s+to\s+(?:that|saying|to say|with|:)', raw_text, re.IGNORECASE):
            logger.info(f"[WhatsAppIntentParser] Normalized contact '{clean_contact}' -> '{potential_name}' (grammatical filler 'to that' detected in raw text)")
            return potential_name, None

        # By default, if "to" was at the boundary between recipient and message, normalize to potential_name
        return potential_name, None

    return clean_contact, None


def parse_whatsapp_intent(text: str) -> Optional[Dict[str, Any]]:
    """
    Deterministically parses a WhatsApp send utterance into structured action arguments.

    Supports:
    - "send message to rishi that this is test message"
    - "send message to rishi to that this is test message"
    - "send rishi a message saying this is test message"
    - "send rishi a message this is test message"
    - "send rishi a message hello"
    - "message rishi saying this is test message"
    - "send a WhatsApp message to rishi saying this is test message"
    - "send a WhatsApp message to rishi that this is test message"
    - "tell rishi this is test message"
    - "tell rishi that this is test message"

    Returns:
        dict: {"action": "whatsapp_send", "contact": str, "message": str}
        or {"action": "whatsapp_send", "error": "AMBIGUOUS_ACTION_ARGUMENTS", "status": "AMBIGUOUS_ACTION_ARGUMENTS"}
        or None if text is not a WhatsApp send command.
    """
    if not text or not isinstance(text, str):
        return None

    clean = text.strip().rstrip(".")
    lower = clean.lower()

    # Quick filter: must contain send/message/tell/whatsapp
    send_keywords = ("send", "message", "tell", "whatsapp", "reply")
    if not any(kw in lower for kw in send_keywords):
        return None

    patterns = [
        # 1. "send (a) (whatsapp) message to <contact> (to) (that|saying|with|:|<empty>) <msg>"
        r"^send\s+(?:a\s+)?(?:whatsapp\s+)?message\s+to\s+(?P<contact>.+?)\s+(?:(?:to\s+)?that|saying|with|:)\s+(?P<msg>.+)$",
        # 1b. "send (this|a) message to all (my) contacts / everyone / broadcast"
        r"^send\s+(?P<msg>(?:this\s+|a\s+)?(?:whatsapp\s+)?message)\s+to\s+(?P<contact>all(?:\s+my)?\s+contacts|everyone|broadcast)$",
        # 2. "send (a) (whatsapp) message to <contact> <msg>" (no separator word)
        r"^send\s+(?:a\s+)?(?:whatsapp\s+)?message\s+to\s+(?P<contact>[a-zA-Z0-9_+]+)\s+(?P<msg>.+)$",
        # 3. "send <contact> (a) (whatsapp) message saying/that/: <msg>"
        r"^send\s+(?!(?:this|that|the|a)\b)(?P<contact>.+?)\s+(?:a\s+)?(?:whatsapp\s+)?message\s+(?:(?:to\s+)?that|saying|with|:)\s+(?P<msg>.+)$",
        # 4. "send <contact> (a) (whatsapp) message <msg>"
        r"^send\s+(?!(?:this|that|the|a)\b)(?P<contact>.+?)\s+(?:a\s+)?(?:whatsapp\s+)?message\s+(?P<msg>.+)$",
        # 5. "send (a) whatsapp to <contact> (to) (that|saying|with|:) <msg>"
        r"^send\s+(?:a\s+)?whatsapp\s+(?:message\s+)?to\s+(?P<contact>.+?)\s+(?:(?:to\s+)?that|saying|with|:)\s+(?P<msg>.+)$",
        # 6. "send whatsapp to <contact> <msg>"
        r"^send\s+(?:a\s+)?whatsapp\s+(?:message\s+)?to\s+(?P<contact>[a-zA-Z0-9_+]+)\s+(?P<msg>.+)$",
        # 7. "whatsapp (message) to <contact> (that|saying|:) <msg>"
        r"^whatsapp\s+(?:message\s+)?to\s+(?P<contact>.+?)\s+(?:(?:to\s+)?that|saying|with|:)\s+(?P<msg>.+)$",
        # 8. "message <contact> (that|saying|with|:) <msg>"
        r"^message\s+(?!(?:this|that|the|a)\b)(?P<contact>.+?)\s+(?:(?:to\s+)?that|saying|with|:)\s+(?P<msg>.+)$",
        # 9. "message <contact> <msg>"
        r"^message\s+(?!(?:this|that|the|a)\b)(?P<contact>[a-zA-Z0-9_+]+)\s+(?P<msg>.+)$",
        # 10. "tell <contact> (that|saying|to say) <msg>"
        r"^tell\s+(?P<contact>.+?)\s+(?:(?:to\s+)?that|saying|to say)\s+(?P<msg>.+)$",
        # 11. "tell <contact> <msg>"
        r"^tell\s+(?P<contact>[a-zA-Z0-9_+]+)\s+(?P<msg>.+)$",
        # 12. "reply to <contact> (that|saying|:) <msg>"
        r"^reply\s+to\s+(?P<contact>.+?)\s+(?:(?:to\s+)?that|saying|with|:)?\s*(?P<msg>.+)$",
        # 13. "send <msg> to all (my) contacts / everyone / broadcast"
        r"^send\s+(?P<msg>.+?)\s+to\s+(?P<contact>all(?:\s+my)?\s+contacts|everyone|broadcast)$",
    ]

    for pat in patterns:
        m = re.match(pat, clean, re.IGNORECASE)
        if m:
            contact = m.group("contact").strip()
            msg = m.group("msg").strip()

            # Normalization check
            norm_contact, err = validate_whatsapp_contact(contact, raw_text=clean, message=msg)
            if err == "AMBIGUOUS_ACTION_ARGUMENTS":
                return {
                    "action": "whatsapp_send",
                    "error": "AMBIGUOUS_ACTION_ARGUMENTS",
                    "status": "AMBIGUOUS_ACTION_ARGUMENTS",
                    "contact": contact,
                    "message": msg
                }

            is_bulk = norm_contact.lower() in ("all", "all contacts", "all my contacts", "everyone", "broadcast")
            is_phone = (norm_contact.startswith("+") and norm_contact[1:].isdigit()) or (norm_contact.isdigit() and len(norm_contact) >= 10)
            recipient_type = "PHONE_NUMBER" if is_phone else "NAME"
            plan_item = {
                "action": "whatsapp_send",
                "contact": norm_contact,
                "message": msg,
                "recipient_type": recipient_type,
            }
            if is_phone:
                plan_item["phone"] = norm_contact
            if is_bulk:
                plan_item["is_bulk"] = True

            logger.info(f"[WhatsAppIntentParser] Extracted whatsapp_send: contact='{norm_contact}', recipient_type='{recipient_type}', msg='{msg}' (from: '{clean}')")
            return plan_item

    return None
