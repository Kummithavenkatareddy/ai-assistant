import time
import threading
from unittest.mock import patch, MagicMock
import pytest

from core.executive_agent import get_executive_agent
from core.confirmation_manager import get_confirmation_manager
from core.conversation_manager import ConversationManager
from core.goal import GoalStatus
from speech.input_event import UserInputEvent, get_input_queue
from whatsapp.contacts import ContactDB, get_db
from security.permission_manager import get_permission_manager, RiskLevel
from core.intent_result import IntentResult
from services.assistant_manager import AssistantManager

@pytest.fixture(autouse=True)
def clean_state():
    conf_mgr = get_confirmation_manager()
    conf_mgr.clear("test_init")
    agent = get_executive_agent()
    with agent._lock:
        agent.goals.clear()
        agent._active_goal_id = None
        agent._active_goal_threads.clear()
    q = get_input_queue()
    while not q.empty():
        try:
            q.get_nowait()
        except Exception:
            break
    from services.assistant_manager import assistant as ws_assistant
    from unittest.mock import Mock, MagicMock
    if ws_assistant and hasattr(ws_assistant, "executor") and ws_assistant.executor:
        if isinstance(ws_assistant.executor.speech, (Mock, MagicMock)):
            if isinstance(ws_assistant.executor.speech.listen_quick, (Mock, MagicMock)):
                ws_assistant.executor.speech.listen_quick.return_value = ""
    yield
    conf_mgr.clear("test_teardown")
    with agent._lock:
        agent.goals.clear()
        agent._active_goal_id = None
        agent._active_goal_threads.clear()
    while not q.empty():
        try:
            q.get_nowait()
        except Exception:
            break
    if ws_assistant and hasattr(ws_assistant, "executor") and ws_assistant.executor:
        if isinstance(ws_assistant.executor.speech, (Mock, MagicMock)):
            if isinstance(ws_assistant.executor.speech.listen_quick, (Mock, MagicMock)):
                ws_assistant.executor.speech.listen_quick.return_value = ""


def test_scenario_a_normal_send_direct_execution():
    """
    Scenario A: Normal WhatsApp send to a resolved contact executes directly without confirmation.
    Input: "Send Rahul a WhatsApp message saying I'll be home in 10 minutes."
    Expected:
    - no confirmation prompt
    - no WAITING_FOR_USER
    - no ConfirmationManager registration
    - WhatsApp capability executes directly
    - successful verified result -> goal COMPLETED
    """
    conf_mgr = get_confirmation_manager()
    agent = get_executive_agent()

    mock_speech = MagicMock()
    mock_speech.speak.side_effect = lambda text, ev=None: ev.set() if ev and hasattr(ev, "set") else None
    assistant = AssistantManager()
    assistant.speech = mock_speech
    assistant.executor.speech = mock_speech
    assistant.lifecycle.start()
    assistant._running = True

    # Seed Rahul contact in DB
    db = get_db()
    db.add("Rahul", "+919876543210")

    consumer_thread = threading.Thread(target=assistant._consumer_loop, daemon=True)
    consumer_thread.start()

    with patch("services.automation.whatsapp_automation.WhatsAppAutomation.send_message",
               return_value={"success": True, "verified": True, "verification": "Delivered message to Rahul", "failure_stage": None}) as mock_send, \
         patch("actions.app_actions.get_display_name", return_value="WhatsApp"):

        cmd = "Send Rahul a WhatsApp message saying I'll be home in 10 minutes."
        event = UserInputEvent(source="TEXT", text=cmd, activation="UI")
        get_input_queue().put(event)

        # Wait for goal execution to complete
        start = time.time()
        active_goal = None
        while time.time() - start < 10.0:
            active_goal = agent._get_active_goal() or (list(agent.goals.values())[0] if agent.goals else None)
            if active_goal:
                with active_goal.lock:
                    if active_goal.status in (GoalStatus.COMPLETED, GoalStatus.SUCCEEDED, "COMPLETED", "SUCCEEDED"):
                        break
            time.sleep(0.1)

        assert active_goal is not None, "Goal must have been created"
        with active_goal.lock:
            assert active_goal.status in (GoalStatus.COMPLETED, GoalStatus.SUCCEEDED, "COMPLETED", "SUCCEEDED"), f"Expected COMPLETED, got {active_goal.status}"
            assert active_goal.verified is True, "Goal must be verified"

        # Verify NO confirmation was ever registered in ConfirmationManager
        assert conf_mgr.has_pending() is False
        assert mock_send.called, "WhatsApp send_message must execute directly"

    assistant._running = False


def test_scenario_b_message_mom_normal_send():
    """
    Scenario B: Another normal send ("Message Mom that I'll call her later.")
    Expected:
    - no confirmation prompt
    - no WAITING_FOR_USER
    - executes directly
    """
    conf_mgr = get_confirmation_manager()
    agent = get_executive_agent()

    mock_speech = MagicMock()
    mock_speech.speak.side_effect = lambda text, ev=None: ev.set() if ev and hasattr(ev, "set") else None
    assistant = AssistantManager()
    assistant.speech = mock_speech
    assistant.executor.speech = mock_speech
    assistant.lifecycle.start()
    assistant._running = True

    db = get_db()
    if not db.find("Mom"):
        db.add("Mom", "+911234500001", ["Mummy", "Mother"])

    consumer_thread = threading.Thread(target=assistant._consumer_loop, daemon=True)
    consumer_thread.start()

    with patch("services.automation.whatsapp_automation.WhatsAppAutomation.send_message",
               return_value={"success": True, "verified": True, "verification": "Delivered message to Mom", "failure_stage": None}) as mock_send, \
         patch("actions.app_actions.get_display_name", return_value="WhatsApp"):

        cmd = "Message Mom that I'll call her later."
        event = UserInputEvent(source="TEXT", text=cmd, activation="UI")
        get_input_queue().put(event)

        start = time.time()
        active_goal = None
        while time.time() - start < 10.0:
            active_goal = agent._get_active_goal() or (list(agent.goals.values())[0] if agent.goals else None)
            if active_goal:
                with active_goal.lock:
                    if active_goal.status in (GoalStatus.COMPLETED, GoalStatus.SUCCEEDED, "COMPLETED", "SUCCEEDED"):
                        break
            time.sleep(0.1)

        assert active_goal is not None, "Goal must have been created"
        with active_goal.lock:
            assert active_goal.status in (GoalStatus.COMPLETED, GoalStatus.SUCCEEDED, "COMPLETED", "SUCCEEDED")
            assert active_goal.verified is True

        assert conf_mgr.has_pending() is False
        assert mock_send.called

    assistant._running = False


def test_scenario_c_ambiguous_contact_resolution():
    """
    Scenario C: Ambiguous contact ("Message Rahul saying I'm coming.")
    If multiple Rahul contacts exist:
    - return AMBIGUOUS_CONTACT
    - ask user to choose
    - do NOT send
    - do NOT randomly choose a contact
    - confirmation phrase "yes" should NOT resolve the ambiguity
    - user providing candidate name "Rahul Kumar" resolves ambiguity and executes
    """
    conf_mgr = get_confirmation_manager()
    agent = get_executive_agent()

    spoken = []
    def mock_speak(text, completed_event=None):
        spoken.append(text)
        if completed_event and hasattr(completed_event, "set"):
            completed_event.set()

    mock_speech = MagicMock()
    mock_speech.speak.side_effect = mock_speak

    assistant = AssistantManager()
    assistant.speech = mock_speech
    assistant.executor.speech = mock_speech
    assistant.lifecycle.start()
    assistant._running = True

    # Setup 2 Rahul contacts in DB
    db = get_db()
    # Remove single Rahul if present, add ambiguous pair
    db.delete("+919876543210")
    db.add("Rahul Kumar", "+919876543211")
    db.add("Rahul K", "+919876543212")

    consumer_thread = threading.Thread(target=assistant._consumer_loop, daemon=True)
    consumer_thread.start()

    try:
        def mock_send_impl(contact, msg, **kwargs):
            if contact == "Rahul":
                return (False, "I found multiple contacts for Rahul: Rahul Kumar, Rahul K. Which one would you like to message?", {
                    "error": "AMBIGUOUS_CONTACT",
                    "verification_status": "AMBIGUOUS",
                    "candidates": ["Rahul Kumar", "Rahul K"]
                })
            else:
                return (True, f"Delivered message to {contact}", {
                    "verified": True,
                    "verification_status": "MESSAGE_SEND_VERIFIED"
                })

        with patch("services.automation.whatsapp_automation.WhatsAppAutomation.send_message", side_effect=mock_send_impl) as mock_send, \
             patch("actions.app_actions.get_display_name", return_value="WhatsApp"):

            # 1. User says "Message Rahul saying I'm coming"
            cmd = "Message Rahul saying I'm coming"
            event1 = UserInputEvent(source="TEXT", text=cmd, activation="UI")
            get_input_queue().put(event1)

            # Wait for ambiguous contact detection
            start = time.time()
            goal = None
            while time.time() - start < 10.0:
                if agent.goals:
                    goal = list(agent.goals.values())[0]
                    with goal.lock:
                        if goal.status in (GoalStatus.WAITING_FOR_USER, "WAITING_FOR_USER") and goal.pending_question:
                            break
                time.sleep(0.1)

            assert goal is not None
            assert goal.status in (GoalStatus.WAITING_FOR_USER, "WAITING_FOR_USER")
            assert goal.pending_question is not None
            assert "multiple contacts for Rahul" in goal.pending_question
            assert "Rahul Kumar" in goal.pending_question
            assert "Rahul K" in goal.pending_question

            # ConfirmationManager must NOT have a pending confirmation registered
            assert conf_mgr.has_pending() is False
            # mock_send was called once to search contacts in WhatsApp UI, returning AMBIGUOUS_CONTACT
            assert mock_send.call_count == 1

            # 2. User says "yes" — must NOT resolve ambiguity or send message
            event_yes = UserInputEvent(source="TEXT", text="yes", activation="UI")
            get_input_queue().put(event_yes)
            time.sleep(1.0)

            assert goal.status in (GoalStatus.WAITING_FOR_USER, "WAITING_FOR_USER")
            assert mock_send.call_count == 1, "Saying 'yes' must NOT send to a random contact!"

            # 3. User says "Rahul Kumar" — resolves ambiguity
            event_answer = UserInputEvent(source="TEXT", text="Rahul Kumar", activation="UI")
            get_input_queue().put(event_answer)

            # Wait for resumption and send
            start = time.time()
            while time.time() - start < 10.0:
                with goal.lock:
                    if goal.status in (GoalStatus.COMPLETED, GoalStatus.SUCCEEDED, "COMPLETED", "SUCCEEDED"):
                        break
                time.sleep(0.1)

            with goal.lock:
                assert goal.status in (GoalStatus.COMPLETED, GoalStatus.SUCCEEDED, "COMPLETED", "SUCCEEDED")
                assert goal.verified is True
                assert mock_send.called, "After resolving contact, message must be sent"
    finally:
        # Restore default Rahul for other tests
        db.delete("+919876543211")
        db.delete("+919876543212")
        db.add("Rahul", "+919876543210", ["Rahul Bhai"])
        assistant._running = False


def test_scenario_d_bulk_send_requires_confirmation():
    """
    Scenario D: Bulk send ("Send this message to all my contacts.")
    Expected:
    - CONFIRMATION_REQUIRED
    - confirmation prompt
    - YES resumes same goal
    - NO cancels same goal
    - no duplicate "yes" goal
    - no LLM call for "yes"
    """
    conf_mgr = get_confirmation_manager()
    agent = get_executive_agent()

    spoken = []
    mock_speech = MagicMock()
    mock_speech.speak.side_effect = lambda text, ev=None: (spoken.append(text), ev.set() if ev and hasattr(ev, "set") else None)
    mock_speech.listen_quick.return_value = ""
    mock_speech.is_speaking_or_queued.return_value = False

    from services.assistant_manager import assistant as ws_assistant
    ws_assistant.speech = mock_speech
    ws_assistant.executor.speech = mock_speech
    assistant = ws_assistant
    assistant.lifecycle.start()
    assistant._running = True

    consumer_thread = threading.Thread(target=assistant._consumer_loop, daemon=True)
    consumer_thread.start()

    with patch("services.automation.whatsapp_automation.WhatsAppAutomation.send_message",
               return_value={"success": True, "verified": True, "verification": "Broadcast message delivered", "failure_stage": None}) as mock_send, \
         patch("actions.app_actions.get_display_name", return_value="WhatsApp"):

        cmd = "Send this message to all my contacts."
        event = UserInputEvent(source="TEXT", text=cmd, activation="UI")
        get_input_queue().put(event)

        # Wait for confirmation to be registered
        start = time.time()
        while time.time() - start < 20.0:
            if conf_mgr.has_pending():
                break
            time.sleep(0.1)

        assert conf_mgr.has_pending() is True, "Bulk send must require user confirmation!"
        pending = conf_mgr.get_pending()
        assert "all my contacts" in pending.prompt_text or "all" in pending.prompt_text
        assert not mock_send.called, "Must not send before confirmation!"

        # User confirms with "yes"
        event_yes = UserInputEvent(source="TEXT", text="yes", activation="UI")
        get_input_queue().put(event_yes)

        # Wait for completion
        start = time.time()
        goal = None
        while time.time() - start < 20.0:
            if agent.goals:
                goal = agent._get_active_goal() or list(agent.goals.values())[-1]
                with goal.lock:
                    if goal.status in (GoalStatus.COMPLETED, GoalStatus.SUCCEEDED, "COMPLETED", "SUCCEEDED"):
                        break
            time.sleep(0.1)

        assert goal is not None, "Goal must exist"
        with goal.lock:
            assert goal.status in (GoalStatus.COMPLETED, GoalStatus.SUCCEEDED, "COMPLETED", "SUCCEEDED")
            assert goal.verified is True
        assert mock_send.called

        # Verify no duplicate goal named "yes" was created
        assert "yes" not in [g.goal_text for g in agent.goals.values()]

    assistant._running = False


def test_scenario_e_unknown_recipient_requires_confirmation():
    """
    Scenario E: Unknown/new recipient
    If policy classifies the recipient as elevated risk:
    - CONFIRMATION_REQUIRED
    """
    pm = get_permission_manager()
    intent = IntentResult(
        action="whatsapp_send",
        parameters={"contact": "AliceUnknown12345", "message": "Hello Alice", "unknown_recipient": True}
    )
    res = pm.evaluate(intent)
    assert res.is_allowed is True
    assert res.risk == RiskLevel.CONFIRMATION_REQUIRED
    assert "unknown" in res.reason.lower() or "not in contacts" in res.reason.lower()


def test_scenario_f_destructive_operation_requires_confirmation():
    """
    Scenario F: Destructive WhatsApp operation
    If WhatsApp exposes destructive functionality:
    - CONFIRMATION_REQUIRED or DANGEROUS according to Permission Engine
    """
    pm = get_permission_manager()

    # Destructive action name
    intent1 = IntentResult(action="whatsapp_delete_chat", parameters={"contact": "Rahul"})
    res1 = pm.evaluate(intent1)
    assert res1.is_allowed is True
    assert res1.risk in (RiskLevel.CONFIRMATION_REQUIRED, RiskLevel.DANGEROUS)

    # Destructive flag in parameters
    intent2 = IntentResult(action="whatsapp_send", parameters={"contact": "Rahul", "message": "test", "destructive": True})
    res2 = pm.evaluate(intent2)
    assert res2.is_allowed is True
    assert res2.risk in (RiskLevel.CONFIRMATION_REQUIRED, RiskLevel.DANGEROUS)


def test_harshith_case_insensitive_and_whitespace_resolution():
    """
    Regression Test: Contact resolution for Harshith via WhatsAppContactResolver must work:
    - exact "harshith"
    - case-insensitive "Harshith", "HARSHITH"
    - whitespace normalized "  harshith  "
    - alias "Harshi"
    """
    from services.automation.whatsapp_contact_resolver import WhatsAppContactResolver, ContactIdentity, ResolutionStatus
    resolver = WhatsAppContactResolver()
    candidates = [ContactIdentity(display_name="Harshith")]
    for q in ("harshith", "Harshith", "HARSHITH", "  harshith  "):
        res = resolver.resolve(q, candidates)
        assert res.status == ResolutionStatus.RESOLVED, f"Failed for query '{q}'"
        assert res.selected_contact is not None
        assert res.selected_contact.display_name == "Harshith"


def test_harshith_direct_execution_no_confirmation():
    """
    Production Command: "send message to harshith that this is test message"
    Expected:
    - Fast-path -> resolve Harshith
    - recipient_type='NAME', phone=None
    - SAFE -> no ConfirmationManager registration
    - no WAITING_FOR_USER
    - WhatsApp execution with name Harshith
    - COMPLETED
    """
    conf_mgr = get_confirmation_manager()
    agent = get_executive_agent()

    mock_speech = MagicMock()
    mock_speech.speak.side_effect = lambda text, ev=None: ev.set() if ev and hasattr(ev, "set") else None
    assistant = AssistantManager()
    assistant.speech = mock_speech
    assistant.executor.speech = mock_speech
    assistant.lifecycle.start()
    assistant._running = True

    consumer_thread = threading.Thread(target=assistant._consumer_loop, daemon=True)
    consumer_thread.start()

    with patch("services.automation.whatsapp_automation.WhatsAppAutomation.send_message",
               return_value={"success": True, "verified": True, "verification": "Delivered message to Harshith", "failure_stage": None}) as mock_send, \
         patch("actions.app_actions.get_display_name", return_value="WhatsApp"):

        cmd = "send message to harshith that this is test message"
        event = UserInputEvent(source="TEXT", text=cmd, activation="UI")
        get_input_queue().put(event)

        start = time.time()
        active_goal = None
        while time.time() - start < 10.0:
            active_goal = agent._get_active_goal() or (list(agent.goals.values())[0] if agent.goals else None)
            if active_goal:
                with active_goal.lock:
                    if active_goal.status in (GoalStatus.COMPLETED, GoalStatus.SUCCEEDED, "COMPLETED", "SUCCEEDED"):
                        break
            time.sleep(0.1)

        assert active_goal is not None, "Goal must have been created"
        with active_goal.lock:
            assert active_goal.status in (GoalStatus.COMPLETED, GoalStatus.SUCCEEDED, "COMPLETED", "SUCCEEDED")
            assert active_goal.verified is True

        assert conf_mgr.has_pending() is False, "Must NOT require confirmation for resolved Harshith"
        assert mock_send.called, "WhatsApp send_message must execute directly"
        args, kwargs = mock_send.call_args
        assert kwargs.get("requested_phone") is None, f"Expected phone=None for name-based recipient, got {kwargs}"
        assert kwargs.get("recipient_type") == "NAME", f"Expected recipient_type='NAME', got {kwargs}"

    assistant._running = False


def test_unknown_contact_never_executes_and_no_confirmation():
    """
    Unknown contact must:
    - Never prompt user for confirmation
    - Invoke native WhatsApp search
    - Return structured UNKNOWN_CONTACT result
    - Transition goal to FAILED
    """
    conf_mgr = get_confirmation_manager()
    agent = get_executive_agent()

    spoken = []
    def record_speech(text, ev=None):
        spoken.append(text)
        if ev and hasattr(ev, "set"):
            ev.set()

    mock_speech = MagicMock()
    mock_speech.speak.side_effect = record_speech
    assistant = AssistantManager()
    assistant.speech = mock_speech
    assistant.executor.speech = mock_speech
    assistant.lifecycle.start()
    assistant._running = True

    from services.assistant_manager import assistant as ws_assistant
    old_ws_speech = ws_assistant.speech
    ws_assistant.speech = mock_speech
    ws_assistant.executor.speech = mock_speech

    consumer_thread = threading.Thread(target=assistant._consumer_loop, daemon=True)
    consumer_thread.start()

    with patch("services.automation.whatsapp_automation.WhatsAppAutomation.send_message",
               return_value=(False, "Recipient 'totally_unknown_person_999' not found in WhatsApp search results.", {"error": "UNKNOWN_CONTACT", "verification_status": "NOT_FOUND", "status_string": "UNKNOWN_CONTACT"})) as mock_send, \
         patch("actions.app_actions.get_display_name", return_value="WhatsApp"), \
         patch("speech.speak.speak", side_effect=record_speech):

        cmd = "send message to totally_unknown_person_999 that hello"
        event = UserInputEvent(source="TEXT", text=cmd, activation="UI")
        get_input_queue().put(event)

        start = time.time()
        active_goal = None
        while time.time() - start < 10.0:
            if agent.goals:
                active_goal = list(agent.goals.values())[0]
                with active_goal.lock:
                    if active_goal.status in (GoalStatus.FAILED, "FAILED"):
                        break
            time.sleep(0.1)

        assert active_goal is not None
        with active_goal.lock:
            assert active_goal.status in (GoalStatus.FAILED, "FAILED")
            assert any(
                isinstance(r, dict) and (r.get("error_type") == "UNKNOWN_CONTACT" or r.get("status_string") == "UNKNOWN_CONTACT")
                or (isinstance(r, dict) and "totally_unknown_person_999" in str(r))
                for r in active_goal.execution_results
            )

        # Must NOT prompt for confirmation
        assert conf_mgr.has_pending() is False
        # WhatsApp native search was attempted
        assert mock_send.called is True
        # User informed via speech
        assert any("couldn't find" in str(s).lower() or "not in contacts" in str(s).lower() or "unknown contact" in str(s).lower() or "not found" in str(s).lower() or "failed" in str(s).lower() for s in spoken)

    assistant._running = False
    ws_assistant.speech = old_ws_speech


def test_whatsapp_capability_allows_phone_none_for_name_recipient():
    """
    P0.2: WhatsAppCapability must allow phone=None for name-based recipients
    and delegate directly to WhatsApp Desktop UI Automation.
    """
    from automation.whatsapp_capability import WhatsAppCapability
    from automation.desktop_automation_router import AutomationAction, AutomationContext

    cap = WhatsAppCapability()
    action = AutomationAction(
        action_type="whatsapp_send",
        target="Harshith",
        text="test",
        metadata={"contact": "Harshith", "message": "test", "phone": None, "recipient_type": "NAME"}
    )
    with patch("services.automation.whatsapp_automation.WhatsAppAutomation.send_message",
               return_value=(True, "Message sent to Harshith", {"verified": True, "verification_status": "MESSAGE_SEND_VERIFIED"})):
        result = cap.execute(action, AutomationContext())
        assert result.status == "SUCCESS"
        assert result.verified is True
        assert result.verification_status == "MESSAGE_SEND_VERIFIED"


def test_whatsapp_automation_runs_ui_search_when_phone_none():
    """
    P0.2: WhatsAppAutomation.send_message with root_control=None and phone=None
    must focus WhatsApp window and perform UI search for name-based recipient.
    """
    from services.automation.whatsapp_automation import WhatsAppAutomation

    auto = WhatsAppAutomation(root_control=None)
    with patch.object(auto, "focus_whatsapp_window", return_value=(False, None)) as mock_focus:
        ok, reason, meta = auto.send_message("Harshith", "test", requested_phone=None, recipient_type="NAME")
        assert ok is False
        assert mock_focus.called, "Must attempt to focus WhatsApp window for native UI search when phone is None"


def test_sensitive_content_requires_confirmation():
    """
    Sensitive WhatsApp content (e.g. otp, password, bank account)
    must trigger CONFIRMATION_REQUIRED even for resolved contact.
    """
    pm = get_permission_manager()
    intent = IntentResult(
        action="whatsapp_send",
        parameters={"contact": "Harshith", "phone": "+911234500009", "_resolved": True, "message": "Here is your OTP 123456"}
    )
    res = pm.evaluate(intent)
    assert res.is_allowed is True
    assert res.risk == RiskLevel.CONFIRMATION_REQUIRED
    assert "sensitive" in res.reason.lower() or "high-impact" in res.reason.lower()

