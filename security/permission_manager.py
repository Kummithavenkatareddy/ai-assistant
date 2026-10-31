"""
Centralized Permission Engine.

Evaluates the risk of any action before execution.
Risk levels:
  - SAFE: Executes immediately.
  - CONFIRMATION_REQUIRED: Requires user confirmation via voice or UI.
  - DANGEROUS: High risk, potentially destructive. Might be blocked or require extra confirmation.
"""

from enum import Enum, auto
from dataclasses import dataclass

from logs.logger import logger
from execution.drivers.desktop import terminal_actions
from core.intent_result import IntentResult


class RiskLevel(Enum):
    SAFE = auto()
    CONFIRMATION_REQUIRED = auto()
    DANGEROUS = auto()


@dataclass
class PermissionResult:
    is_allowed: bool
    risk: RiskLevel
    reason: str


class PermissionManager:
    """
    Evaluates the security and risk level of intents and their parameters.
    """

    def __init__(self) -> None:
        pass

    def evaluate(self, result: Any) -> PermissionResult:
        """
        Evaluate an IntentResult or dict, sets its risk_level, and return its PermissionResult.
        """
        action = result.action if hasattr(result, "action") else result.get("action", "")
        parameters = result.parameters if hasattr(result, "parameters") else result.get("parameters", {})
        perm_res = self._evaluate_risk(action, parameters)
        if hasattr(result, "risk_level"):
            result.risk_level = perm_res.risk.name
        elif isinstance(result, dict):
            result["risk_level"] = perm_res.risk.name
        return perm_res

    def _evaluate_risk(self, action: str, params: dict) -> PermissionResult:
        """
        Evaluate an intent and return its PermissionResult.
        """
        logger.debug(f"[Security] Evaluating permission for action: '{action}'")

        # Map RuleEngine specific open_xxx actions to open_app
        normalized_action = action
        if action.startswith("open_") and action != "open_app":
            normalized_action = "open_app"

        if normalized_action in (
            "open_app", "close_app", "desktop.open_app", "desktop.close_app",
            "browser_open", "browser_search",
            "browser_navigate_section", "browser_switch_tab", "browser_new_tab",
            "github_repo_search", "click_element", "input_text",
            "website_search", "movie_search", "bus_search", "browser_play",
            "play_video", "browser_intent",
            "spotify_search", "spotify_play", "spotify_pause", "spotify_next", "spotify_previous",
            "spotify_compound_play", "spotify_generic_play", "spotify_select_result",
            "spotify_resume", "spotify_prev",
            "spotify.search", "spotify.play", "spotify.pause", "spotify.next", "spotify.previous",
            "spotify.select_result", "spotify.shortcut", "spotify_shortcut"
        ):
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.SAFE,
                reason="Safe application, browser, media, or visual desktop interaction."
            )

        if action in (
            "prime_video_transaction", "hotstar_subscription", "bookmyshow_booking",
            "abhibus_booking", "redbus_booking", "browser_payment", "browser_purchase"
        ):
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.CONFIRMATION_REQUIRED,
                reason="Financial transactions, ticket bookings, or subscription purchases require user confirmation."
            )

        if action in ("memory_store", "memory_recall", "memory_forget"):
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.SAFE,
                reason="Memory operations are considered safe."
            )

        if action in ("screen_analyze", "describe_screen", "screen_summary", "screen_error_analysis"):
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.SAFE,
                reason="Screen analysis and description are read-only."
            )

        # Non-destructive WhatsApp actions (search & read)
        if action in (
            "whatsapp_search", "whatsapp_search_contact", "whatsapp.search_contact",
            "whatsapp_read", "whatsapp_read_messages", "whatsapp.read_messages",
            "whatsapp_read_recent"
        ):
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.SAFE,
                reason="WhatsApp contact search and message reading are non-destructive."
            )

        # Destructive WhatsApp actions
        if action in ("whatsapp_delete_chat", "whatsapp_clear_chat", "whatsapp_delete_message"):
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.CONFIRMATION_REQUIRED,
                reason="Destructive WhatsApp action requires user confirmation."
            )

        if action in ("whatsapp_send", "whatsapp_send_message", "whatsapp.send_message"):
            contact = params.get("contact") or params.get("contact_name") or params.get("recipient") or params.get("target") or ""
            message = params.get("message") or params.get("text", "")
            recipients = params.get("recipients")

            # 1. Bulk / broadcast check
            is_bulk = (
                bool(params.get("is_bulk"))
                or bool(params.get("bulk"))
                or (isinstance(recipients, list) and len(recipients) > 1)
                or (isinstance(contact, list) and len(contact) > 1)
                or (isinstance(contact, str) and contact.strip().lower() in (
                    "all", "all contacts", "all my contacts", "everyone", "broadcast"
                ))
            )
            if is_bulk:
                return PermissionResult(
                    is_allowed=True,
                    risk=RiskLevel.CONFIRMATION_REQUIRED,
                    reason="Bulk or broadcast WhatsApp messaging requires user confirmation."
                )

            # 2. Destructive WhatsApp operations flag
            if params.get("destructive") or params.get("is_destructive"):
                return PermissionResult(
                    is_allowed=True,
                    risk=RiskLevel.CONFIRMATION_REQUIRED,
                    reason="Destructive WhatsApp operation requires user confirmation."
                )

            # 3. Sensitive / high-impact operations
            sensitive_keywords = ("otp", "password", "pin", "credit card", "bank account", "transfer money")
            msg_lower = message.lower() if isinstance(message, str) else ""
            is_sensitive = (
                bool(params.get("sensitive"))
                or bool(params.get("high_impact"))
                or any(kw in msg_lower for kw in sensitive_keywords)
            )
            if is_sensitive:
                return PermissionResult(
                    is_allowed=True,
                    risk=RiskLevel.CONFIRMATION_REQUIRED,
                    reason="Sensitive or high-impact WhatsApp message requires user confirmation."
                )

            # 4. Unknown / untrusted recipient check
            if params.get("unknown_recipient") or params.get("is_untrusted") or params.get("untrusted"):
                return PermissionResult(
                    is_allowed=True,
                    risk=RiskLevel.CONFIRMATION_REQUIRED,
                    reason="Sending WhatsApp message to an unknown or untrusted recipient requires user confirmation."
                )

            if params.get("contact_status") in ("UNKNOWN_CONTACT", "AMBIGUOUS_CONTACT") or params.get("ambiguous"):
                return PermissionResult(
                    is_allowed=True,
                    risk=RiskLevel.CONFIRMATION_REQUIRED,
                    reason=f"Recipient '{contact}' is ambiguous or not resolved. Requires user clarification."
                )

            # 5. Group messaging requires confirmation
            is_group = (
                bool(params.get("is_group"))
                or str(params.get("recipient_type", "")).upper() in ("GROUP", "RECIPIENTTYPE.GROUP")
                or str(params.get("target_type", "")).upper() in ("GROUP", "RECIPIENTTYPE.GROUP")
                or any(k in str(contact).lower().split() for k in ("group", "team", "family", "class", "batch"))
            )

            # Authoritative recipient validation check:
            # Do not trust an unvalidated caller-supplied is_group flag alone if recipient resolver provides authoritative info
            if not is_group and not params.get("_recipient_validated") and isinstance(contact, str) and contact.strip():
                clean_c = contact.strip()
                try:
                    from execution.drivers.whatsapp.driver import WhatsAppAutomation
                    wa_auto = WhatsAppAutomation()
                    resolved = wa_auto.resolve_recipient(clean_c)
                    if resolved:
                        if resolved.status == "AMBIGUOUS_CONTACT":
                            return PermissionResult(
                                is_allowed=True,
                                risk=RiskLevel.CONFIRMATION_REQUIRED,
                                reason=f"Recipient '{clean_c}' is ambiguous ({len(resolved.candidates or [])} matches found). Requires user clarification."
                            )
                        elif getattr(resolved, "is_group", False) or resolved.recipient_type == "GROUP":
                            is_group = True
                        elif resolved.status == "NOT_FOUND" and (params.get("uncertain") or params.get("require_known")):
                            return PermissionResult(
                                is_allowed=True,
                                risk=RiskLevel.CONFIRMATION_REQUIRED,
                                reason=f"Recipient '{clean_c}' could not be resolved or verified."
                            )
                except Exception as exc:
                    logger.debug(f"[PermissionManager] Recipient resolver check: {exc}")

            if is_group:
                return PermissionResult(
                    is_allowed=True,
                    risk=RiskLevel.CONFIRMATION_REQUIRED,
                    reason=f"Sending WhatsApp message to group '{contact}' requires user confirmation."
                )

            # 6. Default: Normal explicit WhatsApp message (No routine confirmation required)
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.SAFE,
                reason="Normal explicit WhatsApp message."
            )

        if action == "terminal_run":
            # Delegate to granular terminal risk engine
            command = params.get("command", "")
            is_allowed, term_risk, reason = terminal_actions.evaluate_risk(command)
            
            if not is_allowed:
                return PermissionResult(is_allowed=False, risk=RiskLevel.DANGEROUS, reason=reason)
            
            # Map terminal RiskLevel to core RiskLevel
            if term_risk == terminal_actions.RiskLevel.SAFE:
                # E.g. "git status"
                return PermissionResult(True, RiskLevel.SAFE, reason)
            elif term_risk == terminal_actions.RiskLevel.MODERATE:
                # E.g. "mkdir"
                return PermissionResult(True, RiskLevel.CONFIRMATION_REQUIRED, reason)
            else:
                # E.g. "git push" — DANGEROUS commands require explicit confirmation
                return PermissionResult(True, RiskLevel.CONFIRMATION_REQUIRED, reason)

        if action == "ai_unavailable":
            return PermissionResult(
                is_allowed=False,
                risk=RiskLevel.SAFE,
                reason="AI service is currently unavailable."
            )

        if action == "unknown":
            return PermissionResult(
                is_allowed=False,
                risk=RiskLevel.SAFE,  # Safe to drop
                reason="Unknown command."
            )

        # Default fallback
        logger.warning(f"[Security] Unhandled action type '{action}', defaulting to DANGEROUS.")
        return PermissionResult(
            is_allowed=True,
            risk=RiskLevel.DANGEROUS,
            reason="Unrecognized action type. Treat as dangerous."
        )

# Global singleton
_manager = None

def get_permission_manager() -> PermissionManager:
    global _manager
    if _manager is None:
        _manager = PermissionManager()
    return _manager
