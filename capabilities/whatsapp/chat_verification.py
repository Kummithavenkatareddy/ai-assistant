"""Pure leaf WhatsApp active-chat header verification helper.

Separated from capabilities/whatsapp/verification.py so driver.py can verify
active chat headers without forming an import cycle with WhatsAppVerifier.
"""

from __future__ import annotations

from typing import Tuple

from capabilities.whatsapp.contact_resolver import (
    check_recipient_integrity,
    normalize_name,
    similarity_ratio,
)
from logs.logger import logger


def verify_active_chat(expected_recipient: str, active_header_title: str) -> Tuple[bool, str]:
    """
    Verifies that the currently open chat in WhatsApp corresponds to the expected recipient.
    Guards against sending messages to an unintended or stale previous conversation.
    """
    if not active_header_title:
        return False, "CHAT_HEADER_EMPTY"

    norm_expected = normalize_name(expected_recipient)
    norm_active = normalize_name(active_header_title)

    if not norm_expected:
        return False, "EXPECTED_RECIPIENT_EMPTY"

    if norm_expected == norm_active:
        return True, "HEADER_EXACT_MATCH"

    if norm_expected in norm_active or norm_active in norm_expected:
        return True, "HEADER_SUBSTRING_MATCH"

    ratio = similarity_ratio(norm_expected, norm_active)
    if ratio >= 0.85:
        return True, f"HEADER_FUZZY_MATCH_{int(ratio * 100)}"

    is_match, reason = check_recipient_integrity(
        requested_name=expected_recipient,
        requested_phone=None,
        actual_name=active_header_title,
    )
    if is_match:
        return True, f"HEADER_INTEGRITY_MATCH: {reason}"

    logger.warning(
        f"[WhatsAppVerification] Active chat header mismatch: "
        f"expected '{expected_recipient}' (norm: '{norm_expected}'), "
        f"got '{active_header_title}' (norm: '{norm_active}') [ratio={ratio:.2f}]"
    )
    return False, "RECIPIENT_MISMATCH"


__all__ = ["verify_active_chat"]
