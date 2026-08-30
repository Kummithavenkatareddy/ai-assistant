import pytest
from services.automation.whatsapp_automation import (
    WhatsAppAutomation,
    MockUIControl,
    _normalize_name,
    _fuzzy_similarity
)


def test_normalize_name():
    """Verify name normalization strips emojis, special characters, and converts to lowercase."""
    assert _normalize_name("Suhas Naik ❤️") == "suhas naik"
    assert _normalize_name("Mom 🌟") == "mom"
    assert _normalize_name("  Rahul  (Work)  ") == "rahul work"
    assert _normalize_name("Dad 💼") == "dad"
    assert _normalize_name("John_Doe-123!") == "john_doe123"


def test_fuzzy_similarity():
    """Verify fuzzy similarity scoring with emoji contact names."""
    assert _fuzzy_similarity("Suhas Naik", "Suhas Naik ❤️") >= 0.75
    assert _fuzzy_similarity("Mom", "Mom 🌟") >= 0.75
    assert _fuzzy_similarity("Dad", "Dad 💼") >= 0.75
    assert _fuzzy_similarity("Random Stranger", "Suhas Naik ❤️") < 0.75


def test_whatsapp_automation_contact_with_emojis_resolution():
    """
    Mocks a UI tree containing contacts with emojis ('Suhas Naik ❤️', 'Mom 🌟')
    and asserts exact contact resolution, header verification, and message delivery.
    """
    # 1. Construct Mock UI Tree
    contact1 = MockUIControl(name="Suhas Naik ❤️", control_type="ListItemControl")
    contact2 = MockUIControl(name="Mom 🌟", control_type="CustomControl")
    contact3 = MockUIControl(name="Dad 💼", control_type="ListItemControl")

    search_container = MockUIControl(
        name="Search Results Container",
        control_type="PaneControl",
        children=[contact1, contact2, contact3]
    )

    search_box = MockUIControl(name="Search or start new chat", control_type="EditControl")
    chat_header = MockUIControl(name="Suhas Naik ❤️", control_type="HeaderControl")
    msg_box = MockUIControl(name="Type a message", control_type="EditControl")
    
    sent_message_element = MockUIControl(name="Hello Suhas!", control_type="TextControl")
    message_list = MockUIControl(name="Message List", control_type="ListControl", children=[sent_message_element])

    root = MockUIControl(
        name="WhatsApp Window",
        control_type="WindowControl",
        children=[search_box, search_container, chat_header, msg_box, message_list]
    )

    # 2. Instantiate Automation with mock root
    automation = WhatsAppAutomation(root_control=root)

    # 3. Execute send_message for "Suhas Naik" (without emojis in search target)
    success, status_msg = automation.send_message("Suhas Naik", "Hello Suhas!")

    # 4. Assertions
    assert success is True
    assert "successfully delivered to Suhas Naik" in status_msg or "Message sent to Suhas Naik" in status_msg
    assert contact1.clicked is True
    assert contact2.clicked is False
    assert msg_box.typed_text == "Hello Suhas!{Enter}"


def test_whatsapp_automation_mom_contact_resolution():
    """Verify contact resolution and message delivery for 'Mom 🌟'."""
    contact1 = MockUIControl(name="Suhas Naik ❤️", control_type="ListItemControl")
    contact2 = MockUIControl(name="Mom 🌟", control_type="CustomControl")

    search_container = MockUIControl(
        name="Search Results",
        control_type="PaneControl",
        children=[contact1, contact2]
    )

    search_box = MockUIControl(name="Search box", control_type="EditControl")
    chat_header = MockUIControl(name="Mom 🌟", control_type="HeaderControl")
    msg_box = MockUIControl(name="Message Input", control_type="EditControl")
    sent_msg = MockUIControl(name="Love you Mom", control_type="TextControl")
    msg_list = MockUIControl(name="Message list container", control_type="ListControl", children=[sent_msg])

    root = MockUIControl(
        name="WhatsApp Window",
        control_type="WindowControl",
        children=[search_box, search_container, chat_header, msg_box, msg_list]
    )

    automation = WhatsAppAutomation(root_control=root)
    success, status_msg = automation.send_message("Mom", "Love you Mom")

    assert success is True
    assert contact2.clicked is True
    assert msg_box.typed_text == "Love you Mom{Enter}"


def test_whatsapp_automation_unknown_contact_threshold_failure():
    """Verify that contact lookup fails gracefully when score is below 0.75 threshold."""
    contact1 = MockUIControl(name="Suhas Naik ❤️", control_type="ListItemControl")
    search_container = MockUIControl(name="Search Results", control_type="PaneControl", children=[contact1])
    root = MockUIControl(name="WhatsApp Window", control_type="WindowControl", children=[search_container])

    automation = WhatsAppAutomation(root_control=root)
    success, status_msg = automation.send_message("Unknown Stranger", "Hello")

    assert success is False
    assert "not found" in status_msg
    assert contact1.clicked is False
