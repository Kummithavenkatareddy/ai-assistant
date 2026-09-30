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
    only when the parser determines the word is grammatical filler and NOT part
    of a legitimate contact name (such as 'Rishi To').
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

    # Strip trailing " a message", " this message", " message" if matched greedily
    clean_contact = re.sub(r'\s+(?:a\s+|this\s+|the\s+)?(?:whatsapp\s+)?message(?:\s*:)?$', '', clean_contact, flags=re.IGNORECASE).strip()

    # Check if contact ends with trailing preposition "to"
    lower_c = clean_contact.lower()
    if lower_c.endswith(" to") and len(lower_c) > 3:
        potential_name = clean_contact[:-3].strip()

        # Legitimate contact name check in ContactDB
        try:
            from execution.drivers.whatsapp.contacts_db import get_db
            db = get_db()
            db_contacts = db.find_candidates(clean_contact)
            if any(c.name.lower() == lower_c for c in db_contacts):
                return clean_contact, None
        except Exception:
            pass

        # If raw_text contains "to that" or filler after the name
        if raw_text and re.search(r'\b' + re.escape(potential_name) + r'\s+to\s+(?:that|saying|to say|with|:)', raw_text, re.IGNORECASE):
            logger.info(f"[WhatsAppIntentParser] Normalized contact '{clean_contact}' -> '{potential_name}' (grammatical filler 'to that' detected in raw text)")
            return potential_name, None

        # By default, if "to" was at the boundary between recipient and message, normalize to potential_name
        return potential_name, None

    return clean_contact, None


def normalize_message_text(msg: str) -> str:
    """
    Deterministic message text cleanup:
    - trim and collapse repeated whitespace
    - capitalize pronoun 'I' / sentence start where obvious
    - normalize obvious spoken numbers for common units of time/duration
    - preserve contractions ('I'll', 'I'm', 'can't')
    - preserve user wording and meaning without paraphrasing
    """
    if not msg:
        return ""

    # Strip any leading grammatical separators that might have leaked
    text = re.sub(
        r'^(?:(?:to\s+)?that|saying(?:\s+that)?|and\s+say(?:ing)?(?:\s+that)?|and\s+tell\s+(?:him|her|them)(?:\s+that)?|to\s+say(?:\s+that)?|with|message\s+saying|this\s+message\s*:?|message\s*:?|:|,)\s*',
        '',
        msg.strip(),
        flags=re.IGNORECASE
    ).strip()

    # Collapse multiple spaces
    text = re.sub(r'\s+', ' ', text)

    # Normalize obvious spoken numbers for common units of time/count
    num_words = {
        "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
        "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
        "eleven": "11", "twelve": "12", "fifteen": "15", "twenty": "20",
        "thirty": "30", "forty": "40", "fifty": "50"
    }

    def replace_spoken_num(m: re.Match) -> str:
        w = m.group(1).lower()
        unit = m.group(2)
        digit = num_words.get(w, w)
        return f"{digit} {unit}"

    num_pattern = r'\b(' + '|'.join(num_words.keys()) + r')\s+(minutes?|hours?|days?|weeks?|months?|years?|mins?|secs?|seconds?|pm|am)\b'
    text = re.sub(num_pattern, replace_spoken_num, text, flags=re.IGNORECASE)

    # Capitalize spoken pronoun "i" or contractions like "i'll", "i'm"
    if text.startswith("i'") or text.startswith("i "):
        text = "I" + text[1:]
    text = re.sub(r'\bi\b', 'I', text)
    text = re.sub(r"\bi'([a-z]+)\b", r"I'\1", text)

    return text


def parse_whatsapp_intent(text: str) -> Optional[Dict[str, Any]]:
    """
    Deterministically parses a WhatsApp send utterance into structured action arguments.

    Supports:
    - "send Lingesaa a message saying I'll reach home in ten minutes"
    - "send a message to Lingesaa that I'll reach home in ten minutes"
    - "message Lingesaa saying I'll reach home in ten minutes"
    - "tell Lingesaa I'll reach home in ten minutes"
    - "send Lingesaa this message: I'll reach home in ten minutes"
    - "send message to rishi that this is test message"
    - "send message to Suhas Naik saying that I'm late"
    - "send message to Suhas Naik"
    - "send a message to Harshith saying I'm late"
    - "send message to Rahul Kumar saying hello"

    Returns:
        dict: {"action": "whatsapp_send", "contact": str, "message": str, "recipient_type": str}
        or {"action": "whatsapp_send", "error": "AMBIGUOUS_ACTION_ARGUMENTS", "status": "AMBIGUOUS_ACTION_ARGUMENTS"}
        or None if text is not a WhatsApp send command.
    """
    if not text or not isinstance(text, str):
        return None

    clean = text.strip().rstrip(".!?")
    clean = re.sub(
        r'^(?:hey\s+sam\s+)?(?:can\s+you(?:\s+please)?|could\s+you(?:\s+please)?|would\s+you(?:\s+please)?|will\s+you(?:\s+please)?|please)\s+',
        '',
        clean,
        flags=re.IGNORECASE
    ).strip()
    lower = clean.lower()

    # Quick filter: must contain send/message/tell/whatsapp/reply
    send_keywords = ("send", "message", "tell", "whatsapp", "reply")
    if not any(kw in lower for kw in send_keywords):
        return None

    SEP = r"(?:saying(?:\s+that)?|and\s+say(?:ing)?(?:\s+that)?|and\s+tell\s+(?:him|her|them)(?:\s+that)?|to\s+say(?:\s+that)?|(?:to\s+)?that|with|:|,\s*)"

    patterns = [
        # 1. "send (a) (whatsapp) message to <contact> <SEP> <msg>" (supports multi-word contact)
        rf"^send\s+(?:a\s+)?(?:whatsapp\s+)?message\s+to\s+(?P<contact>.+?)\s+{SEP}\s*(?P<msg>.+)$",
        # 1b. "send (this|a) message to all (my) contacts / everyone / broadcast"
        r"^send\s+(?P<msg>(?:this\s+|a\s+)?(?:whatsapp\s+)?message)\s+to\s+(?P<contact>all(?:\s+my)?\s+contacts|everyone|broadcast)$",
        # 1c. "send (a) (whatsapp) message to <contact>" (no message specified; entire remainder is contact)
        r"^send\s+(?:a\s+)?(?:whatsapp\s+)?message\s+to\s+(?P<contact>[^,:]+)$",
        # 1d. "send to <contact>" (no message specified)
        r"^send\s+to\s+(?P<contact>[^,:]+)$",
        # 3. "send <contact> (a|this) (whatsapp) message <SEP> <msg>"
        rf"^send\s+(?!(?:this|that|the|a)\b)(?P<contact>.+?)\s+(?:a\s+|this\s+|the\s+)?(?:whatsapp\s+)?message\s*{SEP}\s*(?P<msg>.+)$",
        # 5. "send (a) whatsapp to <contact> <SEP> <msg>"
        rf"^send\s+(?:a\s+)?whatsapp\s+(?:message\s+)?to\s+(?P<contact>.+?)\s+{SEP}\s*(?P<msg>.+)$",
        # 5b. "send (a) whatsapp to <contact>" (no message specified)
        r"^send\s+(?:a\s+)?whatsapp\s+(?:message\s+)?to\s+(?P<contact>[^,:]+)$",
        # 7. "whatsapp (message) to <contact> <SEP> <msg>"
        rf"^whatsapp\s+(?:message\s+)?to\s+(?P<contact>.+?)\s+{SEP}\s*(?P<msg>.+)$",
        # 7b. "whatsapp (message to) <contact>" (no message specified)
        r"^whatsapp\s+(?:message\s+)?(?:to\s+)?(?P<contact>[^,:]+)$",
        # 8. "message <contact> <SEP> <msg>"
        rf"^message\s+(?!(?:this|that|the|a)\b)(?P<contact>.+?)\s+{SEP}\s*(?P<msg>.+)$",
        # 8b. "message <contact>" (no message specified)
        r"^message\s+(?!(?:this|that|the|a)\b)(?P<contact>[^,:]+)$",
        # 10. "tell <contact> <SEP> <msg>"
        rf"^tell\s+(?!(?:me|us|sam)\b)(?P<contact>.+?)\s+{SEP}\s*(?P<msg>.+)$",
        # 12. "reply to <contact> <SEP> <msg>"
        rf"^reply\s+to\s+(?P<contact>.+?)\s+{SEP}\s*(?P<msg>.+)$",
        # 13. "send <msg> to all (my) contacts / everyone / broadcast"
        r"^send\s+(?P<msg>.+?)\s+to\s+(?P<contact>all(?:\s+my)?\s+contacts|everyone|broadcast)$",
        # 14. "send <contact> <msg> on/via whatsapp"
        r"^send\s+(?!(?:this|that|the|a)\b)(?P<contact>.+?)\s+(?P<msg>.+?)\s+(?:on|via|through)\s+whatsapp$",
        # 15. "send <contact> a (whatsapp) message" (waiting for message slot)
        r"^send\s+(?!(?:this|that|the|a)\b)(?P<contact>.+?)\s+(?:a\s+|this\s+|the\s+)?(?:whatsapp\s+)?message$",
    ]

    for pat in patterns:
        m = re.match(pat, clean, re.IGNORECASE)
        if m:
            contact = m.group("contact").strip()
            raw_msg = (m.group("msg").strip()) if "msg" in m.groupdict() and m.group("msg") else ""

            # When there was no separator, check if contact has message words trailing
            if not raw_msg and contact:
                # Check if contact is multiple words and ends with message words
                words = contact.split()
                if len(words) > 2:
                    # Check known contacts first
                    try:
                        from execution.drivers.whatsapp.contacts_db import get_db
                        db = get_db()
                        for split_idx in range(len(words) - 1, 0, -1):
                            cand_name = " ".join(words[:split_idx])
                            if db.find_candidates(cand_name):
                                contact = cand_name
                                raw_msg = " ".join(words[split_idx:])
                                break
                    except Exception:
                        pass

            # Normalization check
            norm_contact, err = validate_whatsapp_contact(contact, raw_text=clean, message=raw_msg)

            if err == "AMBIGUOUS_ACTION_ARGUMENTS":
                return {
                    "action": "whatsapp_send",
                    "error": "AMBIGUOUS_ACTION_ARGUMENTS",
                    "status": "AMBIGUOUS_ACTION_ARGUMENTS",
                    "contact": contact,
                    "message": raw_msg
                }

            clean_msg = normalize_message_text(raw_msg)

            logger.info(
                f"[WHATSAPP_PARSE]\n"
                f"recipient='{norm_contact}'\n"
                f"message='{clean_msg}'"
            )

            is_bulk = norm_contact.lower() in ("all", "all contacts", "all my contacts", "everyone", "broadcast")
            is_phone = (norm_contact.startswith("+") and norm_contact[1:].isdigit()) or (norm_contact.isdigit() and len(norm_contact) >= 10)
            is_group = "group" in norm_contact.lower()
            
            if is_group:
                recipient_type = "GROUP"
            elif is_phone:
                recipient_type = "PHONE_NUMBER"
            else:
                recipient_type = "NAME"
                
            plan_item = {
                "action": "whatsapp_send",
                "contact": norm_contact,
                "message": clean_msg,
                "recipient_type": recipient_type,
            }
            if is_phone:
                plan_item["phone"] = norm_contact
            if is_bulk:
                plan_item["is_bulk"] = True
            if is_group:
                plan_item["is_group"] = True
            return plan_item

    return None
