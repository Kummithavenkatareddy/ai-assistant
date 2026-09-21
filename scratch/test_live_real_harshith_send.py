import os
import sys
import time
import logging

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Ensure logging is configured to stdout
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] (%(filename)s:%(lineno)d): %(message)s")
logger = logging.getLogger("live_test")

def run_live_test():
    logger.info("=== STARTING REAL PRODUCTION LIVE TEST (NO MOCKS) ===")
    from services.assistant_manager import assistant
    from speech.input_event import UserInputEvent, get_input_queue
    from core.executive_agent import get_executive_agent
    from core.confirmation_manager import get_confirmation_manager
    from core.goal import GoalStatus
    from whatsapp.contacts import get_db

    # 1. Verify contacts DB directly
    db = get_db()
    status, contact, candidates = db.resolve_contact("harshith")
    logger.info(f"[Direct Check] resolve_contact('harshith') -> status={status}, contact={contact}")
    assert status == "RESOLVED"
    assert contact is not None
    logger.info(f"[Direct Check] Contact name={contact.name}, phone={contact.phone}")

    # 2. Start core assistant services (real input loop, real executor, real executive agent)
    assistant.start()
    agent = get_executive_agent()
    conf_mgr = get_confirmation_manager()
    conf_mgr.clear("live_test_init")

    time.sleep(1.0) # Wait for consumer loop to start

    # 3. Inject exact production user command
    cmd = "send message to harshith that this is test message"
    logger.info(f"[Live Test] Submitting user command: '{cmd}'")
    event = UserInputEvent(source="TEXT", text=cmd, activation="UI")
    get_input_queue().put(event)

    # 4. Monitor execution
    start_time = time.time()
    active_goal = None
    confirmation_detected = False

    while time.time() - start_time < 20.0:
        if conf_mgr.has_pending():
            confirmation_detected = True
            logger.error("[Live Test] UNEXPECTED: ConfirmationManager has a pending confirmation!")
            break

        if agent.goals:
            active_goal = agent._get_active_goal() or list(agent.goals.values())[-1]
            with active_goal.lock:
                current_status = active_goal.status
                if current_status in (GoalStatus.COMPLETED, GoalStatus.SUCCEEDED, "COMPLETED", "SUCCEEDED"):
                    logger.info(f"[Live Test] Goal reached terminal success: {current_status}")
                    break
                elif current_status in (GoalStatus.FAILED, GoalStatus.CANCELLED, "FAILED", "CANCELLED"):
                    logger.warning(f"[Live Test] Goal reached non-success terminal status: {current_status}")
                    break
        time.sleep(0.2)

    total_duration = time.time() - start_time
    logger.info(f"[Live Test] Total elapsed time: {total_duration:.2f}s")
    logger.info(f"[Live Test] Confirmation was requested: {confirmation_detected}")

    if active_goal:
        with active_goal.lock:
            logger.info(f"[Live Test] Final Goal Status: {active_goal.status}")
            logger.info(f"[Live Test] Final Goal Verified: {active_goal.verified}")
            logger.info(f"[Live Test] Authoritative Result: {active_goal.authoritative_result}")
            logger.info(f"[Live Test] Execution Results: {active_goal.execution_results}")

    # 5. Clean shutdown
    assistant.stop()
    logger.info("=== REAL PRODUCTION LIVE TEST COMPLETE ===")

if __name__ == "__main__":
    run_live_test()
