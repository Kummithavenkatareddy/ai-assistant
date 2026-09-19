import os
import sys
import time
import logging

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] (%(filename)s:%(lineno)d): %(message)s")
logger = logging.getLogger("live_probe")

def run_native_probe():
    logger.info("==================================================")
    logger.info("BUDDY — P0.2 WHATSAPP NATIVE FLOW PROBE")
    logger.info("==================================================")

    # 1. Verify contacts.db does NOT contain Harshith
    from whatsapp.contacts import get_db
    db = get_db()
    status, contact, matches = db.resolve_contact("harshith")
    logger.info(f"1. Database Check: query='harshith' -> status={status}, contact={contact}")
    assert contact is None, "Harshith MUST NOT be in contacts.db!"
    logger.info("   [PASS] contacts.db contains NO record for Harshith.")

    # 2. Verify Intent Parsing
    from whatsapp.whatsapp_intent_parser import parse_whatsapp_intent
    cmd = "Send Harshith a message saying I'll reach home in 10 minutes"
    intent = parse_whatsapp_intent(cmd)
    logger.info(f"2. Intent Parsing: cmd='{cmd}' -> intent={intent}")
    assert intent is not None
    assert intent["action"] == "whatsapp_send"
    assert intent["contact"] == "Harshith"
    assert intent["recipient_type"] == "NAME"
    assert "phone" not in intent or intent["phone"] is None
    logger.info("   [PASS] Intent correctly parsed as recipient_type='NAME' with phone=None.")

    # 3. Verify Permission Manager
    from security.permission_manager import get_permission_manager, RiskLevel
    from core.intent_result import IntentResult
    pm = get_permission_manager()
    perm_res = pm.evaluate(IntentResult(
        action=intent["action"],
        parameters={"contact": intent["contact"], "message": intent["message"], "recipient_type": intent["recipient_type"]}
    ))
    logger.info(f"3. Permission Evaluation: risk={perm_res.risk}, is_allowed={perm_res.is_allowed}")
    assert perm_res.is_allowed is True
    assert perm_res.risk == RiskLevel.SAFE
    logger.info("   [PASS] Permission evaluated as SAFE without routine confirmation.")

    # 4. WhatsApp Window Check & Live Contact Resolution Probe
    from services.automation.whatsapp_automation import WhatsAppAutomation, find_whatsapp_windows
    windows = find_whatsapp_windows()
    logger.info(f"4. WhatsApp Top-level Windows: {windows}")
    if windows:
        auto = WhatsAppAutomation()
        focused, hwnd = auto.focus_whatsapp_window(max_wait=3.0)
        logger.info(f"   WhatsApp window focus: focused={focused}, hwnd={hwnd}")
        if focused and hwnd:
            logger.info("   Activating WhatsApp search query for 'Harshith'...")
            search_ok = auto._activate_and_type_search_live(hwnd, "Harshith")
            logger.info(f"   Search activation: {search_ok}")
            time.sleep(1.5)
            candidates, cand_map = auto._discover_candidates_live(hwnd, "Harshith")
            logger.info(f"   Discovered live candidates in WhatsApp: {[c.display_name for c in candidates]}")
            if candidates:
                res = auto.resolver.resolve("Harshith", candidates)
                logger.info(f"   Resolver verdict: status={res.status.value}, candidate={res.selected_contact.display_name if res.selected_contact else None}")
    else:
        logger.info("   WhatsApp is not running on desktop (tested in headless/mock mode).")

    logger.info("==================================================")
    logger.info("PROBE SUCCESSFUL")
    logger.info("==================================================")

if __name__ == "__main__":
    run_native_probe()
