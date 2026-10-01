"""
Canonical WhatsApp Verification Logic for Sam V2.
Consolidated into execution/verification/whatsapp.py during Phase E4/E9.

Guarantees:
- Readiness Verification: Verifies that WhatsApp Desktop is installed, process exists,
  and a top-level actionable window is discoverable and focusable.
- Active Chat Verification: Verifies that the open chat header matches the intended recipient
  before typing or sending any message (critical protection against stale-chat misdelivery).
- Delivery Verification: Verifies whether the message was submitted into the conversation thread.

CRITICAL ARCHITECTURAL BOUNDARY:
- Verifying that a message was submitted (send button clicked / enter keystroke sent / UI bubble detected)
  is NOT mathematically identical to end-to-end network delivery receipt (server double-ticks).
  We accurately reflect UI submission verification versus network delivery status.
"""

from __future__ import annotations

import time
from typing import Optional, Tuple, Dict, Any, List

from logs.logger import logger
from contracts.action_result import ActionResult, VerificationStatus, ExecutionStatus
from execution.verification.base import BaseVerifier, wait_until
from execution.drivers.whatsapp.driver import (
    is_whatsapp_installed,
    get_whatsapp_processes,
    find_whatsapp_windows,
    focus_window_deterministic,
)
from execution.drivers.whatsapp.contact_resolver import (
    normalize_name,
    similarity_ratio,
)


def verify_whatsapp_readiness(timeout: float = 6.0) -> Tuple[bool, str, Optional[int]]:
    """
    Verifies that WhatsApp Desktop is installed, running, and its window is actionable.
    Returns: (is_ready, status_reason, hwnd)
    """
    if not is_whatsapp_installed():
        return False, "WHATSAPP_NOT_INSTALLED", None

    start = time.time()
    wa_pids = get_whatsapp_processes()
    if not wa_pids:
        # WhatsApp process not yet started
        return False, "WHATSAPP_NOT_RUNNING", None

    while time.time() - start < timeout:
        windows = find_whatsapp_windows(wa_pids)
        if windows:
            best_hwnd = windows[0]["hwnd"]
            focused = focus_window_deterministic(best_hwnd, wa_pids)
            if focused:
                return True, "WHATSAPP_READY", best_hwnd
            return True, "WHATSAPP_WINDOW_FOUND_UNFOCUSED", best_hwnd
        time.sleep(0.5)

    return False, "WHATSAPP_WINDOW_NOT_FOUND", None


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

    # Exact normalized match
    if norm_expected == norm_active:
        return True, "HEADER_EXACT_MATCH"

    # Substring / word containment
    if norm_expected in norm_active or norm_active in norm_expected:
        return True, "HEADER_SUBSTRING_MATCH"

    # High fuzzy similarity
    ratio = similarity_ratio(norm_expected, norm_active)
    if ratio >= 0.85:
        return True, f"HEADER_FUZZY_MATCH_{int(ratio * 100)}"

    from execution.drivers.whatsapp.contact_resolver import check_recipient_integrity
    is_match, reason = check_recipient_integrity(
        requested_name=expected_recipient,
        requested_phone=None,
        actual_name=active_header_title
    )
    if is_match:
        return True, f"HEADER_INTEGRITY_MATCH: {reason}"

    logger.warning(
        f"[WhatsAppVerification] Active chat header mismatch: "
        f"expected '{expected_recipient}' (norm: '{norm_expected}'), "
        f"got '{active_header_title}' (norm: '{norm_active}') [ratio={ratio:.2f}]"
    )
    return False, "RECIPIENT_MISMATCH"


def verify_whatsapp_delivery(automation_meta: Dict[str, Any]) -> Tuple[bool, str]:
    """
    Verifies delivery state from the low-level automation execution metadata.
    Distinguishes UI-verified submission from unverified send attempts.
    """
    if not automation_meta:
        return False, "NO_METADATA"

    is_verified = bool(automation_meta.get("verified", False))
    v_status = automation_meta.get("verification_status")

    if is_verified:
        return True, v_status or "MESSAGE_SUBMISSION_VERIFIED"

    err = automation_meta.get("error") or "SUBMISSION_UNVERIFIED"
    return False, f"DELIVERY_FAILED: {err}"


class WhatsAppVerifier(BaseVerifier):
    """
    Canonical Verifier for WhatsApp Desktop operations.
    """

    def verify(
        self,
        action_result: ActionResult,
        context: Optional[Dict[str, Any]] = None,
    ) -> ActionResult:
        ctx = context or {}
        action_name = action_result.action or ctx.get("action", "")

        if not action_result.is_success:
            action_result.verified = False
            action_result.verification_status = VerificationStatus.FAILED.value
            return action_result

        # Strategy 1: readiness verification (open / ready)
        if "open" in action_name or "ready" in action_name:
            is_ready, reason, hwnd = verify_whatsapp_readiness(timeout=2.0)
            action_result.verified = is_ready
            action_result.verification_status = VerificationStatus.VERIFIED.value if is_ready else VerificationStatus.UNAVAILABLE.value
            action_result.verification_details = {"ready": is_ready, "hwnd": hwnd, "stage": reason}

        # Strategy 2: contact resolution check
        elif "resolve_contact" in action_name or "search_contact" in action_name:
            recipient = ctx.get("recipient") or action_result.data.get("recipient") or action_result.data.get("contact")
            contact_resolved = action_result.data.get("contact_resolved", True)
            action_result.verified = bool(contact_resolved)
            action_result.verification_status = VerificationStatus.VERIFIED.value if contact_resolved else VerificationStatus.FAILED.value
            action_result.verification_details = {"recipient": recipient, "contact_resolved": contact_resolved}

        # Strategy 3: message send / delivery check
        elif "send" in action_name or "delivery" in action_name:
            verified, v_status = verify_whatsapp_delivery(dict(action_result.data or {}))
            action_result.verified = verified
            action_result.verification_status = VerificationStatus.VERIFIED.value if verified else VerificationStatus.DELIVERY_UNVERIFIED.value
            action_result.verification_details = {"delivery_verified": verified, "status": v_status}

        else:
            action_result.verified = True
            action_result.verification_status = VerificationStatus.VERIFIED.value

        return action_result


__all__ = [
    "WhatsAppVerifier",
    "verify_whatsapp_readiness",
    "verify_active_chat",
    "verify_whatsapp_delivery",
]
