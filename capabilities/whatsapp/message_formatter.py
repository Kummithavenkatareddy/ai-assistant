"""
Deterministic Message Formatter for voice transcripts and WhatsApp messages.
Formats message text without altering meaning, inventing content, or paraphrasing.
"""

from __future__ import annotations

import os
import re
from typing import Optional, Dict, Any, Tuple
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
    def detect_directives(cls, instruction: str) -> Dict[str, Any]:
        """Extract exact/rewrite/style/language directives from user instruction."""
        low = (instruction or "").lower()
        exact = bool(re.search(r"\b(send\s+exactly\s+this|don'?t\s+rewrite|do\s+not\s+rewrite|verbatim|word\s+for\s+word)\b", low))
        style: Optional[str] = None
        if re.search(r"\b(formal|professional|polite)\b", low):
            style = "formal"
        elif re.search(r"\b(casual|friendly|informal)\b", low):
            style = "casual"
        elif re.search(r"\b(short|brief|concise)\b", low):
            style = "short"
        language: Optional[str] = None
        m_lang = re.search(r"\bin\s+(telugu|hindi|english|tamil|kannada|malayalam)\b", low)
        if m_lang:
            language = m_lang.group(1).lower()
        return {"exact": exact, "style": style, "language": language}

    @classmethod
    def format_message(
        cls,
        text: str,
        ensure_terminal_punctuation: bool = True,
        *,
        exact: bool = False,
        style: Optional[str] = None,
        language: Optional[str] = None,
    ) -> str:
        """
        Formats raw message text deterministically:
        - when `exact=True`: returns text verbatim (stripped only), never altering characters
        - collapses whitespace
        - strips leading command words or artifacts ("saying", "that", ":", etc.)
        - normalizes spoken numbers for units of time/duration (English only)
        - preserves contractions ('I'll', 'I'm', 'can't', etc.)
        - preserves non-English scripts (e.g. Telugu) cleanly
        - capitalizes sentence start and ensures terminal punctuation if requested
        - strictly preserves user words, names, and numbers without inventing information
        """
        if not text:
            return ""
        if exact:
            return text.strip()

        # Preserve non-ASCII scripts (e.g., Telugu) without aggressive English rewrites
        has_non_ascii = any(ord(ch) > 127 for ch in text)
        if has_non_ascii or (language and language.lower() != "english"):
            return re.sub(r"\s+", " ", text.strip())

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

        # 5. Lightweight non-inventive style tweaks
        if style == "formal":
            cleaned = re.sub(r"\bcan't\b", "cannot", cleaned, flags=re.IGNORECASE)
            cleaned = re.sub(r"\bwon't\b", "will not", cleaned, flags=re.IGNORECASE)
            cleaned = re.sub(r"\bi'll\b", "I will", cleaned, flags=re.IGNORECASE)
            cleaned = re.sub(r"\bi'm\b", "I am", cleaned, flags=re.IGNORECASE)
        elif style == "short":
            cleaned = re.sub(r"^(?:hey\s+there,?\s+|hi\s+there,?\s+)", "", cleaned, flags=re.IGNORECASE).strip()

        # 6. Capitalize first letter
        if cleaned and cleaned[0].islower():
            cleaned = cleaned[0].upper() + cleaned[1:]

        # 7. Ensure terminal punctuation if requested
        if ensure_terminal_punctuation and cleaned and not cleaned[-1] in ('.', '!', '?', '"', "'", '…'):
            cleaned += "."

        return cleaned

    @classmethod
    def parse_and_format(cls, text: str, parser_fn=None) -> Optional[Dict[str, Any]]:
        """
        Parses intent and formats contact and message deterministically.
        """
        if not callable(parser_fn):
            return None
        parsed = parser_fn(text)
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

    @classmethod
    def validate_rewrite(cls, original: str, rewritten: str) -> Tuple[bool, str]:
        """Reject rewrites that are empty, invent numbers/URLs/emails, or drastically alter length."""
        orig = (original or "").strip()
        cand = (rewritten or "").strip()
        if not cand:
            return False, "empty_rewrite"
        if "\n\n" in cand or cand.lower().startswith(("here is", "sure,", "rewritten:", "message:")):
            return False, "wrapper_chatter"
        ratio = len(cand) / max(1, len(orig))
        if ratio < 0.45 or ratio > 2.4:
            return False, f"length_ratio_{ratio:.2f}"
        orig_digits = sorted(re.findall(r"\d+", orig))
        cand_digits = sorted(re.findall(r"\d+", cand))
        if orig_digits != cand_digits:
            return False, "numbers_changed"
        for pattern, label in (
            (r"https?://\S+", "url_invented"),
            (r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b", "email_invented"),
        ):
            if len(re.findall(pattern, cand)) > len(re.findall(pattern, orig)):
                return False, label
        return True, "ok"

    @classmethod
    def compose_outgoing_message(
        cls,
        raw_text: str,
        *,
        instruction: str = "",
        exact: bool = False,
        style: Optional[str] = None,
        language: Optional[str] = None,
        llm_gateway: Any = None,
        allow_llm_rewrite: bool = True,
    ) -> Tuple[str, Dict[str, Any]]:
        """
        Compose final outgoing WhatsApp message BEFORE authorization binding.
        - Respects `exact=True` and explicit verbatim directives.
        - Uses local LLM rewriting only for typo/grammar polish when permitted.
        - Falls back deterministically to `format_message()` on validation failure or unavailability.
        """
        directives = cls.detect_directives(instruction)
        eff_exact = bool(exact or directives.get("exact"))
        eff_style = style or directives.get("style")
        eff_lang = language or directives.get("language")

        raw = (raw_text or "").strip()
        if not raw:
            return "", {"mode": "EMPTY", "rewritten": False}
        if eff_exact:
            return raw, {"mode": "EXACT", "rewritten": False}

        has_non_ascii = any(ord(ch) > 127 for ch in raw)
        if has_non_ascii or (eff_lang and str(eff_lang).lower() != "english"):
            clean = re.sub(r"\s+", " ", raw)
            return clean, {"mode": "PRESERVE_SCRIPT", "rewritten": clean != raw}

        deterministic = cls.format_message(
            raw,
            ensure_terminal_punctuation=True,
            exact=False,
            style=eff_style,
            language=eff_lang,
        )

        # Avoid slow/external LLM calls when disabled or in deterministic offline tests without injected gateway
        if not allow_llm_rewrite:
            return deterministic, {"mode": "DETERMINISTIC", "rewritten": deterministic != raw}
        if llm_gateway is None and os.environ.get("TESTING", "").strip() == "1":
            return deterministic, {"mode": "DETERMINISTIC_OFFLINE", "rewritten": deterministic != raw}

        try:
            import hashlib as _hashlib
            import time as _time
            t_start = _time.monotonic()
            system_msg = (
                "Rewrite the extracted message into natural, grammatically correct language suitable for a personal message. "
                "Correct obvious spelling errors and unambiguous speech-recognition mistakes. "
                "Preserve meaning, pronouns, facts, names, numbers, dates, commitments, tone and intended language. "
                "Do not add information. Return only the proposed outgoing message."
            )
            style_hint = f" Tone: {eff_style}." if eff_style else ""
            user_msg = f"Message: {deterministic}{style_hint}"
            provider_name = "injected"
            if llm_gateway is not None:
                gw = llm_gateway
                if hasattr(gw, "generate_text"):
                    resp = gw.generate_text(f"{system_msg}\n\n{user_msg}", role="chat", max_tokens=96, temperature=0.0)
                elif hasattr(gw, "chat"):
                    resp = gw.chat(
                        messages=[
                            {"role": "system", "content": system_msg},
                            {"role": "user", "content": user_msg},
                        ],
                        max_tokens=96,
                        temperature=0.0,
                    )
                else:
                    return deterministic, {"mode": "DETERMINISTIC_NO_GATEWAY", "rewritten": deterministic != raw, "fallback_reason": "unsupported_gateway"}
            else:
                from providers.llm.gateway import RoutingPolicy, generate_chat
                provider_name = "providers.llm.gateway.generate_chat:local"
                resp = generate_chat(
                    prompt=user_msg,
                    system_instruction=system_msg,
                    policy=RoutingPolicy.CONVERSATIONAL,
                    privacy_sensitive=True,
                    allow_cloud_fallback=False,
                    temperature=0.0,
                    max_tokens=96,
                )

            dur_ms = round((_time.monotonic() - t_start) * 1000.0, 2)
            text_out = resp if isinstance(resp, str) else (
                resp.get("content") or resp.get("text") if isinstance(resp, dict)
                else getattr(resp, "content", None) or getattr(resp, "text", "")
            )
            candidate = str(text_out or "").strip().strip('"').strip("'")
            ok, reason = cls.validate_rewrite(deterministic, candidate)
            fp = _hashlib.sha256((candidate if ok else deterministic).encode("utf-8")).hexdigest()[:12]
            if ok:
                logger.info(
                    f"[MessageFormatter] composition_mode=LLM_REWRITE provider={provider_name} "
                    f"validation={reason} changed={candidate != raw} dur_ms={dur_ms} fp={fp}"
                )
                return candidate, {
                    "mode": "LLM_REWRITE",
                    "provider": provider_name,
                    "rewritten": candidate != raw,
                    "validation": reason,
                    "duration_ms": dur_ms,
                    "fingerprint": fp,
                }
            logger.warning(
                f"[MessageFormatter] composition_mode=DETERMINISTIC_FALLBACK provider={provider_name} "
                f"fallback_reason={reason} dur_ms={dur_ms} fp={fp}"
            )
            return deterministic, {
                "mode": "DETERMINISTIC_FALLBACK",
                "provider": provider_name,
                "rewritten": deterministic != raw,
                "validation": reason,
                "fallback_reason": reason,
                "duration_ms": dur_ms,
                "fingerprint": fp,
            }
        except Exception as exc:
            logger.warning(
                f"[MessageFormatter] composition_mode=DETERMINISTIC_FALLBACK fallback_reason={type(exc).__name__}: {exc}"
            )
            return deterministic, {
                "mode": "DETERMINISTIC_FALLBACK",
                "rewritten": deterministic != raw,
                "fallback_reason": f"{type(exc).__name__}: {exc}",
            }
