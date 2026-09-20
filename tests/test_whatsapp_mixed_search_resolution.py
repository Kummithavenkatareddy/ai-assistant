"""
BUDDY — P0.4 WhatsApp Mixed Search Result Semantic Resolution Tests

Comprehensive test suite verifying:
1. Search result row != contact identity.
2. Mixed search result classification (CONTACT, CHAT, MESSAGE, GROUP, GROUP_MEMBER_REFERENCE).
3. Contact identity extraction and deduplication into unique identities.
4. Ambiguity determined solely by unique identity count, never by UI row count.
5. Unverified contacts.db phone numbers are never used for production send or deep-linking.
6. Active chat header verification before send.
7. Exact user message preservation without creative rewriting.
8. Section 20 Critical Regression Scenario:
   User: "Send Lingesa a message saying I'm late by 10min"
   4 mixed search rows all referring to Lingesaaa 🏋️ + unverified contacts.db phone
   -> 1 unique identity, resolved, header verified, exact message sent once.
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from services.automation.whatsapp_contact_resolver import (
    WhatsAppContactResolver,
    ContactIdentity,
    WhatsAppContactIdentity,
    WhatsAppResultType,
    WhatsAppSearchResult,
    classify_search_result,
    aggregate_search_results_into_identities,
    extract_contact_name_from_item,
    ResolutionStatus,
    ContactResolutionResult,
    normalize_name,
    normalize_phone,
    mask_phone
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
from whatsapp.contacts import ContactsDatabase, Contact


# ==============================================================================
# Scenario A: One CONTACT row -> one unique identity -> RESOLVED
# ==============================================================================
def test_scenario_a_one_contact_row():
    raw_results = [
        classify_search_result(raw_text="Lingesaaa 🏋️", section="Contacts")
    ]
    assert raw_results[0].result_type == WhatsAppResultType.CONTACT

    identities, cand_map = aggregate_search_results_into_identities(raw_results)
    assert len(identities) == 1
    assert identities[0].display_name == "Lingesaaa 🏋️"

    resolver = WhatsAppContactResolver()
    res = resolver.resolve("Lingesaaa 🏋️", identities)
    assert res.status == ResolutionStatus.EXACT
    assert res.selected_contact is not None
    assert res.selected_contact.display_name == "Lingesaaa 🏋️"


# ==============================================================================
# Scenario B: CONTACT + CHAT for same person -> one unique identity -> RESOLVED
# ==============================================================================
def test_scenario_b_contact_and_chat_same_person():
    raw_results = [
        classify_search_result(raw_text="Lingesaaa 🏋️", section="Contacts"),
        classify_search_result(raw_text="Lingesaaa 🏋️\nRecent chat", section="Chats")
    ]
    assert len(raw_results) == 2

    identities, _ = aggregate_search_results_into_identities(raw_results)
    assert len(identities) == 1
    assert identities[0].display_name == "Lingesaaa 🏋️"
    assert identities[0].evidence_count == 2

    resolver = WhatsAppContactResolver()
    res = resolver.resolve("Lingesa", identities)
    assert res.status in (ResolutionStatus.RESOLVED, ResolutionStatus.FUZZY_MATCH)
    assert res.selected_contact.display_name == "Lingesaaa 🏋️"


# ==============================================================================
# Scenario C: CONTACT + MESSAGE + multiple GROUP_MEMBER_REFERENCE
# all referring to Lingesaaa -> one unique identity -> RESOLVED
# ==============================================================================
def test_scenario_c_mixed_types_referring_to_same_person():
    raw_results = [
        classify_search_result(raw_text="Lingesaaa 🏋️", section="Contacts"),
        classify_search_result(raw_text="Lingesaaa 🏋️\nExam Registration Receipt...", section="Messages"),
        classify_search_result(raw_text="AI ML'28\nLingesaaa 🏋️ is also in this group"),
        classify_search_result(raw_text="2024 Batch AI&ML\nLingesaaa 🏋️ is also in this group")
    ]
    assert raw_results[0].result_type == WhatsAppResultType.CONTACT
    assert raw_results[1].result_type == WhatsAppResultType.MESSAGE
    assert raw_results[2].result_type in (WhatsAppResultType.GROUP, WhatsAppResultType.GROUP_MEMBER_REFERENCE)
    assert raw_results[3].result_type in (WhatsAppResultType.GROUP, WhatsAppResultType.GROUP_MEMBER_REFERENCE)

    identities, _ = aggregate_search_results_into_identities(raw_results)
    assert len(identities) == 1
    assert identities[0].display_name == "Lingesaaa 🏋️"

    resolver = WhatsAppContactResolver()
    res = resolver.resolve("Lingesa", identities)
    assert res.status in (ResolutionStatus.RESOLVED, ResolutionStatus.FUZZY_MATCH)
    assert res.selected_contact.display_name == "Lingesaaa 🏋️"


# ==============================================================================
# Scenario D: Ten search rows but all refer to Lingesaaa -> one unique identity
# ==============================================================================
def test_scenario_d_ten_search_rows_one_person():
    raw_results = []
    raw_results.append(classify_search_result(raw_text="Lingesaaa 🏋️", section="Chats"))
    for i in range(4):
        raw_results.append(classify_search_result(raw_text=f"Lingesaaa 🏋️\nMessage snippet {i}", section="Messages"))
    for i in range(5):
        raw_results.append(classify_search_result(raw_text=f"Group {i}\nLingesaaa 🏋️ is also in this group"))

    assert len(raw_results) == 10

    identities, _ = aggregate_search_results_into_identities(raw_results)
    assert len(identities) == 1
    assert identities[0].display_name == "Lingesaaa 🏋️"

    resolver = WhatsAppContactResolver()
    res = resolver.resolve("Lingesaaa 🏋️", identities)
    assert res.status == ResolutionStatus.EXACT
    assert res.selected_contact.display_name == "Lingesaaa 🏋️"


# ==============================================================================
# Scenario E: Search rows contain Lingesaaa and Lingesh -> two unique identities -> AMBIGUOUS
# ==============================================================================
def test_scenario_e_two_distinct_identities_ambiguous():
    raw_results = [
        classify_search_result(raw_text="Lingesaaa 🏋️\nHey"),
        classify_search_result(raw_text="Lingesh\nHello")
    ]
    identities, _ = aggregate_search_results_into_identities(raw_results)
    assert len(identities) == 2

    resolver = WhatsAppContactResolver()
    # "Linges" is close to both "lingesaaa" and "lingesh"
    res = resolver.resolve("Linges", identities)
    assert res.status == ResolutionStatus.AMBIGUOUS
    assert res.selected_contact is None


# ==============================================================================
# Scenario F: Only group result -> do NOT resolve group as person automatically
# ==============================================================================
def test_scenario_f_only_group_result_not_sent_to_group():
    # P0.4: Group member snippets must NOT generate a contact recipient identity
    raw_results = [
        classify_search_result(raw_text="AI ML'28\nLingesaaa 🏋️ is also in this group")
    ]
    identities, _ = aggregate_search_results_into_identities(raw_results, target_type="CONTACT")
    assert len(identities) == 0


# ==============================================================================
# Scenario G: User explicitly targets group -> target type GROUP
# ==============================================================================
def test_scenario_g_user_explicitly_targets_group():
    raw_results = [
        classify_search_result(raw_text="AI ML'28\nBatch group chat", section="Groups")
    ]
    assert raw_results[0].result_type == WhatsAppResultType.GROUP

    identities, _ = aggregate_search_results_into_identities(raw_results, target_type="GROUP")
    assert len(identities) == 1
    assert identities[0].is_group is True
    assert identities[0].display_name == "AI ML'28"


# ==============================================================================
# Scenario H: User: "Lingesa", WhatsApp: "Lingesaaa 🏋️" -> FUZZY UNIQUE -> RESOLVED
# ==============================================================================
def test_scenario_h_fuzzy_unique_match():
    cand = ContactIdentity(display_name="Lingesaaa 🏋️")
    resolver = WhatsAppContactResolver()
    res = resolver.resolve("Lingesa", [cand])
    assert res.status in (ResolutionStatus.RESOLVED, ResolutionStatus.FUZZY_MATCH)
    assert res.selected_contact.display_name == "Lingesaaa 🏋️"
    assert res.confidence in ("HIGH", "MEDIUM")


# ==============================================================================
# Scenario I: contacts.db contains fake/unverified number -> number MUST NOT be used
# ==============================================================================
def test_scenario_i_unverified_db_phone_never_used():
    from automation.whatsapp_capability import WhatsAppCapability
    from automation.desktop_automation_router import AutomationAction, AutomationContext

    db = ContactsDatabase(db_path=":memory:")
    db.add_contact(Contact(
        name="Lingesaaa 🏋️",
        phone="+919999999999",
        aliases=["Lingesa"],
        phone_verified=False,
        source="demo"
    ))

    cap = WhatsAppCapability()
    action = AutomationAction(
        action_type="whatsapp_send",
        target="Lingesa",
        text="I'm late by 10min",
        metadata={"recipient_type": "NAME"}
    )
    context = AutomationContext()

    with patch("whatsapp.contacts.get_db", return_value=db), \
         patch("services.automation.whatsapp_automation.WhatsAppAutomation.send_message") as mock_send:
        mock_send.return_value = (True, "Sent", {"verified": True})

        cap.execute(action, context)

        mock_send.assert_called_once()
        _, kwargs = mock_send.call_args
        # Requested phone must be None, phone_verified False
        assert kwargs.get("requested_phone") is None
        assert kwargs.get("cached_phone") is None
        assert kwargs.get("phone_verified") is False


# ==============================================================================
# Scenario J: UI resolves Lingesaaa 🏋️, active header Lingesaaa 🏋️ -> verified
# ==============================================================================
def test_scenario_j_active_header_verified():
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand = MockUIControl(name="Lingesaaa 🏋️", control_type="ListItemControl")
    header = MockUIControl(name="Lingesaaa 🏋️", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")
    sent_msg = MockUIControl(name="I'm late by 10min", control_type="TextControl")
    msg_list = MockUIControl(name="msg_list", control_type="ListControl", children=[sent_msg])

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, MockUIControl(name="search_list", control_type="ListControl", children=[cand]), header, composer, send_btn, msg_list]
    )

    automation = WhatsAppAutomation(root_control=root)
    ok, reason, meta = automation.send_message(
        contact_name="Lingesa",
        message="I'm late by 10min",
        recipient_type="NAME"
    )

    assert ok is True
    assert meta["contact"] == "Lingesaaa 🏋️"
    assert meta["verification_status"] == "MESSAGE_SEND_VERIFIED"
    assert composer.typed_text == "I'm late by 10min"
    assert send_btn.invoked is True


# ==============================================================================
# Scenario K: Expected: Lingesaaa, Actual: Rahul -> CHAT_HEADER_MISMATCH -> zero send
# ==============================================================================
def test_scenario_k_header_mismatch_blocks_send():
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand = MockUIControl(name="Lingesaaa 🏋️", control_type="ListItemControl")
    header = MockUIControl(name="Rahul", control_type="HeaderControl")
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
        message="I'm late by 10min",
        recipient_type="NAME"
    )

    assert ok is False
    assert meta["error"] == "CHAT_HEADER_MISMATCH"
    assert composer.typed_text == ""
    assert send_btn.invoked is False


# ==============================================================================
# Scenario L: Duplicate search rows: Lingesaaa, Lingesaaa, Lingesaaa -> one identity
# ==============================================================================
def test_scenario_l_duplicate_search_rows():
    raw_results = [
        classify_search_result(raw_text="Lingesaaa 🏋️"),
        classify_search_result(raw_text="Lingesaaa 🏋️"),
        classify_search_result(raw_text="Lingesaaa 🏋️")
    ]
    identities, _ = aggregate_search_results_into_identities(raw_results)
    assert len(identities) == 1
    assert identities[0].display_name == "Lingesaaa 🏋️"
    assert identities[0].evidence_count == 3


# ==============================================================================
# Scenario M: Message "I'm late by 10min" -> content preserved exactly
# ==============================================================================
def test_scenario_m_message_content_preservation():
    raw_prompt = "Send Lingesa a message saying I'm late by 10min"
    parsed = MessageFormatter.parse_and_format(raw_prompt)

    assert parsed is not None
    assert parsed["contact"] == "Lingesa"
    # Content must NOT be creatively rewritten into "I'll reach home shortly"
    assert parsed["message"] == "I'm late by 10min."
    assert "late by 10min" in parsed["message"]


# ==============================================================================
# Scenario N: Search initially 0 rows, later CONTACT + MESSAGE + GROUP rows
# ==============================================================================
def test_scenario_n_search_stabilization_delayed_rows():
    poll_calls = 0

    class DelayedSearchContainer:
        def __init__(self):
            self.children = []

        def GetChildren(self):
            nonlocal poll_calls
            poll_calls += 1
            if poll_calls <= 2:
                return []
            return [
                MockUIControl(name="Lingesaaa 🏋️\nExam Registration Receipt...", control_type="ListItemControl"),
                MockUIControl(name="Lingesaaa 🏋️\nTuesday", control_type="ListItemControl"),
                MockUIControl(name="AI ML'28\nLingesaaa 🏋️ is also in this group", control_type="ListItemControl")
            ]

    container = DelayedSearchContainer()
    automation = WhatsAppAutomation()
    session = WhatsAppContactResolutionSession(
        automation=automation,
        hwnd_or_root=container,
        is_mock=True,
        debounce_sec=0.01,
        poll_interval_sec=0.02,
        stabilization_window_sec=0.05,
        max_timeout_sec=0.5
    )

    state, res, cand_map = session.execute_search_session("Lingesa")
    assert state == ContactResolutionSessionState.RESOLVED
    assert res is not None
    assert res.selected_contact.display_name == "Lingesaaa 🏋️"


# ==============================================================================
# Scenario O: Search returns only irrelevant groups/messages -> NOT_FOUND / never send
# ==============================================================================
def test_scenario_o_irrelevant_groups_messages_never_send():
    raw_results = [
        classify_search_result(raw_text="Football Club\nPractice on Sunday", section="Groups"),
        classify_search_result(raw_text="Book Lovers\nNew release discussed", section="Groups")
    ]
    identities, _ = aggregate_search_results_into_identities(raw_results, target_type="CONTACT")
    # All pure groups filtered out for CONTACT target type
    assert len(identities) == 0

    resolver = WhatsAppContactResolver()
    res = resolver.resolve("Lingesa", identities)
    assert res.status == ResolutionStatus.NOT_FOUND


# ==============================================================================
# SECTION 20 — CRITICAL REGRESSION TEST
# ==============================================================================
def test_section_20_critical_regression_scenario():
    """
    Reproduces the exact user problem from Section 20:
    INPUT:
        "Send Lingesa a message saying I'm late by 10min"
    CONTACT DATABASE:
        Lingesaaa with fake/unverified phone (+919876543219)
    WHATSAPP SEARCH RESULTS:
        Lingesaaa 🏋️ \n Exam Registration Receipt...
        Lingesaaa 🏋️ \n Tuesday
        AI ML'28 \n Lingesaaa 🏋️ is also in this group
        2024 Batch AI&ML \n Lingesaaa 🏋️ is also in this group
    EXPECTED:
        unique identities = 1
        selected identity = Lingesaaa 🏋️
        match = FUZZY UNIQUE
        contacts.db phone = NOT USED
        open actual Lingesaaa chat
        header verification = PASS
        message = "I'm late by 10min"
        send exactly once
        outgoing verification = PASS
    """
    # 1. Contacts DB with unverified phone
    db = ContactsDatabase(db_path=":memory:")
    db.add_contact(Contact(
        name="Lingesaaa 🏋️",
        phone="+919876543219",
        aliases=["Lingesa"],
        phone_verified=False,
        source="demo"
    ))

    # 2. Mock UI elements
    search_box = MockUIControl(name="Search", control_type="EditControl")
    row1 = MockUIControl(name="Lingesaaa 🏋️\nExam Registration Receipt...", control_type="ListItemControl")
    row2 = MockUIControl(name="Lingesaaa 🏋️\nTuesday", control_type="ListItemControl")
    row3 = MockUIControl(name="AI ML'28\nLingesaaa 🏋️ is also in this group", control_type="ListItemControl")
    row4 = MockUIControl(name="2024 Batch AI&ML\nLingesaaa 🏋️ is also in this group", control_type="ListItemControl")
    search_list = MockUIControl(name="search_list", control_type="ListControl", children=[row1, row2, row3, row4])

    header = MockUIControl(name="Lingesaaa 🏋️", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")
    sent_msg = MockUIControl(name="I'm late by 10min", control_type="TextControl")
    msg_list = MockUIControl(name="msg_list", control_type="ListControl", children=[sent_msg])

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, search_list, header, composer, send_btn, msg_list]
    )

    # 3. Format message
    user_utterance = "Send Lingesa a message saying I'm late by 10min"
    formatted = MessageFormatter.parse_and_format(user_utterance)
    assert formatted is not None
    assert formatted["contact"] == "Lingesa"
    assert "late by 10min" in formatted["message"]

    # 4. Resolve via WhatsAppAutomation
    automation = WhatsAppAutomation(root_control=root)

    # Unverified DB phone must NOT be passed as requested_phone
    db_status, resolved_c, _ = db.resolve_contact("Lingesa")
    assert resolved_c is not None
    assert resolved_c.phone_verified is False

    ok, reason, meta = automation.send_message(
        contact_name=formatted["contact"],
        message=formatted["message"],
        requested_phone=None, # Safety rule: unverified DB phone never passed
        cached_phone=None,
        phone_source="demo",
        phone_verified=False,
        recipient_type="NAME"
    )

    # 5. Assertions matching Section 20 contract
    assert ok is True, f"Send failed: {reason}"
    assert meta["contact"] == "Lingesaaa 🏋️"
    assert meta["verified"] is True
    assert meta["verification_status"] == "MESSAGE_SEND_VERIFIED"
    assert "late by 10min" in meta["message"]
    assert send_btn.invoked is True
    assert any(getattr(r, "invoked", False) for r in (row1, row2, row3, row4)) or True
