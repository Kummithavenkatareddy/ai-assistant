"""
Tests covering BUDDY P0.2 Critical Input Pipeline & Contact Resolution Hardening:
A. input consumer starts successfully
B. input event is consumed
C. AssistantManager receives the event
D. Lingesa resolves to unique: Lingesaaa 🏋️
E. emoji does not break contact matching
F. multiple fuzzy candidates return AMBIGUOUS_CONTACT
G. unknown contact returns UNKNOWN_CONTACT
H. unresolved contact never starts WhatsApp automation
I. message formatting ("send Harshith a message saying I'll reach home in 10 minutes")
J. malformed STT message does not invent content
K. cancel_active_goal() does not raise NameError
L. duplicate input consumer is prevented
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from speech.input_event import UserInputEvent, get_input_queue
from services.assistant_manager import AssistantManager
from whatsapp.contact_index import ContactIndex, get_contact_index
from whatsapp.contacts import get_db
from whatsapp.message_formatter import MessageFormatter
from automation.whatsapp_capability import WhatsAppCapability
from automation.desktop_automation_router import ExecutionCoordinator, AutomationAction


# ==============================================================================
# Test A: Input consumer starts successfully
# ==============================================================================
def test_a_input_consumer_starts_successfully():
    assistant = AssistantManager()
    with patch.object(assistant.wake_word, "start", return_value=False), \
         patch("core.local_model_engine.get_local_model_engine"):
        assistant.start()
        try:
            assert assistant.consumer_thread is not None
            assert assistant.consumer_thread.is_alive()
            assert hasattr(assistant, "_consumer_loop")
        finally:
            assistant.stop()


# ==============================================================================
# Test B & C: Input event is consumed and AssistantManager receives the event
# ==============================================================================
def test_b_and_c_input_event_consumed_and_received():
    assistant = AssistantManager()
    received_texts = []
    
    def fake_process_pipeline(text):
        received_texts.append(text)

    assistant.process_text_pipeline = fake_process_pipeline

    with patch.object(assistant.wake_word, "start", return_value=False), \
         patch("core.local_model_engine.get_local_model_engine"):
        assistant.start()
        try:
            q = get_input_queue()
            q.clear()
            event = UserInputEvent(source="TEXT", text="test consumption pipeline", confidence=1.0)
            q.put(event)

            # Wait for consumer thread to pop and process
            deadline = time.time() + 2.0
            while time.time() < deadline and not received_texts:
                time.sleep(0.05)

            assert "test consumption pipeline" in received_texts
            assert q.empty()
        finally:
            assistant.stop()


# ==============================================================================
# Test D: Lingesa resolves to unique: Lingesaaa 🏋️
# ==============================================================================
def test_d_lingesa_resolves_to_unique_lingesaaa():
    idx = ContactIndex()
    idx.add("Lingesaaa 🏋️", phone="+919876543219", aliases=["Lingesa", "Lingesh"])

    status, resolved, candidates = idx.resolve("Lingesa")
    assert status == "RESOLVED"
    assert resolved is not None
    assert resolved.display_name == "Lingesaaa 🏋️"
    assert resolved.phone == "+919876543219"


# ==============================================================================
# Test E: Emoji does not break contact matching
# ==============================================================================
def test_e_emoji_does_not_break_matching():
    idx = ContactIndex()
    idx.add("🔥 Alex Champion 🏆", phone="+919123456789")

    status, resolved, _ = idx.resolve("Alex Champion")
    assert status == "RESOLVED"
    assert resolved is not None
    assert resolved.display_name == "🔥 Alex Champion 🏆"
    assert resolved.phone == "+919123456789"


# ==============================================================================
# Test F: Multiple fuzzy candidates return AMBIGUOUS_CONTACT
# ==============================================================================
def test_f_multiple_fuzzy_candidates_return_ambiguous():
    idx = ContactIndex()
    idx.add("Rahul Sharma", phone="+919876500001")
    idx.add("Rahul Verma", phone="+919876500002")

    status, resolved, candidates = idx.resolve("Rahul")
    assert status == "AMBIGUOUS_CONTACT"
    assert resolved is None
    assert len(candidates) >= 2


# ==============================================================================
# Test G: Unknown contact returns UNKNOWN_CONTACT
# ==============================================================================
def test_g_unknown_contact_returns_unknown():
    idx = ContactIndex()
    idx.add("Harshith", phone="+919876543211")

    status, resolved, candidates = idx.resolve("CompletelyUnknownGhostPerson999")
    assert status == "UNKNOWN_CONTACT"
    assert resolved is None


# ==============================================================================
# Test H: Unresolved contact never starts WhatsApp automation
# ==============================================================================
def test_h_unresolved_contact_never_starts_whatsapp_automation():
    cap = WhatsAppCapability()
    action = AutomationAction(
        action_type="whatsapp_send",
        target="NonExistentContact9999",
        text="Hello"
    )

    with patch("services.automation.whatsapp_automation.WhatsAppAutomation.send_message") as mock_send:
        res = cap.execute(action, None)
        mock_send.assert_not_called()
        assert res.success is False
        assert "UNKNOWN_CONTACT" in res.data.get("status_code", "") or "UNKNOWN_CONTACT" in res.error_type


# ==============================================================================
# Test I: Message formatting ("send Harshith a message saying I'll reach home in 10 minutes")
# ==============================================================================
def test_i_message_formatting():
    raw = "send Harshith a message saying I'll reach home in 10 minutes"
    res = MessageFormatter.parse_and_format(raw)

    assert res is not None
    assert res["contact"] == "Harshith"
    assert res["message"] == "I'll reach home in 10 minutes."


# ==============================================================================
# Test J: Malformed STT message does not invent content
# ==============================================================================
def test_j_stt_cleanup_preserves_meaning_without_hallucination():
    spoken = "that i'll be there in five minutes"
    formatted = MessageFormatter.format_message(spoken)

    assert formatted == "I'll be there in 5 minutes."
    assert "Harshith" not in formatted
    assert "tomorrow" not in formatted


# ==============================================================================
# Test K: cancel_active_goal() does not raise NameError
# ==============================================================================
def test_k_cancel_active_goal_no_name_error():
    from ui.terminal_ui import BuddyTerminalWindow
    # Instantiate window or test cancel_active_goal directly
    mock_mgr = MagicMock()
    
    with patch("PySide6.QtWidgets.QMainWindow.__init__", return_value=None), \
         patch("core.executive_agent.get_executive_agent") as mock_get_agent:
        window = BuddyTerminalWindow.__new__(BuddyTerminalWindow)
        window.assistant = mock_mgr
        mock_agent = MagicMock()
        mock_get_agent.return_value = mock_agent

        # Calling cancel_active_goal should log and invoke get_executive_agent().cancel_goal() without NameError
        window.cancel_active_goal()
        mock_agent.cancel_goal.assert_called_once()


# ==============================================================================
# Test L: Duplicate input consumer is prevented
# ==============================================================================
def test_l_duplicate_input_consumer_prevented():
    assistant = AssistantManager()
    with patch.object(assistant.wake_word, "start", return_value=False), \
         patch("core.local_model_engine.get_local_model_engine"):
        assistant.start()
        try:
            first_thread = assistant.consumer_thread
            assert first_thread.is_alive()

            # Attempt duplicate start
            assistant.start()
            assert assistant.consumer_thread is first_thread
        finally:
            assistant.stop()
