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

    from interaction.pending.confirmation_manager import is_confirmation_token, CONFIRMATION_TOKENS
    if is_confirmation_token(clean_contact) or clean_contact.lower() in CONFIRMATION_TOKENS:
        logger.warning(f"[WhatsAppIntentParser] Confirmation token '{clean_contact}' rejected as WhatsApp contact.")
        return "", "INVALID_RECIPIENT_CONFIRMATION_TOKEN"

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
            from capabilities.whatsapp.contacts_db import get_db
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


def parse_whatsapp_read_intent(text: str) -> Optional[Dict[str, Any]]:
    """
    Deterministically parses a WhatsApp read utterance.

    Supports:
    - "what did Rahul last message me?"
    - "what did Rahul message me last?"
    - "what did Suhas send me last?"
    - "what was Rahul's last message?"
    - "what is Rahul's latest message?"
    - "what are the latest messages in Project Team?"
    - "what are the recent messages in Project Team?"
    - "read my last messages from Rahul"
    - "read the latest messages in Project Team"
    - "read Rahul's last message"
    - "read messages from Rahul"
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

    read_patterns = [
        # "what did <contact> (last message me|message me last|send me last|last send me)"
        r"^what\s+did\s+(?P<contact>.+?)\s+(?:last\s+message(?:\s+me)?|message(?:\s+me)?\s+last|send(?:\s+me)?\s+last|last\s+send(?:\s+me)?)$",
        # "what (was|is) <contact>'s (last|latest|recent) message(s) (to me)?"
        r"^what\s+(?:was|is)\s+(?P<contact>.+?)['’]s\s+(?:last|latest|recent)\s+messages?(?:\s+to\s+me)?$",
        # "what are the latest/last/recent messages in/from <contact>"
        r"^what\s+are\s+(?:the\s+)?(?:latest|last|recent)\s+messages?\s+(?:in|from)\s+(?P<contact>.+)$",
        # "read my/the (last|latest|recent) messages? from/in <contact>"
        r"^read\s+(?:(?:my|the)\s+)?(?:last|latest|recent)\s+messages?\s+(?:from|in)\s+(?P<contact>.+)$",
        # "read <contact>'s (last|latest|recent) message(s)"
        r"^read\s+(?P<contact>.+?)['’]s\s+(?:last|latest|recent)\s+messages?$",
        # "read messages from/in <contact>"
        r"^read\s+messages?\s+(?:from|in)\s+(?P<contact>.+)$",
        # "read <contact>'s messages"
        r"^read\s+(?P<contact>.+?)['’]s\s+messages?$",
    ]

    for pat in read_patterns:
        m = re.match(pat, clean, re.IGNORECASE)
        if m:
            contact = m.group("contact").strip()
            norm_contact, err = validate_whatsapp_contact(contact, raw_text=clean)
            if err == "AMBIGUOUS_ACTION_ARGUMENTS":
                return {
                    "action": "whatsapp_read",
                    "error": "AMBIGUOUS_ACTION_ARGUMENTS",
                    "status": "AMBIGUOUS_ACTION_ARGUMENTS",
                    "contact": contact,
                }
            is_group = "group" in norm_contact.lower() or "team" in norm_contact.lower()
            return {
                "action": "whatsapp_read",
                "contact": norm_contact,
                "limit": 5,
                "recipient_type": "GROUP" if is_group else "CONTACT",
                "is_group": is_group,
            }

    return None


def parse_whatsapp_reply_intent(text: str) -> Optional[Dict[str, Any]]:
    """
    Deterministically parses a WhatsApp reply utterance.

    Supports:
    - "read Rahul's last message and reply appropriately"
    - "read the latest messages in Project Team and reply appropriately"
    - "read last message from Rahul and reply saying I'll call him later"
    - "reply to Rahul saying I'll call him later"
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

    # 1. "read <contact>'s (last|latest|recent) message(s) and reply (appropriately)"
    m1 = re.match(
        r"^read\s+(?P<contact>.+?)['’]s\s+(?:last|latest|recent)\s+messages?\s+and\s+reply(?:\s+appropriately)?(?:\s+saying\s+(?P<msg>.+))?$",
        clean,
        re.IGNORECASE
    )
    if m1:
        contact = m1.group("contact").strip()
        custom_msg = m1.group("msg").strip() if m1.group("msg") else ""
        norm_contact, _ = validate_whatsapp_contact(contact, raw_text=clean)
        is_group = "group" in norm_contact.lower() or "team" in norm_contact.lower()
        return {
            "action": "whatsapp_reply",
            "contact": norm_contact,
            "message": custom_msg or "Got your message, will follow up soon.",
            "need_read": True,
            "auto_reply": not bool(custom_msg),
            "recipient_type": "GROUP" if is_group else "CONTACT",
            "is_group": is_group,
        }

    # 2. "read (the) (latest/last/recent) messages in/from <contact> and reply (appropriately)"
    m2 = re.match(
        r"^read\s+(?:the\s+)?(?:latest|last|recent)\s+messages?\s+(?:in|from)\s+(?P<contact>.+?)\s+and\s+reply(?:\s+appropriately)?(?:\s+saying\s+(?P<msg>.+))?$",
        clean,
        re.IGNORECASE
    )
    if m2:
        contact = m2.group("contact").strip()
        custom_msg = m2.group("msg").strip() if m2.group("msg") else ""
        norm_contact, _ = validate_whatsapp_contact(contact, raw_text=clean)
        is_group = "group" in norm_contact.lower() or "team" in norm_contact.lower()
        return {
            "action": "whatsapp_reply",
            "contact": norm_contact,
            "message": custom_msg or "Got the updates, will follow up soon.",
            "need_read": True,
            "auto_reply": not bool(custom_msg),
            "recipient_type": "GROUP" if is_group else "CONTACT",
            "is_group": is_group,
        }

    return None


def parse_whatsapp_intent(text: str) -> Optional[Dict[str, Any]]:
    """
    Deterministically parses a WhatsApp utterance into structured action arguments.
    Supports send, read, and reply workflows.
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

    # 1. Check AI reply intent first
    reply_parsed = parse_whatsapp_reply_intent(clean)
    if reply_parsed:
        return reply_parsed

    # 2. Check read intent
    read_parsed = parse_whatsapp_read_intent(clean)
    if read_parsed:
        return read_parsed

    # Quick filter: must contain send/message/tell/whatsapp/reply
    send_keywords = ("send", "message", "tell", "whatsapp", "reply")
    if not any(kw in lower for kw in send_keywords):
        return None

    SEP = r"(?:saying(?:\s+that)?|and\s+say(?:ing)?(?:\s+that)?|and\s+tell\s+(?:him|her|them)(?:\s+that)?|to\s+say(?:\s+that)?|(?:to\s+)?that|with|:|,\s*)"

    patterns = [
        # Quoted message before recipient: send "I'll reach home in 10 minutes" to Rahul
        r'^send\s+["\u201c\u201d\'](?P<msg>.+?)["\u201c\u201d\']\s+to\s+(?P<contact>.+)$',
        # Quoted message after recipient: send Rahul: "I'll reach home in 20 minutes"
        r'^send\s+(?!(?:this|that|the|a)\b)(?P<contact>[^"\u201c\u201d\':]+?)\s*:?\s*["\u201c\u201d\'](?P<msg>.+?)["\u201c\u201d\']$',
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
        # 16. "send (a) (whatsapp) message <SEP> <msg>" (missing contact)
        rf"^send\s+(?:a\s+)?(?:whatsapp\s+)?message\s+{SEP}\s*(?P<msg>.+)$",
        # 17. "send <msg> message" or "send message <msg>"
        r"^send\s+(?:a\s+)?message\s+(?P<msg>good\s+morning|good\s+night|good\s+evening|good\s+afternoon|hello|hi|hey|congratulations|happy\s+birthday)$",
        # 18. "send <msg>" where msg is greeting / text without recipient (e.g., 'send good night', 'send "good night"')
        r"^send\s+(?P<msg>good\s+morning|good\s+night|good\s+evening|good\s+afternoon|happy\s+birthday|hello|hi|hey|[\"'].+[\"'])$",
    ]

    for pat in patterns:
        m = re.match(pat, clean, re.IGNORECASE)
        if m:
            contact = m.group("contact").strip() if "contact" in m.groupdict() and m.group("contact") else ""
            raw_msg = (m.group("msg").strip()) if "msg" in m.groupdict() and m.group("msg") else ""

            if not contact and raw_msg:
                norm_msg = normalize_message_text(raw_msg)
                return {
                    "action": "whatsapp_send",
                    "contact": "",
                    "message": norm_msg,
                    "recipient_type": "PERSON",
                    "is_group": False,
                    "missing_slots": ["contact"],
                }

            # When there was no separator, check if contact has message words trailing
            if not raw_msg and contact:
                words = contact.split()
                if len(words) > 2:
                    try:
                        from capabilities.whatsapp.contacts_db import get_db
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
            is_group = "group" in norm_contact.lower() or "team" in norm_contact.lower() or "family" in norm_contact.lower()
            
            if is_group:
                recipient_type = "GROUP"
            elif is_phone:
                recipient_type = "PHONE_NUMBER"
            else:
                recipient_type = "CONTACT"
                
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
