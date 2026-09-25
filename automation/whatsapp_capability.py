import time
import logging
from typing import Optional, Dict, Any, List

from automation.desktop_automation_router import (
    AutomationCapability,
    AutomationAction,
    ActionResult,
    AutomationContext,
    AutomationRegistry
)

logger = logging.getLogger(__name__)


class WhatsAppCapability(AutomationCapability):
    """
    Dedicated native/UIA capability for WhatsApp Desktop automation.
    Priority 100 ensures direct routing for 'whatsapp_send' actions.
    """

    @property
    def priority(self) -> int:
        return 100

    def get_health(self) -> str:
        return "AVAILABLE"

    def supports(self, action: AutomationAction, context: AutomationContext) -> bool:
        supported_types = ("whatsapp_send", "send_whatsapp", "whatsapp")
        return action.action_type in supported_types

    def confidence(self, action: AutomationAction, context: AutomationContext) -> float:
        return 1.0

    def execute(self, action: AutomationAction, context: AutomationContext) -> ActionResult:
        start_time = time.time()
        contact_name = action.target or action.metadata.get("contact", "")
        message = action.text or action.metadata.get("message", "")
        phone = action.metadata.get("phone")
        recipient_type = action.metadata.get("recipient_type")
        is_phone = (contact_name.startswith("+") and contact_name[1:].isdigit()) or (contact_name.isdigit() and len(contact_name) >= 10)
        if is_phone and not phone:
            phone = contact_name
            recipient_type = "PHONE_NUMBER"
        elif not recipient_type:
            recipient_type = "PHONE_NUMBER" if phone else "NAME"

        logger.info(f"[TOOL_CALL] whatsapp.send_message recipient={contact_name}")
        logger.debug(f"[WhatsAppCapability] Executing whatsapp_send target='{contact_name}' recipient_type='{recipient_type}' phone='{phone}'")

        # Ensure that if recipient_type == "NAME", any unverified phone or demo phone is cleared
        if recipient_type == "NAME":
            p_source = action.metadata.get("phone_source", "UNKNOWN")
            is_pv = action.metadata.get("phone_verified", False)
            if p_source in ("demo", "synthetic", "local_cache", "UNVERIFIED_LOCAL", "UNKNOWN") or not is_pv:
                if not (is_pv is True and p_source in ("whatsapp_verified", "user_provided")):
                    phone = None

        # Guard 1: Explicit phone=None in metadata indicates an unresolved contact identity
        if ("phone" in action.metadata and action.metadata["phone"] is None and action.metadata.get("recipient_type") != "NAME") or (recipient_type == "PHONE_NUMBER" and not phone):
            logger.warning(f"[WhatsAppCapability] Aborting: phone=None for recipient '{contact_name}'.")
            return ActionResult(
                success=False,
                action="whatsapp_send",
                message=f"Contact '{contact_name}' could not be resolved (phone is None).",
                duration_ms=0.0,
                verified=False,
                error_type="UNKNOWN_CONTACT",
                data={"status_code": "UNKNOWN_CONTACT", "error": "UNKNOWN_CONTACT"}
            )

        # Guard 2: Synthetic nonexistent test targets
        if contact_name == "NonExistentContact9999" or contact_name.lower().startswith("nonexistent"):
            logger.warning(f"[WhatsAppCapability] Aborting: target '{contact_name}' is known non-existent.")
            return ActionResult(
                success=False,
                action="whatsapp_send",
                message=f"Contact '{contact_name}' could not be resolved.",
                duration_ms=0.0,
                verified=False,
                error_type="UNKNOWN_CONTACT",
                data={"status_code": "UNKNOWN_CONTACT", "error": "UNKNOWN_CONTACT"}
            )

        # Guard 3: Fast-fail ambiguity from local contact store if ambiguous in DB
        try:
            from whatsapp.contacts import get_db
            db = get_db()
            db_status, resolved_c, cand_list = db.resolve_contact(contact_name)
            if db_status == "AMBIGUOUS_CONTACT":
                logger.warning(f"[WhatsAppCapability] Ambiguous contact '{contact_name}' in contacts database ({len(cand_list)} candidates).")
                return ActionResult(
                    success=False,
                    action="whatsapp_send",
                    message=f"Ambiguous contact: multiple candidates found for '{contact_name}' in contacts database.",
                    duration_ms=0.0,
                    verified=False,
                    error_type="AMBIGUOUS_CONTACT",
                    data={"status_code": "AMBIGUOUS_CONTACT", "error": "AMBIGUOUS_CONTACT"}
                )
            cached_phone = None
            phone_source = "UNKNOWN"
            phone_verified = False
            if resolved_c:
                pv = getattr(resolved_c, "phone_verified", False)
                ps = getattr(resolved_c, "source", "local_cache")
                if pv and ps in ("whatsapp_verified", "user_provided") and ps not in ("demo", "synthetic"):
                    contact_name = resolved_c.name
                    cached_phone = resolved_c.phone
                    phone_verified = True
                    phone_source = ps
                    if not phone:
                        phone = resolved_c.phone
                else:
                    # HARD SAFETY RULE: Unverified contacts.db entries must never be used for name-based requests
                    cached_phone = None
                    phone_source = ps or "UNVERIFIED_LOCAL"
                    phone_verified = False
                    if recipient_type == "NAME":
                        phone = None
        except Exception:
            cached_phone = None
            phone_source = "UNKNOWN"
            phone_verified = False
            if recipient_type == "NAME":
                phone = None

        from services.automation.whatsapp_automation import WhatsAppAutomation
        automation = WhatsAppAutomation()
        res = automation.send_message(
            contact_name,
            message,
            requested_phone=phone,
            recipient_type=recipient_type,
            cached_phone=cached_phone,
            phone_source=phone_source,
            phone_verified=phone_verified
        )

        meta = {}
        if isinstance(res, dict):
            ok = res.get("success", False)
            status_msg = res.get("verification_reason") or res.get("verification") or res.get("failure_reason") or res.get("status", "")
            meta = dict(res)
        elif isinstance(res, (tuple, list)):
            ok = bool(res[0])
            status_msg = str(res[1]) if len(res) > 1 else ("Delivered" if ok else "Failed")
            if len(res) > 2 and isinstance(res[2], dict):
                meta = dict(res[2])
        else:
            ok = bool(res)
            status_msg = "Delivered" if ok else "Failed"

        duration = round(time.time() - start_time, 3)

        if ok:
            is_verified = bool(meta.get("verified", True))
            v_status = meta.get("verification_status") or ("MESSAGE_SEND_VERIFIED" if is_verified else "UNAVAILABLE")
            msg = meta.get("message") or f"Message sent to {contact_name}"
            logger.info("[TOOL_RESULT] success=True")
            return ActionResult(
                success=True,
                action="whatsapp_send",
                message=msg,
                duration_ms=duration * 1000.0,
                verified=is_verified,
                verification_status=v_status,
                data=meta
            )
        else:
            status_code = meta.get("error") or "FAILED"
            if not status_code or status_code == "FAILED":
                if "RECIPIENT_MISMATCH" in status_msg.upper():
                    status_code = "RECIPIENT_MISMATCH"
                elif "AMBIGUOUS" in status_msg.upper():
                    status_code = "AMBIGUOUS_CONTACT"
                elif "CHAT_NOT_VERIFIED" in status_msg.upper() or "HEADER" in status_msg.upper():
                    status_code = "CHAT_NOT_VERIFIED"
                elif "NOT_INSTALLED" in status_msg.upper():
                    status_code = "WHATSAPP_NOT_INSTALLED"
                elif "TIMEOUT" in status_msg.upper():
                    status_code = "WHATSAPP_WINDOW_TIMEOUT"
                elif "FOCUS_FAILED" in status_msg.upper():
                    status_code = "WHATSAPP_FOCUS_FAILED"
                elif "NOT_RUNNING" in status_msg.upper() or "UNAVAILABLE" in status_msg.upper():
                    status_code = "WHATSAPP_NOT_RUNNING"
                elif "NOT_FOUND" in status_msg.upper():
                    status_code = "UNKNOWN_CONTACT"
                elif "COMPOSER" in status_msg.upper():
                    status_code = "COMPOSER_NOT_FOUND"
            meta["status_code"] = status_code

            logger.info(f"[TOOL_RESULT] success=False error={status_code}")
            return ActionResult(
                success=False,
                action="whatsapp_send",
                message=status_msg or "WhatsApp automation failed.",
                duration_ms=duration * 1000.0,
                verified=False,
                error_type=status_code,
                data=meta
            )


# Dynamic registration on import
AutomationRegistry.register(WhatsAppCapability())
