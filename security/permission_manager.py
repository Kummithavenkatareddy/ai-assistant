"""
Centralized Permission Engine.

Evaluates the risk of any action before execution using pure policy rules and
validated metadata. NEVER imports or invokes live UI automation drivers or
launches external processes.

Risk levels:
  - SAFE: Executes immediately.
  - CONFIRMATION_REQUIRED: Requires user confirmation via voice or UI.
  - DANGEROUS: High risk, potentially destructive. Blocked or requires explicit approval.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
from typing import Any, Dict, Optional

from logs.logger import logger
from security import terminal_policy


class RiskLevel(Enum):
    SAFE = auto()
    CONFIRMATION_REQUIRED = auto()
    DANGEROUS = auto()


@dataclass
class PermissionResult:
    is_allowed: bool
    risk: RiskLevel
    reason: str


_UNTRUSTED_INPUT_SOURCES = frozenset({
    "TOOL",
    "TOOL_OUTPUT",
    "WEB",
    "WEB_CONTENT",
    "DOCUMENT",
    "ASSISTANT",
    "UNTRUSTED",
    "EXTERNAL",
    "WHATSAPP_MESSAGE",
    "CHAT_MESSAGE",
    "INCOMING_MESSAGE",
})

_FORGED_SECURITY_FLAGS = (
    "bypass_permission",
    "skip_recipient_check",
    "force_safe",
    "trusted_override",
    "skip_confirmation",
    "bypass_approval",
)

_VERIFIED_INDIVIDUAL_TYPES = frozenset({"CONTACT", "PERSON", "PHONE_NUMBER", "DIRECT_CHAT"})
_TRUSTED_IDENTITY_SOURCES = frozenset({
    "whatsapp_verified",
    "contacts_db",
    "whatsapp_search",
    "local_cache",
    "verified_contact",
    "contact_index",
    "ui_resolved",
})
_GROUP_KEYWORDS = ("group", "team", "family", "class", "batch")
_BROADCAST_LABELS = frozenset({"all", "all contacts", "all my contacts", "everyone", "broadcast"})
_SENSITIVE_MESSAGE_KEYWORDS = ("otp", "password", "pin", "credit card", "bank account", "transfer money")


def _extract_identity_field(identity: Any, attr: str, default: Any = None) -> Any:
    if isinstance(identity, dict):
        return identity.get(attr, default)
    return getattr(identity, attr, default)


def _evaluate_whatsapp_send_policy(params: Dict[str, Any]) -> PermissionResult:
    """Pure policy evaluator for WhatsApp send actions; zero UIA or driver calls."""
    if not isinstance(params, dict):
        return PermissionResult(False, RiskLevel.DANGEROUS, "Invalid WhatsApp parameters payload.")

    # Reject forged caller security override flags immediately (fail closed)
    for flag in _FORGED_SECURITY_FLAGS:
        if bool(params.get(flag)):
            return PermissionResult(
                is_allowed=False,
                risk=RiskLevel.DANGEROUS,
                reason=f"Forged caller security override flag '{flag}' is forbidden.",
            )

    contact = params.get("contact") or params.get("contact_name") or params.get("recipient") or params.get("target") or ""
    phone = params.get("phone") or ""
    message = params.get("message") or params.get("text", "")
    recipients = params.get("recipients")

    has_recipient = bool(
        (isinstance(contact, str) and contact.strip())
        or (isinstance(contact, list) and len(contact) > 0)
        or (isinstance(phone, str) and phone.strip())
        or (isinstance(recipients, list) and len(recipients) > 0)
    )
    if not has_recipient:
        return PermissionResult(
            is_allowed=False,
            risk=RiskLevel.DANGEROUS,
            reason="WhatsApp recipient identity is missing; failing closed.",
        )

    # 1. Bulk / broadcast check
    is_bulk = (
        bool(params.get("is_bulk"))
        or bool(params.get("bulk"))
        or (isinstance(recipients, list) and len(recipients) > 1)
        or (isinstance(contact, list) and len(contact) > 1)
        or (isinstance(contact, str) and contact.strip().lower() in _BROADCAST_LABELS)
    )
    if is_bulk:
        return PermissionResult(
            is_allowed=True,
            risk=RiskLevel.CONFIRMATION_REQUIRED,
            reason="Bulk or broadcast WhatsApp messaging requires user confirmation.",
        )

    # 2. Destructive WhatsApp operations flag
    if params.get("destructive") or params.get("is_destructive"):
        return PermissionResult(
            is_allowed=True,
            risk=RiskLevel.CONFIRMATION_REQUIRED,
            reason="Destructive WhatsApp operation requires user confirmation.",
        )

    # 3. Sensitive / high-impact operations
    msg_lower = message.lower() if isinstance(message, str) else ""
    is_sensitive = (
        bool(params.get("sensitive"))
        or bool(params.get("high_impact"))
        or any(kw in msg_lower for kw in _SENSITIVE_MESSAGE_KEYWORDS)
    )
    if is_sensitive:
        return PermissionResult(
            is_allowed=True,
            risk=RiskLevel.CONFIRMATION_REQUIRED,
            reason="Sensitive or high-impact WhatsApp message requires user confirmation.",
        )

    # 3b. Contextual replies ALWAYS require explicit approval bound to recipient+draft+context
    if bool(params.get("is_contextual_reply")) or bool(params.get("requires_reply_approval")):
        return PermissionResult(
            is_allowed=True,
            risk=RiskLevel.CONFIRMATION_REQUIRED,
            reason="Context-aware WhatsApp reply requires explicit user approval before sending.",
        )

    # 3c. Low-confidence voice transcription must never auto-send
    raw_conf = params.get("transcription_confidence")
    if raw_conf is not None:
        try:
            if float(raw_conf) < 0.70:
                return PermissionResult(
                    is_allowed=True,
                    risk=RiskLevel.CONFIRMATION_REQUIRED,
                    reason=f"Low voice transcription confidence ({float(raw_conf):.2f}) requires confirmation before sending.",
                )
        except (TypeError, ValueError):
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.CONFIRMATION_REQUIRED,
                reason="Invalid voice transcription confidence; confirmation required.",
            )

    # 4. Untrusted provenance / caller-marked unknown or ambiguous recipient check
    input_source = str(params.get("input_source") or params.get("source") or "").upper().strip()
    if input_source in _UNTRUSTED_INPUT_SOURCES:
        return PermissionResult(
            is_allowed=True,
            risk=RiskLevel.CONFIRMATION_REQUIRED,
            reason=f"WhatsApp action originating from untrusted source '{input_source}' requires confirmation.",
        )

    if params.get("unknown_recipient") or params.get("is_untrusted") or params.get("untrusted"):
        return PermissionResult(
            is_allowed=True,
            risk=RiskLevel.CONFIRMATION_REQUIRED,
            reason="Sending WhatsApp message to an unknown or untrusted recipient requires user confirmation.",
        )

    if params.get("contact_status") in ("UNKNOWN_CONTACT", "AMBIGUOUS_CONTACT", "NOT_FOUND", "UNRESOLVED") or params.get("ambiguous"):
        return PermissionResult(
            is_allowed=True,
            risk=RiskLevel.CONFIRMATION_REQUIRED,
            reason=f"Recipient '{contact}' is ambiguous or not resolved. Requires user clarification.",
        )

    # 5. Pure inspection of any pre-resolved recipient identity object/dict (authoritative facts override flags)
    resolved_identity = params.get("_resolved_identity") or params.get("pre_resolved_identity")
    if params.get("_resolved_identity") is not None and params.get("pre_resolved_identity") is not None:
        a_id = params["_resolved_identity"]
        b_id = params["pre_resolved_identity"]
        if (
            bool(_extract_identity_field(a_id, "is_group", False)) != bool(_extract_identity_field(b_id, "is_group", False))
            or str(_extract_identity_field(a_id, "group_jid", "") or "").strip() != str(_extract_identity_field(b_id, "group_jid", "") or "").strip()
        ):
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.CONFIRMATION_REQUIRED,
                reason="Conflicting recipient identity objects detected; requiring confirmation.",
            )
    resolved_verified = False
    if resolved_identity is not None:
        r_status = str(_extract_identity_field(resolved_identity, "status", "") or "").upper().strip()
        r_is_group = bool(_extract_identity_field(resolved_identity, "is_group", False))
        r_type = str(_extract_identity_field(resolved_identity, "recipient_type", "") or "").upper().strip()
        r_group_jid = str(_extract_identity_field(resolved_identity, "group_jid", "") or "").strip()
        r_source = str(_extract_identity_field(resolved_identity, "source", "") or "").lower().strip()
        r_display = str(_extract_identity_field(resolved_identity, "display_name", "") or "").strip()
        r_name = str(_extract_identity_field(resolved_identity, "name", "") or "").strip()
        r_phone = str(_extract_identity_field(resolved_identity, "phone", "") or "").strip()

        if r_status in ("AMBIGUOUS_CONTACT", "NOT_FOUND", "UNKNOWN_CONTACT", "UNRESOLVED"):
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.CONFIRMATION_REQUIRED,
                reason=f"Resolved recipient status '{r_status}' requires user clarification.",
            )
        if r_is_group or r_type == "GROUP" or bool(r_group_jid):
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.CONFIRMATION_REQUIRED,
                reason=f"Sending WhatsApp message to group '{contact}' requires user confirmation.",
            )
        if r_source == "demo":
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.CONFIRMATION_REQUIRED,
                reason="Demo contact identity cannot auto-authorize WhatsApp messaging.",
            )
        if r_source not in _TRUSTED_IDENTITY_SOURCES:
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.CONFIRMATION_REQUIRED,
                reason=f"Recipient identity source '{r_source or 'missing'}' is not trusted; confirmation required.",
            )
        if isinstance(contact, str) and contact.strip() and (r_display or r_name or r_phone):
            norm_c = contact.strip().lower()
            allowed_labels = {v.lower() for v in (r_display, r_name, r_phone) if v}
            orig_q = str(params.get("original_query") or "").strip().lower()
            if norm_c not in allowed_labels and (not orig_q or orig_q not in allowed_labels):
                return PermissionResult(
                    is_allowed=True,
                    risk=RiskLevel.CONFIRMATION_REQUIRED,
                    reason=f"Recipient label '{contact}' does not match resolved identity.",
                )
        if r_status == "RESOLVED":
            resolved_verified = True

    # 6. Group messaging requires confirmation (including explicit group_jid even if is_group=False)
    rt_upper = str(params.get("recipient_type", "") or "").upper().strip()
    tt_upper = str(params.get("target_type", "") or "").upper().strip()
    has_group_jid = bool(str(params.get("group_jid") or "").strip())
    is_group = (
        bool(params.get("is_group"))
        or has_group_jid
        or rt_upper in ("GROUP", "RECIPIENTTYPE.GROUP")
        or tt_upper in ("GROUP", "RECIPIENTTYPE.GROUP")
        or any(k in str(contact).lower().split() for k in _GROUP_KEYWORDS)
    )
    if is_group:
        return PermissionResult(
            is_allowed=True,
            risk=RiskLevel.CONFIRMATION_REQUIRED,
            reason=f"Sending WhatsApp message to group '{contact}' requires user confirmation.",
        )

    # 7. Require verified or explicitly typed non-group individual identity (do not trust bare label alone)
    if rt_upper in ("UNKNOWN", "UNRESOLVED"):
        return PermissionResult(
            is_allowed=True,
            risk=RiskLevel.CONFIRMATION_REQUIRED,
            reason=f"Recipient '{contact}' has unverified type '{rt_upper}'.",
        )

    if (params.get("uncertain") or params.get("require_known")) and not resolved_verified:
        return PermissionResult(
            is_allowed=True,
            risk=RiskLevel.CONFIRMATION_REQUIRED,
            reason=f"Recipient '{contact}' identity is uncertain or unverified.",
        )

    clean_c = str(contact).strip()
    is_phone_target = bool(
        (isinstance(phone, str) and phone.strip())
        or (clean_c.startswith("+") and clean_c[1:].isdigit())
        or (clean_c.isdigit() and len(clean_c) >= 10)
    )
    if not (resolved_verified or is_phone_target or rt_upper in _VERIFIED_INDIVIDUAL_TYPES):
        return PermissionResult(
            is_allowed=True,
            risk=RiskLevel.CONFIRMATION_REQUIRED,
            reason=f"Unverified WhatsApp contact label '{contact}' requires confirmation or explicit resolution.",
        )

    # 8. Validated non-group individual contact / phone number
    return PermissionResult(
        is_allowed=True,
        risk=RiskLevel.SAFE,
        reason="Normal explicit WhatsApp message.",
    )


class PermissionManager:
    """Evaluates the security and risk level of actions using pure policy rules."""

    def __init__(self) -> None:
        pass

    def evaluate(self, result: Any) -> PermissionResult:
        """Evaluate an action result or dict, set its risk_level, and return PermissionResult."""
        action = result.action if hasattr(result, "action") else result.get("action", "")
        parameters = result.parameters if hasattr(result, "parameters") else result.get("parameters", {})
        perm_res = self._evaluate_risk(action, parameters)
        if hasattr(result, "risk_level"):
            result.risk_level = perm_res.risk.name
        elif isinstance(result, dict):
            result["risk_level"] = perm_res.risk.name
        return perm_res

    def _evaluate_risk(self, action: str, params: dict) -> PermissionResult:
        """Pure risk policy evaluation (zero UI driver instantiation or subprocess launches)."""
        logger.debug(f"[Security] Evaluating permission for action: '{action}'")
        params = params if isinstance(params, dict) else {}

        normalized_action = action
        if action.startswith("open_") and action != "open_app":
            normalized_action = "open_app"

        if normalized_action in (
            "open_app", "close_app", "desktop.open_app", "desktop.close_app",
            "browser_open", "browser_search", "browser.open", "browser.search",
            "browser.inspect_session", "browser.observe", "browser.extract_results",
            "browser.scroll", "browser.tab", "browser.type", "browser.select",
            "browser.perform_web_task", "browser.search_buses",
            "browser_navigate_section", "browser_switch_tab", "browser_new_tab",
            "github_repo_search", "click_element", "input_text",
            "website_search", "movie_search", "bus_search", "browser_play",
            "play_video", "browser_intent",
            "spotify_search", "spotify_play", "spotify_pause", "spotify_next", "spotify_previous",
            "spotify_compound_play", "spotify_generic_play", "spotify_select_result",
            "spotify_resume", "spotify_prev",
            "spotify.search", "spotify.play", "spotify.pause", "spotify.next", "spotify.previous",
            "spotify.select_result", "spotify.shortcut", "spotify_shortcut",
            "files.discover_project", "terminal.git_inspect",
        ):
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.SAFE,
                reason="Safe application, browser, media, or visual desktop interaction.",
            )

        if normalized_action == "browser.click":
            target_text = " ".join(
                str(params.get(k) or "")
                for k in ("target", "element_label", "action_intent", "expected_effect")
            ).lower()
            role = str(params.get("role") or "").lower()
            irreversible_terms = (
                "submit", "pay", "payment", "purchase", "buy", "checkout",
                "place order", "order now", "book now", "confirm", "delete",
                "remove", "send", "transfer", "publish", "authorize",
            )
            if (
                bool(params.get("irreversible"))
                or role in ("submit", "payment")
                or str(params.get("risk_unknown") or "").lower() in ("1", "true", "yes")
                or any(term in target_text for term in irreversible_terms)
            ):
                return PermissionResult(
                    is_allowed=True,
                    risk=RiskLevel.CONFIRMATION_REQUIRED,
                    reason="Irreversible or sensitive browser click requires explicit user confirmation.",
                )
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.SAFE,
                reason="Bounded non-destructive browser click.",
            )

        if action in (
            "prime_video_transaction", "hotstar_subscription", "bookmyshow_booking",
            "abhibus_booking", "redbus_booking", "browser_payment", "browser_purchase",
        ):
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.CONFIRMATION_REQUIRED,
                reason="Financial transactions, ticket bookings, or subscription purchases require user confirmation.",
            )

        if action in ("memory_store", "memory_recall", "memory_forget"):
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.SAFE,
                reason="Memory operations are considered safe.",
            )

        if action in ("screen_analyze", "describe_screen", "screen_summary", "screen_error_analysis"):
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.SAFE,
                reason="Screen analysis and description are read-only.",
            )

        if action in (
            "whatsapp_search", "whatsapp_search_contact", "whatsapp.search_contact",
            "whatsapp_read", "whatsapp_read_messages", "whatsapp.read_messages",
            "whatsapp_read_recent",
        ):
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.SAFE,
                reason="WhatsApp contact search and message reading are non-destructive.",
            )

        if action in ("whatsapp_delete_chat", "whatsapp_clear_chat", "whatsapp_delete_message"):
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.CONFIRMATION_REQUIRED,
                reason="Destructive WhatsApp action requires user confirmation.",
            )

        if action in ("whatsapp_send", "whatsapp_send_message", "whatsapp.send_message"):
            return _evaluate_whatsapp_send_policy(params)

        if action in ("terminal_run", "terminal.execute"):
            command = params.get("command", "")
            is_allowed, term_risk, reason = terminal_policy.evaluate_risk(command)
            if not is_allowed:
                return PermissionResult(is_allowed=False, risk=RiskLevel.DANGEROUS, reason=reason)
            if term_risk == terminal_policy.RiskLevel.SAFE:
                return PermissionResult(True, RiskLevel.SAFE, reason)
            if term_risk == terminal_policy.RiskLevel.MODERATE:
                return PermissionResult(True, RiskLevel.CONFIRMATION_REQUIRED, reason)
            return PermissionResult(True, RiskLevel.CONFIRMATION_REQUIRED, reason)

        if action == "ai_unavailable":
            return PermissionResult(
                is_allowed=False,
                risk=RiskLevel.SAFE,
                reason="AI service is currently unavailable.",
            )

        if action == "unknown":
            return PermissionResult(
                is_allowed=False,
                risk=RiskLevel.SAFE,
                reason="Unknown command.",
            )

        logger.warning(f"[Security] Unhandled action type '{action}', defaulting to DANGEROUS.")
        return PermissionResult(
            is_allowed=True,
            risk=RiskLevel.DANGEROUS,
            reason="Unrecognized action type. Treat as dangerous.",
        )


_manager: Optional[PermissionManager] = None


def get_permission_manager() -> PermissionManager:
    global _manager
    if _manager is None:
        _manager = PermissionManager()
    return _manager
