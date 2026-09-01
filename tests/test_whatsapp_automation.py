import pytest
from unittest.mock import MagicMock, patch

from services.automation.whatsapp_automation import WhatsAppAutomation, MockUIControl
from automation.desktop_automation_router import ExecutionCoordinator, AutomationAction
from automation.whatsapp_capability import WhatsAppCapability
from services.automation.whatsapp_contact_resolver import ResolutionStatus


def test_whatsapp_capability_routing():
    """Verify 'whatsapp_send' action is routed directly to WhatsAppCapability with priority 100."""
    coord = ExecutionCoordinator()
    action = AutomationAction(action_type="whatsapp_send", target="Rahul", text="Hello")
    candidates = coord.router.select_capabilities(action, None)
    
    assert len(candidates) > 0
    top_cap = candidates[0]
    assert isinstance(top_cap, WhatsAppCapability)
    assert top_cap.priority == 100


def test_whatsapp_automation_successful_send():
    """Verify end-to-end mock flow for successful contact search, header verification, and send."""
    # Construct mock UIA tree
    search_box = MockUIControl(name="Search", control_type="EditControl")
    candidate_node = MockUIControl(name="Rahul Kumar", control_type="ListItemControl")
    header_node = MockUIControl(name="Rahul Kumar", control_type="HeaderControl")
    msg_box = MockUIControl(name="Type a message", control_type="EditControl")

    search_container = MockUIControl(name="search_list", control_type="ListControl", children=[candidate_node])
    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, search_container, header_node, msg_box]
    )

    automation = WhatsAppAutomation(root_control=root)
    ok, status = automation.send_message("Rahul Kumar", "I'll reach home in 10 minutes.")

    assert ok is True
    assert "successfully" in status.lower() or "sent to" in status.lower()
    assert search_box.typed_text == "Rahul Kumar"
    assert candidate_node.clicked is True
    assert msg_box.typed_text == "I'll reach home in 10 minutes.{Enter}"


def test_whatsapp_automation_wrong_chat_rejection():
    """Verify active chat header verification rejects mismatch and returns CHAT_NOT_VERIFIED."""
    search_box = MockUIControl(name="Search", control_type="EditControl")
    candidate_node = MockUIControl(name="Rahul Kumar", control_type="ListItemControl")
    # Active chat header shows Rohit instead of Rahul Kumar
    wrong_header_node = MockUIControl(name="Rohit Sharma", control_type="HeaderControl")
    msg_box = MockUIControl(name="Type a message", control_type="EditControl")

    search_container = MockUIControl(name="search_list", control_type="ListControl", children=[candidate_node])
    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, search_container, wrong_header_node, msg_box]
    )

    automation = WhatsAppAutomation(root_control=root)
    ok, status = automation.send_message("Rahul Kumar", "I'll reach home in 10 minutes.")

    assert ok is False
    assert "CHAT_NOT_VERIFIED" in status
    # Message box should NOT have typed the message body due to wrong chat header rejection
    assert msg_box.typed_text == ""


def test_whatsapp_automation_ambiguous_contact_rejection():
    """Verify ambiguous search results return AMBIGUOUS_CONTACT without sending."""
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand1 = MockUIControl(name="Rahul Kumar", control_type="ListItemControl")
    cand2 = MockUIControl(name="Rahul Sharma", control_type="ListItemControl")
    msg_box = MockUIControl(name="Type a message", control_type="EditControl")

    search_container = MockUIControl(name="search_list", control_type="ListControl", children=[cand1, cand2])
    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, search_container, msg_box]
    )

    automation = WhatsAppAutomation(root_control=root)
    ok, status = automation.send_message("Rahul", "Hello")

    assert ok is False
    assert "AMBIGUOUS_CONTACT" in status
    assert cand1.clicked is False
    assert cand2.clicked is False
    assert msg_box.typed_text == ""


def test_whatsapp_automation_not_found():
    """Verify contact not found returns failure without sending."""
    search_box = MockUIControl(name="Search", control_type="EditControl")
    msg_box = MockUIControl(name="Type a message", control_type="EditControl")

    search_container = MockUIControl(name="search_list", control_type="ListControl", children=[])
    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, search_container, msg_box]
    )

    automation = WhatsAppAutomation(root_control=root)
    ok, status = automation.send_message("NonexistentPerson", "Hello")

    assert ok is False
    assert "not found" in status.lower()
    assert msg_box.typed_text == ""


def test_fallback_hierarchy_no_vision_for_uia_success():
    """Verify Vision is NOT invoked when UIA / Native automation succeeds."""
    coord = ExecutionCoordinator()
    action = AutomationAction(action_type="whatsapp_send", target="Rahul", text="Hello")

    with patch("services.automation.whatsapp_automation.WhatsAppAutomation") as mock_wa_cls:
        mock_wa_inst = MagicMock()
        mock_wa_inst.send_message.return_value = (True, "Message sent to Rahul")
        mock_wa_cls.return_value = mock_wa_inst

        with patch("automation.vision_capability.VisionAutomationCapability.execute") as mock_vision_exec:
            res = coord.execute_action(action)
            assert res.status == "SUCCESS"
            assert mock_vision_exec.called is False
