"""
Deterministic Message Formatter for voice transcripts and WhatsApp messages.
Formats message text without altering meaning, inventing content, or paraphrasing.
"""

from __future__ import annotations

import re
from typing import Optional, Dict, Any
from logs.logger import logger


class MessageFormatter:
    """
    Deterministic message formatting and normalization layer.
    """

    NUM_WORDS = {
        "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
        "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
        "eleven": "11", "twelve": "12", "fifteen": "15", "twenty": "20",
        "thirty": "30", "forty": "40", "fifty": "50"
    }

    @classmethod
    def format_message(cls, text: str, ensure_terminal_punctuation: bool = True) -> str:
        """
        Formats raw message text deterministically:
        - collapses whitespace
        - strips leading command words or artifacts ("saying", "that", ":", etc.)
        - normalizes spoken numbers for units of time/duration
        - preserves contractions ('I'll', 'I'm', 'can't', etc.)
        - capitalizes sentence start
        - ensures terminal punctuation if requested
        - strictly preserves user words, names, and numbers without inventing information
        """
        if not text:
            return ""

        # 1. Strip leading command separators / fillers
        cleaned = re.sub(
            r'^(?:(?:to\s+)?that|saying|to say|with|message\s+saying|this\s+message\s*:?|message\s*:?|:)\s+',
            '',
            text.strip(),
            flags=re.IGNORECASE
        ).strip()

        # 2. Collapse whitespace
        cleaned = re.sub(r'\s+', ' ', cleaned).strip()

        # 3. Normalize spoken numbers for common units of time/duration
        def _replace_spoken_num(m: re.Match) -> str:
            w = m.group(1).lower()
            unit = m.group(2)
            digit = cls.NUM_WORDS.get(w, w)
            return f"{digit} {unit}"

        num_pattern = r'\b(' + '|'.join(cls.NUM_WORDS.keys()) + r')\s+(minutes?|hours?|days?|weeks?|months?|years?|mins?|secs?|seconds?|pm|am)\b'
        cleaned = re.sub(num_pattern, _replace_spoken_num, cleaned, flags=re.IGNORECASE)

        # 4. Normalize personal pronouns and contractions
        cleaned = re.sub(r"\bi'll\b", "I'll", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\bi'm\b", "I'm", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\bi'd\b", "I'd", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\bi've\b", "I've", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\bi\b", "I", cleaned)

        # 5. Capitalize first letter
        if cleaned and cleaned[0].islower():
            cleaned = cleaned[0].upper() + cleaned[1:]

        # 6. Ensure terminal punctuation if requested
        if ensure_terminal_punctuation and cleaned and not cleaned[-1] in ('.', '!', '?', '"', "'", '…'):
            cleaned += "."

        return cleaned

    @classmethod
    def parse_and_format(cls, text: str) -> Optional[Dict[str, Any]]:
        """
        Parses intent and formats contact and message deterministically.
        """
        from orchestration.fast_path.whatsapp_parser import parse_whatsapp_intent
        parsed = parse_whatsapp_intent(text)
        if not parsed:
            return None

        contact = parsed.get("contact", "")
        raw_msg = parsed.get("message", "")
        formatted_msg = cls.format_message(raw_msg, ensure_terminal_punctuation=True)

        return {
            "action": parsed.get("action", "whatsapp_send"),
            "contact": contact,
            "message": formatted_msg,
            "raw_message": raw_msg,
            "recipient_type": parsed.get("recipient_type", "NAME"),
            "phone": parsed.get("phone")
        }
