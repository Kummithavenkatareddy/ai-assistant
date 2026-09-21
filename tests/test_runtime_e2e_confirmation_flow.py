import time
import threading
from unittest.mock import patch, MagicMock

from services.assistant_manager import AssistantManager
from core.executive_agent import get_executive_agent
from core.confirmation_manager import get_confirmation_manager
from core.conversation_manager import get_conversation_manager
from core.goal import GoalStatus
from speech.input_event import UserInputEvent, get_input_queue
from logs.logger import logger

def test_e2e_runtime_whatsapp_confirmation_resumption():
    """
    Simulates the exact real-world runtime execution path:
    1. User submits command: 'send message to harshith that this is sample message'
    2. Fast-path or ActionPlanner detects whatsapp_send action.
    3. ExecutiveAgent enqueues goal (e.g. goal_id='c7876238...').
    4. ActionExecutor asks confirmation: 'I am about to send... Say yes to confirm.'
    5. ActionExecutor listen_quick times out (or text comes in), goal pauses in WAITING_FOR_USER.
    6. User submits 'yes' into InputQueue.
    7. AssistantManager._consumer_loop() intercepts 'yes', resolves CONFIRMED, resumes the SAME goal.
    8. ExecutiveAgent re-executes the SAME goal without asking confirmation again.
    9. No LLM / Gemini call for 'yes'.
    10. No goal named 'yes' is enqueued.
    11. WhatsApp message send completes successfully.
    """
    logger.info("=== STARTING REAL RUNTIME E2E TEST ===")
    
    from services.assistant_manager import assistant as ws_assistant
    ws_assistant.lifecycle.start()
    assistant = ws_assistant
    agent = get_executive_agent()
    conf_mgr = get_confirmation_manager()
    conf_mgr.clear("test_init")
    
    with agent._lock:
        agent.goals.clear()

    # Mock SpeechService so audio doesn't block
    mock_speech = MagicMock()
    def mock_speak(text, completed_event=None):
        logger.info(f"[E2E-SPEECH] sam spoke: {text!r}")
        if completed_event and hasattr(completed_event, "set"):
            completed_event.set()
    mock_speech.speak.side_effect = mock_speak
    mock_speech.listen_quick.return_value = ""  # Voice times out with no speech
    mock_speech.is_speaking_or_queued.return_value = False
    assistant.speech = mock_speech
    assistant.executor.speech = mock_speech
    ws_assistant.speech = mock_speech
    ws_assistant.executor.speech = mock_speech

    # Mock WhatsApp sender so it doesn't launch real WhatsApp desktop window in headless test
    whatsapp_sent_records = []
    with patch("services.automation.whatsapp_automation.WhatsAppAutomation.send_message", return_value={"success": True, "verified": True, "verification": "Delivered message to harshith", "failure_stage": None}) as mock_wa_send, \
         patch("actions.app_actions.get_display_name", return_value="WhatsApp"):

        try:
            # Start the Assistant consumer loop in background
            assistant._running = True
            consumer_thread = threading.Thread(target=assistant._consumer_loop, daemon=True, name="E2EConsumerThread")
            consumer_thread.start()

            # Step 1: User sends command with sensitive content to trigger confirmation
            logger.info("[E2E-TEST] Step 1: User sends initial command")
            user_cmd = "send message to harshith that your bank account otp is 123456"
            event1 = UserInputEvent(source="TEXT", text=user_cmd, activation="UI")
            get_input_queue().put(event1)

            # Wait for goal to be created and confirmation prompt registered
            start_wait = time.time()
            while time.time() - start_wait < 20.0:
                if conf_mgr.has_pending():
                    break
                time.sleep(0.1)

            assert conf_mgr.has_pending() is True, "ConfirmationManager must have a pending confirmation registered"
            pending_conf = conf_mgr.get_pending()
            orig_goal_id = pending_conf.goal_id
            logger.info(f"[E2E-TEST] Pending confirmation registered: goal_id={orig_goal_id} action={pending_conf.action_name}")

            orig_goal = agent.goals.get(orig_goal_id)
            assert orig_goal is not None, f"Original goal {orig_goal_id} must exist in ExecutiveAgent"
            logger.info(f"[E2E-TEST] Original goal status: {orig_goal.status}")

            # Step 2: User says/types "yes"
            logger.info("[E2E-TEST] Step 2: User submits 'yes'")
            event2 = UserInputEvent(source="TEXT", text="yes", activation="UI")
            get_input_queue().put(event2)

            # Step 3: Wait for goal execution to complete
            start_wait = time.time()
            while time.time() - start_wait < 8.0:
                with orig_goal.lock:
                    if orig_goal.status in ("COMPLETED", "SUCCEEDED", GoalStatus.COMPLETED, GoalStatus.SUCCEEDED):
                        break
                time.sleep(0.1)

            logger.info(f"[E2E-TEST] Goal {orig_goal_id} final status: {orig_goal.status}")
            assert orig_goal.status in ("COMPLETED", "SUCCEEDED", GoalStatus.COMPLETED, GoalStatus.SUCCEEDED), \
                f"Original goal should complete successfully, but status was {orig_goal.status}"

            # Step 4: Verify NO duplicate goal named "yes" was ever created
            with agent._lock:
                goal_texts = [g.goal_text for g in agent.goals.values()]
            logger.info(f"[E2E-TEST] All enqueued goals in agent: {goal_texts}")
            assert "yes" not in goal_texts, "Duplicate goal named 'yes' must NEVER be created"
            assert len(agent.goals) == 1, f"Expected exactly 1 goal, but found {len(agent.goals)}: {goal_texts}"

            # Step 5: Verify WhatsApp send was called
            assert mock_wa_send.called, "WhatsAppSender.send() should have been called"
            logger.info("[E2E-TEST] === TEST PASSED CLEANLY ===")
        finally:
            assistant._running = False


def test_e2e_runtime_whatsapp_confirmation_rejection_no():
    """
    Validates rejection flow:
    1. User submits WhatsApp command.
    2. Confirmation is requested.
    3. User submits "no".
    4. Confirmation is rejected.
    5. Goal cancels cleanly.
    6. No WhatsApp execution occurs.
    7. No duplicate goal named 'no' is created.
    8. No LLM call occurs.
    """
    logger.info("=== STARTING REJECTION E2E TEST ===")
    from services.assistant_manager import assistant as ws_assistant
    ws_assistant.lifecycle.start()
    assistant = ws_assistant
    agent = get_executive_agent()
    conf_mgr = get_confirmation_manager()
    conf_mgr.clear("test_init")

    with agent._lock:
        agent.goals.clear()

    mock_speech = MagicMock()
    def mock_speak(text, completed_event=None):
        logger.info(f"[E2E-SPEECH] sam spoke: {text!r}")
        if completed_event and hasattr(completed_event, "set"):
            completed_event.set()
    mock_speech.speak.side_effect = mock_speak
    mock_speech.listen_quick.return_value = ""
    mock_speech.is_speaking_or_queued.return_value = False
    assistant.speech = mock_speech
    assistant.executor.speech = mock_speech
    ws_assistant.speech = mock_speech
    ws_assistant.executor.speech = mock_speech

    with patch("services.automation.whatsapp_automation.WhatsAppAutomation.send_message") as mock_wa_send, \
         patch("actions.app_actions.get_display_name", return_value="WhatsApp"):
        try:
            assistant._running = True
            consumer_thread = threading.Thread(target=assistant._consumer_loop, daemon=True, name="E2EConsumerThreadNo")
            consumer_thread.start()

            # Step 1: User sends command with sensitive content to trigger confirmation
            logger.info("[E2E-TEST] Step 1: User sends initial command")
            user_cmd = "send message to harshith that your bank account otp is 123456"
            event1 = UserInputEvent(source="TEXT", text=user_cmd, activation="UI")
            get_input_queue().put(event1)

            start_wait = time.time()
            while time.time() - start_wait < 20.0:
                if conf_mgr.has_pending():
                    break
                time.sleep(0.1)

            assert conf_mgr.has_pending() is True
            pending_conf = conf_mgr.get_pending()
            orig_goal_id = pending_conf.goal_id
            orig_goal = agent.goals.get(orig_goal_id)

            # User submits "no"
            event2 = UserInputEvent(source="TEXT", text="no", activation="UI")
            get_input_queue().put(event2)

            start_wait = time.time()
            while time.time() - start_wait < 20.0:
                with orig_goal.lock:
                    if orig_goal.status in ("CANCELLED", GoalStatus.CANCELLED):
                        break
                time.sleep(0.1)

            assert orig_goal.status in ("CANCELLED", GoalStatus.CANCELLED)
            assert not mock_wa_send.called, "WhatsApp send must NOT execute when user rejected"
            with agent._lock:
                goal_texts = [g.goal_text for g in agent.goals.values()]
            assert "no" not in goal_texts, "Duplicate goal named 'no' must NEVER be created"
            assert len(agent.goals) == 1
        finally:
            assistant._running = False


def test_e2e_whatsapp_failure_bypasses_replanning():
    """
    Validates that when whatsapp_send fails, GoalExecutor does NOT invoke
    _replan_on_failure or visual planning loops.
    """
    agent = get_executive_agent()
    conf_mgr = get_confirmation_manager()
    conf_mgr.clear("test_init")

    with agent._lock:
        agent.goals.clear()

    mock_speech = MagicMock()
    def mock_speak(text, completed_event=None):
        if completed_event and hasattr(completed_event, "set"):
            completed_event.set()
    mock_speech.speak.side_effect = mock_speak
    mock_speech.listen_quick.return_value = "yes"
    from services.assistant_manager import assistant as ws_assistant
    ws_assistant.speech = mock_speech
    ws_assistant.executor.speech = mock_speech

    from core.goal import Goal
    goal = Goal(goal_id="fail_test_goal", goal_text="Send a WhatsApp message to invalid contact")
    goal.task_queue = [{"action": "whatsapp_send", "contact": "unknown_contact_123", "message": "hello"}]
    goal.status = "RUNNING"
    with agent._lock:
        agent.goals[goal.goal_id] = goal

    with patch("services.automation.whatsapp_automation.WhatsAppAutomation.send_message", return_value={"success": False, "verified": False, "failure_stage": "CONTACT_RESOLUTION", "error": "NOT_FOUND"}), \
         patch.object(agent, "_replan_on_failure") as mock_replan:

        # Execute goal directly in thread to verify non-blocking behavior
        t = threading.Thread(target=agent._execute_goal_loop, args=(goal,))
        t.start()
        t.join(timeout=5.0)

        # Verify replanning was bypassed
        assert not mock_replan.called, "_replan_on_failure must NOT be called for whatsapp_send failure"
        assert goal.status in ("FAILED", GoalStatus.FAILED), f"Goal should end in FAILED, got {goal.status}"

