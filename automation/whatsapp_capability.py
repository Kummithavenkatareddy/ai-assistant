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

        logger.info(f"[WhatsAppCapability] Executing whatsapp_send target='{contact_name}' recipient_type='{recipient_type}' phone='{phone}'")

        from services.automation.whatsapp_automation import WhatsAppAutomation
        automation = WhatsAppAutomation()
        res = automation.send_message(contact_name, message, requested_phone=phone, recipient_type=recipient_type)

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
                if "AMBIGUOUS" in status_msg.upper():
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
