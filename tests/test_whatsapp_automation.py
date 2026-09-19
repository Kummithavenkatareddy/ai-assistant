import pytest
import os
import time
from unittest.mock import MagicMock, patch

from services.automation.whatsapp_automation import (
    WhatsAppAutomation,
    MockUIControl,
    WhatsAppExecutionResult,
    WhatsAppState
)
from automation.desktop_automation_router import ExecutionCoordinator, AutomationAction, AutomationRegistry, ActionResult
from automation.whatsapp_capability import WhatsAppCapability
from services.automation.whatsapp_contact_resolver import (
    WhatsAppContactResolver,
    ContactIdentity,
    ResolutionStatus,
    normalize_name
)
from services.action_executor import ActionExecutor
from whatsapp.whatsapp_intent_parser import parse_whatsapp_intent


# ==============================================================================
# Capability Routing Tests
# ==============================================================================

def test_whatsapp_capability_routing():
    """Verify 'whatsapp_send' action is routed directly to WhatsAppCapability with priority 100."""
    coord = ExecutionCoordinator()
    action = AutomationAction(action_type="whatsapp_send", target="Rahul", text="Hello")
    candidates = coord.router.select_capabilities(action, None)
    
    assert len(candidates) > 0
    top_cap = candidates[0]
    assert isinstance(top_cap, WhatsAppCapability)
    assert top_cap.priority == 100


def test_capability_priority_ranking():
    """Verify WhatsAppCapability outranks generic UIAutomation and VisionAutomation capabilities."""
    coord = ExecutionCoordinator()
    action = AutomationAction(action_type="whatsapp_send", target="Rahul", text="Hello")
    candidates = coord.router.select_capabilities(action, None)

    cap_names = [c.__class__.__name__ for c in candidates]
    assert cap_names[0] == "WhatsAppCapability"
    assert candidates[0].priority == 100


def test_whatsapp_contact_normalization_and_typo():
    """Verify case, emoji, and dominant typo normalization."""
    resolver = WhatsAppContactResolver()
    cand = ContactIdentity(display_name="Rahul ❤️")

    # Exact case insensitive + emoji matching
    res1 = resolver.resolve("rahul", [cand])
    assert res1.status == ResolutionStatus.RESOLVED
    assert res1.selected_contact.display_name == "Rahul ❤️"

    # Dominant typo correction
    res2 = resolver.resolve("Rhaul", [cand])
    assert res2.status == ResolutionStatus.RESOLVED
    assert res2.selected_contact.display_name == "Rahul ❤️"


def test_whatsapp_automation_window_focus_failure_returns_false():
    """Verify when WhatsApp window is not running and cannot be focused, returns failure."""
    automation = WhatsAppAutomation(root_control=None)

    with patch.object(automation, "focus_whatsapp_window", return_value=(False, None)):
        ok, status, meta = automation.send_message("Harshith", "Hello", recipient_type="NAME")
        assert ok is False
        assert "WHATSAPP_NOT_RUNNING" in meta.get("error", "") or "FAILED" in meta.get("verification_status", "")
        assert meta["verification_status"] == "FAILED"


def test_whatsapp_automation_successful_send_deeplink():
    """Verify Tier 1 Native Deep-Link execution flow when phone number is available."""
    automation = WhatsAppAutomation(root_control=None)

    with patch("os.startfile") as mock_startfile, \
         patch.object(automation, "focus_whatsapp_window", return_value=(True, 12345)), \
         patch("pyautogui.press") as mock_press:
        ok, status, meta = automation.send_message("Rahul", "Hey there", requested_phone="+919876543210")

        assert ok is True
        assert meta["verification_status"] == "MESSAGE_SEND_VERIFIED"
        mock_startfile.assert_called_once()
        assert "whatsapp://send?phone=919876543210&text=Hey%20there" in mock_startfile.call_args[0][0]
        mock_press.assert_called_once_with("enter")


def test_fallback_hierarchy_no_vision_for_uia_success():
    """Verify Vision is NOT invoked when UIA / Native automation succeeds."""
    coord = ExecutionCoordinator()
    action = AutomationAction(action_type="whatsapp_send", target="Rahul", text="Hello")

    with patch("services.automation.whatsapp_automation.WhatsAppAutomation") as mock_wa_cls:
        mock_wa_inst = MagicMock()
        mock_wa_inst.send_message.return_value = (True, "Message sent to Rahul", {"verification_status": "MESSAGE_SEND_VERIFIED", "verified": True})
        mock_wa_cls.return_value = mock_wa_inst

        with patch("automation.vision_capability.VisionAutomationCapability.execute") as mock_vision_exec:
            res = coord.execute_action(action)
            assert res.status == "SUCCESS"
            assert mock_vision_exec.called is False


# ==============================================================================
# Required 10 Specific Test Cases (P0.2 WhatsApp Native Contact Resolution)
# ==============================================================================

def test_1_name_based_recipient_never_uses_contacts_db():
    """
    Test 1: Name-based recipient never uses contacts DB.
    - Call WhatsAppAutomation.send_message("Harshith", "Hello", recipient_type="NAME")
    - Assert contacts.db is never queried
    - Assert WhatsApp UI search is invoked
    """
    search_box = MockUIControl(name="Search", control_type="EditControl")
    candidate = MockUIControl(name="Harshith", control_type="ListItemControl")
    header = MockUIControl(name="Harshith", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")
    sent_msg = MockUIControl(name="Hello", control_type="TextControl")

    msg_list = MockUIControl(name="messages_list", control_type="ListControl", children=[sent_msg])
    search_container = MockUIControl(name="search_list", control_type="ListControl", children=[candidate])
    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, search_container, header, composer, send_btn, msg_list]
    )

    automation = WhatsAppAutomation(root_control=root)

    with patch("whatsapp.contacts.get_db") as mock_db, \
         patch("whatsapp.contacts.ContactDB") as mock_cdb:
        ok, status, meta = automation.send_message("Harshith", "Hello", recipient_type="NAME")
        assert ok is True
        assert mock_db.called is False
        assert mock_cdb.called is False
        assert search_box.typed_text == "Harshith"
        assert meta["verification_status"] == "MESSAGE_SEND_VERIFIED"


def test_2_search_control_located_and_query_entered():
    """
    Test 2: Search control located and query entered.
    - Mock WhatsApp window with search control
    - Verify search control is found and query 'Harshith' is entered
    """
    search_box = MockUIControl(name="Search or start a new chat", control_type="EditControl")
    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box]
    )
    automation = WhatsAppAutomation(root_control=root)
    # Contact will not be found since children list of results is empty, but search box must be typed into
    ok, status, meta = automation.send_message("Harshith", "Hello", recipient_type="NAME")
    assert search_box.typed_text == "Harshith"
    assert ok is False
    assert meta["error"] == "CONTACT_NOT_FOUND"


def test_3_unique_result_contact_resolved_and_conversation_opened():
    """
    Test 3: Unique result -> CONTACT_RESOLVED and conversation opened.
    - Mock search returning 1 exact match ("Harshith")
    - Verify candidate is clicked, conversation header verified, message entered, send clicked
    - Result: success=True, verified=True, verification_status="MESSAGE_SEND_VERIFIED"
    """
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand = MockUIControl(name="Harshith", control_type="ListItemControl")
    header = MockUIControl(name="Harshith", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")
    sent_msg = MockUIControl(name="I'll reach home in 10 minutes", control_type="TextControl")

    msg_list = MockUIControl(name="msg_list", control_type="ListControl", children=[sent_msg])
    search_list = MockUIControl(name="search_list", control_type="ListControl", children=[cand])
    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, search_list, header, composer, send_btn, msg_list]
    )
    automation = WhatsAppAutomation(root_control=root)
    ok, status, meta = automation.send_message("Harshith", "I'll reach home in 10 minutes", recipient_type="NAME")

    assert ok is True
    assert meta["verified"] is True
    assert meta["verification_status"] == "MESSAGE_SEND_VERIFIED"
    assert cand.clicked is True
    assert composer.typed_text == "I'll reach home in 10 minutes"
    assert send_btn.invoked is True


def test_4_ambiguous_result_no_message_no_send():
    """
    Test 4: Ambiguous result -> AMBIGUOUS_CONTACT, no message entered, no Send activation.
    - Mock search returning 2 matches ("Harshith Work", "Harshith Personal")
    - Verify neither candidate is clicked, composer is never touched, send is never clicked
    - Result: success=False, verification_status="AMBIGUOUS"
    """
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand1 = MockUIControl(name="Harshith Work", control_type="ListItemControl")
    cand2 = MockUIControl(name="Harshith Personal", control_type="ListItemControl")
    header = MockUIControl(name="Harshith Work", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")

    search_list = MockUIControl(name="search_list", control_type="ListControl", children=[cand1, cand2])
    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, search_list, header, composer, send_btn]
    )
    automation = WhatsAppAutomation(root_control=root)
    ok, status, meta = automation.send_message("Harshith", "Hello", recipient_type="NAME")

    assert ok is False
    assert meta["verification_status"] == "AMBIGUOUS"
    assert meta["error"] == "AMBIGUOUS_CONTACT"
    assert cand1.clicked is False
    assert cand2.clicked is False
    assert composer.typed_text == ""
    assert send_btn.invoked is False
    assert send_btn.clicked is False


def test_5_no_result_contact_not_found_no_send():
    """
    Test 5: No result -> CONTACT_NOT_FOUND, no send.
    - Mock search returning 0 matches
    - Verify composer is never touched, send is never clicked
    - Result: success=False, verification_status="NOT_FOUND"
    """
    search_box = MockUIControl(name="Search", control_type="EditControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")
    search_list = MockUIControl(name="search_list", control_type="ListControl", children=[])
    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, search_list, composer, send_btn]
    )
    automation = WhatsAppAutomation(root_control=root)
    ok, status, meta = automation.send_message("NonexistentContact", "Hello", recipient_type="NAME")

    assert ok is False
    assert meta["verification_status"] == "NOT_FOUND"
    assert meta["error"] == "CONTACT_NOT_FOUND"
    assert composer.typed_text == ""
    assert send_btn.invoked is False
    assert send_btn.clicked is False


def test_6_message_composer_entered_only_after_header_verified():
    """
    Test 6: Message composer -> conversation verified -> composer found -> message entered.
    - Verify composer is only typed into AFTER conversation header is verified.
    - If conversation cannot be verified against expected recipient, composer is NOT typed into.
    """
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand = MockUIControl(name="Harshith", control_type="ListItemControl")
    wrong_header = MockUIControl(name="Rohit Sharma", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")

    search_list = MockUIControl(name="search_list", control_type="ListControl", children=[cand])
    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, search_list, wrong_header, composer, send_btn]
    )
    automation = WhatsAppAutomation(root_control=root)
    ok, status, meta = automation.send_message("Harshith", "Secret text", recipient_type="NAME")

    assert ok is False
    assert meta["verification_status"] == "CHAT_NOT_VERIFIED"
    assert composer.typed_text == ""
    assert send_btn.invoked is False


def test_7_send_button_invokepattern_called():
    """
    Test 7: Send button -> send control found -> InvokePattern called.
    - Verify Send button InvokePattern is used.
    """
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand = MockUIControl(name="Harshith", control_type="ListItemControl")
    header = MockUIControl(name="Harshith", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")
    sent_msg = MockUIControl(name="Invoke test", control_type="TextControl")

    msg_list = MockUIControl(name="msg_list", control_type="ListControl", children=[sent_msg])
    search_list = MockUIControl(name="search_list", control_type="ListControl", children=[cand])
    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, search_list, header, composer, send_btn, msg_list]
    )
    automation = WhatsAppAutomation(root_control=root)
    ok, status, meta = automation.send_message("Harshith", "Invoke test", recipient_type="NAME")

    assert ok is True
    assert send_btn.invoked is True


def test_8_send_verification_confirmed():
    """
    Test 8: Send verification -> message appears & composer clears -> success=True, verified=True.
    - Mock message appearing in message list and composer clearing.
    - Result: success=True, verified=True, verification_status="MESSAGE_SEND_VERIFIED".
    """
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand = MockUIControl(name="Harshith", control_type="ListItemControl")
    header = MockUIControl(name="Harshith", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")
    sent_msg = MockUIControl(name="Hello verified", control_type="TextControl")

    msg_list = MockUIControl(name="msg_list", control_type="ListControl", children=[sent_msg])
    search_list = MockUIControl(name="search_list", control_type="ListControl", children=[cand])
    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, search_list, header, composer, send_btn, msg_list]
    )
    automation = WhatsAppAutomation(root_control=root)
    ok, status, meta = automation.send_message("Harshith", "Hello verified", recipient_type="NAME")

    assert ok is True
    assert meta["verified"] is True
    assert meta["verification_status"] == "MESSAGE_SEND_VERIFIED"


def test_9_send_verification_unavailable():
    """
    Test 9: Verification unavailable -> success=True, verified=False, verification_status="UNAVAILABLE".
    - Mock send button clicked/invoked successfully, but verification check returns False.
    - Result: success=True, verified=False, verification_status="UNAVAILABLE".
    """
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand = MockUIControl(name="Harshith", control_type="ListItemControl")
    header = MockUIControl(name="Harshith", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")

    # Empty msg_list so verification returns False
    msg_list = MockUIControl(name="msg_list", control_type="ListControl", children=[])
    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, MockUIControl(name="search_list", control_type="ListControl", children=[cand]), header, composer, send_btn, msg_list]
    )
    automation = WhatsAppAutomation(root_control=root)
    with patch.object(automation, "_verify_last_sent_message", return_value=False):
        ok, status, meta = automation.send_message("Harshith", "Hello unverified", recipient_type="NAME")

    assert ok is True
    assert meta["verified"] is False
    assert meta["verification_status"] == "UNAVAILABLE"


def test_10_no_routine_confirmation_for_explicit_send():
    """
    Test 10: No routine confirmation -> WAITING_FOR_CONFIRMATION is never entered for explicit commands.
    - Test the full flow from user command 'Send Harshith a message saying Hello' through ActionExecutor
    - Verify status is NOT WAITING_FOR_CONFIRMATION
    - Verify action executes directly
    """
    cmd = "Send Harshith a message saying I'll reach home in 10 minutes"
    intent = parse_whatsapp_intent(cmd)
    assert intent["action"] == "whatsapp_send"
    assert intent["contact"] == "Harshith"
    assert intent["recipient_type"] == "NAME"
    assert intent["message"] == "I'll reach home in 10 minutes"

    mock_speech = MagicMock()
    executor = ActionExecutor(mock_speech)

    with patch("automation.desktop_automation_router.ExecutionCoordinator.execute_action") as mock_exec:
        mock_exec.return_value = ActionResult(
            success=True,
            action="whatsapp_send",
            message="Message sent to Harshith",
            verified=True,
            verification_status="MESSAGE_SEND_VERIFIED"
        )
        result = executor.execute(intent)

        assert result.success is True
        assert result.status != "WAITING_FOR_CONFIRMATION"
        assert result.status != "WAITING_FOR_USER"
        assert result.verified is True
        assert mock_exec.called is True
