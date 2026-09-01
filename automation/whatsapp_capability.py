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

        logger.info(f"[WhatsAppCapability] Executing whatsapp_send target='{contact_name}'")

        from services.automation.whatsapp_automation import WhatsAppAutomation
        automation = WhatsAppAutomation()

        ok, status_msg = automation.send_message(contact_name, message)
        duration = round(time.time() - start_time, 3)

        if ok:
            return ActionResult("SUCCESS", duration, verification_status=status_msg)
        else:
            status_code = "FAILED"
            if "AMBIGUOUS" in status_msg.upper():
                status_code = "AMBIGUOUS_CONTACT"
            elif "CHAT_NOT_VERIFIED" in status_msg.upper() or "HEADER" in status_msg.upper():
                status_code = "CHAT_NOT_VERIFIED"
            elif "NOT_RUNNING" in status_msg.upper():
                status_code = "WHATSAPP_NOT_RUNNING"
            elif "COMPOSER" in status_msg.upper():
                status_code = "COMPOSER_NOT_FOUND"

            return ActionResult("FAILED", duration, failure_reason=status_msg, metadata={"status_code": status_code})


# Dynamic registration on import
AutomationRegistry.register(WhatsAppCapability())
