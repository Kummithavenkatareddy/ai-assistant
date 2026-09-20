"""
Unit & Integration tests for BUDDY P0.2:
A. exact contact match
B. emoji contact: "Lingesaaa 🏋️" → "lingesaaa"
C. fuzzy: "Lingesa" → "Lingesaaa 🏋️"
D. ambiguous fuzzy candidates
E. initial empty search results followed by candidate
F. delayed search result
G. stable result detection
H. search timeout
I. active chat header mismatch
J. active chat header match
K. message content preservation
L. low-confidence Whisper rejection
M. valid voice transcript → structured WhatsApp action
N. AssistantManager consumer loop starts successfully
O. InputQueue event is consumed after startup
P. terminal_ui cancel_active_goal does not raise NameError
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from services.automation.whatsapp_contact_resolver import (
    WhatsAppContactResolver,
    ContactIdentity,
    ResolutionStatus,
    normalize_name,
)
from services.automation.whatsapp_automation import (
    WhatsAppAutomation,
    WhatsAppContactResolutionSession,
    ContactResolutionSessionState,
    MockUIControl,
    WhatsAppState,
)
from whatsapp.message_formatter import MessageFormatter
from whatsapp.whatsapp_intent_parser import parse_whatsapp_intent
from speech.transcript_quality_gate import TranscriptQualityGate
from speech.input_event import UserInputEvent, get_input_queue
from services.assistant_manager import AssistantManager


# ==============================================================================
# Test A: Exact contact match
# ==============================================================================
def test_a_exact_contact_match():
    resolver = WhatsAppContactResolver()
    candidates = [
        ContactIdentity(display_name="Harshith", phone_number="+919876543211"),
        ContactIdentity(display_name="Suhas", phone_number="+919876543212"),
    ]
    res = resolver.resolve("Harshith", candidates)
    assert res.status == ResolutionStatus.EXACT
    assert res.selected_contact is not None
    assert res.selected_contact.display_name == "Harshith"
    assert res.selected_contact.phone_number == "919876543211"


# ==============================================================================
# Test B: Emoji contact: "Lingesaaa 🏋️" → "lingesaaa"
# ==============================================================================
def test_b_emoji_contact_normalization():
    raw_display = "Lingesaaa 🏋️"
    normalized = normalize_name(raw_display)
    assert normalized == "lingesaaa"

    cand = ContactIdentity(display_name=raw_display)
    assert cand.normalized_name == "lingesaaa"
    assert cand.display_name == "Lingesaaa 🏋️"


# ==============================================================================
# Test C: Fuzzy: "Lingesa" → "Lingesaaa 🏋️"
# ==============================================================================
def test_c_fuzzy_match_lingesa_to_lingesaaa():
    resolver = WhatsAppContactResolver()
    candidates = [ContactIdentity(display_name="Lingesaaa 🏋️")]
    res = resolver.resolve("Lingesa", candidates)

    assert res.status in (ResolutionStatus.FUZZY_MATCH, ResolutionStatus.RESOLVED)
    assert res.selected_contact is not None
    assert res.selected_contact.display_name == "Lingesaaa 🏋️"
    assert res.selected_contact.normalized_name == "lingesaaa"


# ==============================================================================
# Test D: Ambiguous fuzzy candidates
# ==============================================================================
def test_d_ambiguous_fuzzy_candidates():
    resolver = WhatsAppContactResolver()
    candidates = [
        ContactIdentity(display_name="Rahul Sharma"),
        ContactIdentity(display_name="Rahul Verma"),
    ]
    res = resolver.resolve("Rahul", candidates)
    assert res.status == ResolutionStatus.AMBIGUOUS
    assert res.selected_contact is None
    assert len(res.alternatives) >= 2


# ==============================================================================
# Test E: Initial empty search results followed by candidate
# ==============================================================================
def test_e_initial_empty_search_results_followed_by_candidate():
    automation = WhatsAppAutomation()
    poll_step = 0

    def mock_discover(hwnd_or_root, query):
        nonlocal poll_step
        poll_step += 1
        if poll_step == 1:
            # First poll: empty results (UI still loading)
            return [], {}
        # Second poll: results arrived
        cand = ContactIdentity(display_name="Lingesaaa 🏋️")
        return [cand], {cand.display_name: MagicMock()}

    automation._discover_candidates_mock = mock_discover

    session = WhatsAppContactResolutionSession(
        automation=automation,
        hwnd_or_root=MagicMock(),
        is_mock=True,
        debounce_sec=0.01,
        poll_interval_sec=0.01,
        max_timeout_sec=1.0,
    )

    state, resolution, cand_map = session.execute_search_session("Lingesa")
    assert state == ContactResolutionSessionState.RESOLVED
    assert resolution is not None
    assert resolution.selected_contact.display_name == "Lingesaaa 🏋️"
    assert session.poll_count >= 2


# ==============================================================================
# Test F: Delayed search result
# ==============================================================================
def test_f_delayed_search_result():
    automation = WhatsAppAutomation()
    poll_step = 0

    def mock_discover(hwnd_or_root, query):
        nonlocal poll_step
        poll_step += 1
        if poll_step < 3:
            return [], {}
        cand = ContactIdentity(display_name="Suhas")
        return [cand], {cand.display_name: MagicMock()}

    automation._discover_candidates_mock = mock_discover

    session = WhatsAppContactResolutionSession(
        automation=automation,
        hwnd_or_root=MagicMock(),
        is_mock=True,
        debounce_sec=0.01,
        poll_interval_sec=0.01,
        max_timeout_sec=1.0,
    )

    state, resolution, _ = session.execute_search_session("Suhas")
    assert state == ContactResolutionSessionState.RESOLVED
    assert resolution.selected_contact.display_name == "Suhas"
    assert session.poll_count >= 3


# ==============================================================================
# Test G: Stable result detection
# ==============================================================================
def test_g_stable_result_detection():
    automation = WhatsAppAutomation()
    cand = ContactIdentity(display_name="Lingesaaa 🏋️")

    def mock_discover(hwnd_or_root, query):
        return [cand], {cand.display_name: MagicMock()}

    automation._discover_candidates_mock = mock_discover

    session = WhatsAppContactResolutionSession(
        automation=automation,
        hwnd_or_root=MagicMock(),
        is_mock=True,
        debounce_sec=0.01,
        poll_interval_sec=0.01,
        max_timeout_sec=1.0,
    )

    state, resolution, _ = session.execute_search_session("Lingesa")
    assert state == ContactResolutionSessionState.RESOLVED
    assert len(session.snapshots) >= 1
    assert "Lingesaaa 🏋️" in session.snapshots[0]


# ==============================================================================
# Test H: Search timeout
# ==============================================================================
def test_h_search_timeout():
    automation = WhatsAppAutomation()
    automation._discover_candidates_mock = lambda hwnd_or_root, query: ([], {})

    session = WhatsAppContactResolutionSession(
        automation=automation,
        hwnd_or_root=MagicMock(),
        is_mock=True,
        debounce_sec=0.01,
        poll_interval_sec=0.01,
        max_timeout_sec=0.1,
    )

    state, resolution, _ = session.execute_search_session("UnknownPerson999")
    assert state in (ContactResolutionSessionState.TIMEOUT, ContactResolutionSessionState.NOT_FOUND)
    assert resolution is None or resolution.selected_contact is None


# ==============================================================================
# Test I: Active chat header mismatch
# ==============================================================================
def test_i_active_chat_header_mismatch():
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand = MockUIControl(name="Harshith", control_type="ListItemControl")
    # Wrong header (another chat was currently open)
    header = MockUIControl(name="Random Person", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, MockUIControl(name="search_list", control_type="ListControl", children=[cand]), header, composer, send_btn]
    )

    automation = WhatsAppAutomation(root_control=root)
    ok, reason, meta = automation.send_message("Harshith", "Hello", recipient_type="NAME")

    assert ok is False
    assert meta["verification_status"] == "CHAT_NOT_VERIFIED"
    assert meta["error"] == "CHAT_HEADER_MISMATCH"
    assert composer.typed_text == ""
    assert send_btn.invoked is False


# ==============================================================================
# Test J: Active chat header match
# ==============================================================================
def test_j_active_chat_header_match():
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand = MockUIControl(
        name="Lingesaaa 🏋️",
        control_type="ListItemControl",
        phone_verified=True,
        phone_source="WHATSAPP_VERIFIED"
    )
    header = MockUIControl(name="Lingesaaa 🏋️", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")
    sent_msg = MockUIControl(name="I'll reach home in 10 minutes", control_type="TextControl")
    msg_list = MockUIControl(name="msg_list", control_type="ListControl", children=[sent_msg])

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, MockUIControl(name="search_list", control_type="ListControl", children=[cand]), header, composer, send_btn, msg_list]
    )

    automation = WhatsAppAutomation(root_control=root)
    ok, reason, meta = automation.send_message("Lingesa", "I'll reach home in 10 minutes", recipient_type="NAME")

    assert ok is True
    assert meta["verified"] is True
    assert meta["verification_status"] == "MESSAGE_SEND_VERIFIED"
    assert meta["contact"] == "Lingesaaa 🏋️"
    assert composer.typed_text == "I'll reach home in 10 minutes"
    assert send_btn.invoked is True


# ==============================================================================
# Test K: Message content preservation
# ==============================================================================
def test_k_message_content_preservation():
    raw_prompt = "Send Lingesa a message saying I'll reach home in 10 minutes"
    parsed = MessageFormatter.parse_and_format(raw_prompt)

    assert parsed is not None
    assert parsed["contact"] == "Lingesa"
    # Content must NOT be creatively rewritten (e.g. into "I'll be home shortly")
    assert parsed["message"] == "I'll reach home in 10 minutes."
    assert "10 minutes" in parsed["message"]
    assert "reach home" in parsed["message"]


# ==============================================================================
# Test L: Low-confidence Whisper rejection
# ==============================================================================
def test_l_low_confidence_whisper_rejection():
    gate = TranscriptQualityGate()

    # Known hallucinations / low-confidence utterances
    assert gate.is_rejected("I always love you.") is True
    assert gate.is_rejected("I'm going to push this.") is True
    assert gate.is_rejected("I'm not sure if that's it.") is True
    assert gate.is_rejected("Thank you for watching") is True
    assert gate.is_rejected("") is True

    # High no-speech prob
    assert gate.is_rejected("Hello there", no_speech_prob=0.85) is True

    # Valid utterance
    assert gate.is_rejected("Send Lingesa a message saying I'll reach home in 10 minutes", confidence=0.9) is False


# ==============================================================================
# Test M: Valid voice transcript → structured WhatsApp action
# ==============================================================================
def test_m_valid_voice_transcript_to_structured_action():
    transcript = "Send Lingesa a message saying I'll reach home in 10 minutes"

    # Pass through Quality Gate
    gate = TranscriptQualityGate()
    assert gate.is_rejected(transcript, confidence=0.92) is False

    # Intent parse
    intent = parse_whatsapp_intent(transcript)
    assert intent is not None
    assert intent.get("action") == "whatsapp_send"
    assert intent.get("contact") == "Lingesa"
    assert "reach home in 10 minutes" in intent.get("message", "")

    # Structure check
    formatted = MessageFormatter.parse_and_format(transcript)
    action_payload = {
        "action": "whatsapp_send",
        "contact": formatted["contact"],
        "message": formatted["message"],
    }
    assert action_payload["action"] == "whatsapp_send"
    assert action_payload["contact"] == "Lingesa"
    assert action_payload["message"] == "I'll reach home in 10 minutes."



# ==============================================================================
# Test N: AssistantManager consumer loop starts successfully
# ==============================================================================
def test_n_assistant_manager_consumer_loop_starts():
    mgr = AssistantManager()
    with patch.object(mgr.wake_word, "start", return_value=False), \
         patch("core.local_model_engine.get_local_model_engine"):
        mgr.start()
        try:
            assert hasattr(mgr, "_consumer_loop")
            assert mgr.consumer_thread is not None
            assert mgr.consumer_thread.is_alive()
        finally:
            mgr.stop()


# ==============================================================================
# Test O: InputQueue event is consumed after startup
# ==============================================================================
def test_o_input_queue_event_consumed_after_startup():
    mgr = AssistantManager()
    consumed_events = []

    def mock_process_text(text):
        consumed_events.append(text)

    mgr.process_text_pipeline = mock_process_text

    with patch.object(mgr.wake_word, "start", return_value=False), \
         patch("core.local_model_engine.get_local_model_engine"):
        mgr.start()
        try:
            q = get_input_queue()
            q.clear()
            event = UserInputEvent(
                source="TEXT",
                text="Send Lingesa a message saying I'll reach home in 10 minutes",
                confidence=1.0
            )
            q.put(event)

            deadline = time.time() + 2.0
            while time.time() < deadline and not consumed_events:
                time.sleep(0.05)

            assert len(consumed_events) == 1
            assert "Send Lingesa a message" in consumed_events[0]
            assert q.empty()
        finally:
            mgr.stop()


# ==============================================================================
# Test P: terminal_ui cancel_active_goal does not raise NameError
# ==============================================================================
def test_p_terminal_ui_cancel_active_goal_no_name_error():
    pytest.importorskip("PySide6")
    from ui.terminal_ui import BuddyTerminalWindow

    with patch("PySide6.QtWidgets.QMainWindow.__init__", return_value=None), \
         patch("core.executive_agent.get_executive_agent") as mock_get_agent:
        window = BuddyTerminalWindow.__new__(BuddyTerminalWindow)
        window.assistant = MagicMock()
        mock_agent = MagicMock()
        mock_get_agent.return_value = mock_agent

        # Calling cancel_active_goal should execute without raising NameError ('logger' is defined)
        window.cancel_active_goal()
        mock_agent.cancel_goal.assert_called_once()


# ==============================================================================
# Test Q: Fuzzy name finds correct display name but cached phone is wrong.
# Expected: candidate found = true, name match = true, phone identity verified = false, SEND = false
# ==============================================================================
def test_q_fuzzy_candidate_with_unverified_cached_phone():
    search_box = MockUIControl(name="Search", control_type="EditControl")
    # WhatsApp returns display name "Lingesaaa 🏋️", but does not verify phone
    cand = MockUIControl(
        name="Lingesaaa 🏋️",
        control_type="ListItemControl",
        phone_verified=False,
        phone_source="LOCAL_CACHE"
    )
    header = MockUIControl(name="Lingesaaa 🏋️", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, MockUIControl(name="search_list", control_type="ListControl", children=[cand]), header, composer, send_btn]
    )

    automation = WhatsAppAutomation(root_control=root)
    # Stale/unverified cached phone from contacts.db
    ok, reason, meta = automation.send_message(
        contact_name="Lingesa",
        message="I'll reach home in 10 minutes",
        recipient_type="NAME",
        cached_phone="+919876543219",
        phone_source="LOCAL_CACHE",
        phone_verified=False
    )

    assert ok is False
    assert meta["contact"] == "Lingesaaa 🏋️"
    assert meta["error"] == "CONTACT_IDENTITY_UNVERIFIED"
    assert meta["verification_status"] == "IDENTITY_UNVERIFIED"
    assert "couldn't verify the contact identity" in reason
    assert composer.typed_text == ""
    assert send_btn.invoked is False


# ==============================================================================
# Test R: Correct WhatsApp display name, local cache contains wrong number.
# Expected: CONTACT_CACHE_MISMATCH, no automation send.
# ==============================================================================
def test_r_contact_cache_mismatch():
    search_box = MockUIControl(name="Search", control_type="EditControl")
    # WhatsApp UI verifies the contact has phone +919999999999
    cand = MockUIControl(
        name="Lingesaaa 🏋️",
        control_type="ListItemControl",
        phone_number="+919999999999",
        phone_verified=True,
        phone_source="WHATSAPP_VERIFIED"
    )
    header = MockUIControl(name="Lingesaaa 🏋️", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, MockUIControl(name="search_list", control_type="ListControl", children=[cand]), header, composer, send_btn]
    )

    automation = WhatsAppAutomation(root_control=root)
    # Local cache has +919876543219 which mismatches WhatsApp's +919999999999
    ok, reason, meta = automation.send_message(
        contact_name="Lingesa",
        message="I'll reach home in 10 minutes",
        recipient_type="NAME",
        cached_phone="+919876543219",
        phone_source="LOCAL_CACHE",
        phone_verified=False
    )

    assert ok is False
    assert meta["error"] == "CONTACT_CACHE_MISMATCH"
    assert meta["verification_status"] == "CONTACT_CACHE_MISMATCH"
    assert "CONTACT_CACHE_MISMATCH" in reason
    assert composer.typed_text == ""
    assert send_btn.invoked is False


# ==============================================================================
# Test S: Correct display name, phone unavailable.
# Expected: IDENTITY_UNVERIFIED, no send.
# ==============================================================================
def test_s_correct_display_name_phone_unavailable():
    search_box = MockUIControl(name="Search", control_type="EditControl")
    # Candidate exists in WhatsApp, but phone is unavailable/unknown
    cand = MockUIControl(
        name="Lingesaaa 🏋️",
        control_type="ListItemControl",
        phone_number=None,
        phone_verified=False,
        phone_source="UNKNOWN"
    )
    header = MockUIControl(name="Lingesaaa 🏋️", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, MockUIControl(name="search_list", control_type="ListControl", children=[cand]), header, composer, send_btn]
    )

    automation = WhatsAppAutomation(root_control=root)
    ok, reason, meta = automation.send_message(
        contact_name="Lingesaaa 🏋️",
        message="I'll reach home in 10 minutes",
        recipient_type="NAME"
    )

    assert ok is False
    assert meta["error"] == "CONTACT_IDENTITY_UNVERIFIED"
    assert meta["verification_status"] == "IDENTITY_UNVERIFIED"
    assert "couldn't verify the contact identity" in reason
    assert composer.typed_text == ""
    assert send_btn.invoked is False


# ==============================================================================
# Test T: Correct display name, verified WhatsApp identity.
# Expected: send allowed.
# ==============================================================================
def test_t_correct_display_name_verified_whatsapp_identity():
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand = MockUIControl(
        name="Lingesaaa 🏋️",
        control_type="ListItemControl",
        phone_number="+919876543210",
        phone_verified=True,
        phone_source="WHATSAPP_VERIFIED"
    )
    header = MockUIControl(name="Lingesaaa 🏋️", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")
    sent_msg = MockUIControl(name="I'll reach home in 10 minutes", control_type="TextControl")
    msg_list = MockUIControl(name="msg_list", control_type="ListControl", children=[sent_msg])

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, MockUIControl(name="search_list", control_type="ListControl", children=[cand]), header, composer, send_btn, msg_list]
    )

    automation = WhatsAppAutomation(root_control=root)
    ok, reason, meta = automation.send_message(
        contact_name="Lingesa",
        message="I'll reach home in 10 minutes",
        recipient_type="NAME"
    )

    assert ok is True
    assert meta["verified"] is True
    assert meta["verification_status"] == "MESSAGE_SEND_VERIFIED"
    assert meta["contact"] == "Lingesaaa 🏋️"
    assert composer.typed_text == "I'll reach home in 10 minutes"
    assert send_btn.invoked is True


# ==============================================================================
# Test U: Two local contacts with same display name.
# Expected: AMBIGUOUS, no send.
# ==============================================================================
def test_u_same_name_contact_protection():
    from whatsapp.contacts import ContactsDatabase, Contact

    db = ContactsDatabase(db_path=":memory:")
    # Insert two contacts with identical name but different phones
    db.add_contact(Contact(name="Rahul", phone="+919876543201", phone_verified=True, source="whatsapp_verified"))
    db.add_contact(Contact(name="Rahul", phone="+919876543202", phone_verified=True, source="whatsapp_verified"))

    status, resolved, candidates = db.resolve_contact("Rahul")
    assert status == "AMBIGUOUS_CONTACT"
    assert resolved is None
    assert len(candidates) >= 2


# ==============================================================================
# Test V: Demo/test phone exists in contacts.db.
# Expected: must never be used for production send.
# ==============================================================================
def test_v_demo_phone_never_used_for_production_send():
    from whatsapp.contacts import ContactsDatabase, Contact
    from automation.whatsapp_capability import WhatsAppCapability
    from automation.desktop_automation_router import AutomationAction, AutomationContext

    db = ContactsDatabase(db_path=":memory:")
    # Demo contact seeded with unverified demo phone
    db.add_contact(Contact(
        name="Lingesaaa 🏋️",
        phone="+919876543219",
        aliases=["Lingesa"],
        phone_verified=False,
        source="demo"
    ))

    cap = WhatsAppCapability()
    action = AutomationAction(
        action_type="whatsapp_send",
        target="Lingesa",
        text="I'll reach home in 10 minutes",
        metadata={"recipient_type": "NAME"}
    )
    context = AutomationContext()

    with patch("whatsapp.contacts.get_db", return_value=db), \
         patch("services.automation.whatsapp_automation.WhatsAppAutomation.send_message") as mock_send:
        mock_send.return_value = (False, "Identity unverified", {"error": "CONTACT_IDENTITY_UNVERIFIED"})
        
        cap.execute(action, context)

        # WhatsAppCapability must NOT pass the unverified demo number as phone / requested_phone
        mock_send.assert_called_once()
        _, kwargs = mock_send.call_args
        assert kwargs.get("requested_phone") is None
        assert kwargs.get("phone_verified") is False
        assert kwargs.get("phone_source") == "demo"


# ==============================================================================
# Test W: Fuzzy candidate + stale cache.
# Expected: fuzzy matching may identify candidate but cannot authorize sending.
# ==============================================================================
def test_w_fuzzy_candidate_stale_cache_cannot_authorize_send():
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand = MockUIControl(name="Lingesaaa 🏋️", control_type="ListItemControl", phone_verified=False, phone_source="LOCAL_CACHE")
    header = MockUIControl(name="Lingesaaa 🏋️", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, MockUIControl(name="search_list", control_type="ListControl", children=[cand]), header, composer, send_btn]
    )

    automation = WhatsAppAutomation(root_control=root)
    ok, reason, meta = automation.send_message(
        contact_name="Lingesa",
        message="I'll reach home in 10 minutes",
        recipient_type="NAME",
        cached_phone="+919876543219",
        phone_source="LOCAL_CACHE",
        phone_verified=False
    )

    assert ok is False
    assert meta["error"] == "CONTACT_IDENTITY_UNVERIFIED"
    assert send_btn.invoked is False


# ==============================================================================
# Test X: User explicitly provides a phone number.
# Expected: phone_source=USER_PROVIDED, follow existing confirmation/security policy.
# ==============================================================================
def test_x_user_explicitly_provides_phone_number():
    with patch("services.automation.whatsapp_automation.WhatsAppAutomation._send_via_deeplink") as mock_deep:
        mock_deep.return_value = MagicMock(
            success=True,
            verification_status="MESSAGE_SEND_VERIFIED",
            verification_reason="Sent via deep-link",
            to_dict=lambda: {"success": True, "verified": True}
        )

        automation = WhatsAppAutomation()
        ok, reason, meta = automation.send_message(
            contact_name="+919876543210",
            message="I'll reach home in 10 minutes",
            recipient_type="PHONE_NUMBER",
            phone_source="USER_PROVIDED",
            phone_verified=True
        )

        assert ok is True
        mock_deep.assert_called_once_with("+919876543210", "+919876543210", "I'll reach home in 10 minutes")
