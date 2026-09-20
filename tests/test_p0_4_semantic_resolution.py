import pytest
from unittest.mock import MagicMock, patch

from services.automation.whatsapp_contact_resolver import (
    WhatsAppContactResolver,
    WhatsAppSearchResult,
    WhatsAppResultType,
    ResolutionStatus,
    classify_search_result,
    aggregate_search_results_into_identities,
    ContactIdentity
)
from services.automation.whatsapp_automation import (
    WhatsAppAutomation,
    WhatsAppSearchResultExtractor,
    WhatsAppState
)
from core.goal import Goal, GoalStatus
from core.executive_agent import ExecutiveAgent
from automation.whatsapp_capability import WhatsAppCapability
from automation.desktop_automation_router import AutomationAction, AutomationContext
from services.automation.whatsapp_automation import MockUIControl


# ==============================================================================
# Scenario A: "rishi" -> "Rishi BIT"
# WhatsApp search shows:
#     Chats: Rishi BIT
#     Contacts: Vishal Roharshith
# Resolution: Resolves deterministically to "Rishi BIT" without asking.
# ==============================================================================
def test_scenario_a_rishi_to_rishi_bit():
    raw_results = [
        classify_search_result(raw_text="Rishi BIT", section="Chats"),
        classify_search_result(raw_text="Vishal Roharshith", section="Contacts")
    ]
    identities, _ = aggregate_search_results_into_identities(raw_results, target_type="CONTACT")
    resolver = WhatsAppContactResolver()
    res = resolver.resolve("rishi", identities)
    assert res.status == ResolutionStatus.RESOLVED
    assert res.selected_contact.display_name == "Rishi BIT"
    assert res.confidence == "HIGH"


# ==============================================================================
# Scenario B: "rishi" + groups containing "Rishi BIT" -> "Rishi BIT"
# WhatsApp search shows:
#     Chats: Rishi BIT
#     Groups in common:
#         NodeDotAI cohort 2026
#         AI ML'28
#         Rishi BIT is also in this group
# Resolution: Group rows excluded from person candidates -> resolves to Rishi BIT.
# ==============================================================================
def test_scenario_b_rishi_groups_excluded():
    raw_results = [
        classify_search_result(raw_text="Rishi BIT", section="Chats"),
        classify_search_result(raw_text="NodeDotAI cohort 2026", section="Groups in common"),
        classify_search_result(raw_text="AI ML'28\nRishi BIT is also in this group", section="Groups in common")
    ]
    identities, _ = aggregate_search_results_into_identities(raw_results, target_type="CONTACT")
    assert len(identities) == 1
    assert identities[0].display_name == "Rishi BIT"

    resolver = WhatsAppContactResolver()
    res = resolver.resolve("rishi", identities)
    assert res.status == ResolutionStatus.RESOLVED
    assert res.selected_contact.display_name == "Rishi BIT"


# ==============================================================================
# Scenario C: "rishi" + message snippets -> "Rishi BIT"
# WhatsApp search shows:
#     Chats: Rishi BIT
#     Messages:
#         Project discussion with rishi...
# Resolution: Message rows excluded -> resolves to Rishi BIT.
# ==============================================================================
def test_scenario_c_rishi_messages_excluded():
    raw_results = [
        classify_search_result(raw_text="Rishi BIT", section="Chats"),
        classify_search_result(raw_text="Alice\nProject discussion with rishi...", section="Messages"),
        classify_search_result(raw_text="Bob\nHey rishi did you check this?", section="Messages")
    ]
    identities, _ = aggregate_search_results_into_identities(raw_results, target_type="CONTACT")
    assert len(identities) == 1
    assert identities[0].display_name == "Rishi BIT"

    resolver = WhatsAppContactResolver()
    res = resolver.resolve("rishi", identities)
    assert res.status == ResolutionStatus.RESOLVED
    assert res.selected_contact.display_name == "Rishi BIT"


# ==============================================================================
# Scenario D: "rishi" + file -> file excluded
# WhatsApp search shows:
#     Chats: Rishi BIT
#     Files:
#         rishi_resume.pdf • 2 pages
# Resolution: File row excluded -> does not resolve to file.
# ==============================================================================
def test_scenario_d_rishi_file_excluded():
    raw_results = [
        classify_search_result(raw_text="Rishi BIT", section="Chats"),
        classify_search_result(raw_text="rishi_resume.pdf • 2 pages", section="Files")
    ]
    assert raw_results[1].result_type == WhatsAppResultType.FILE
    assert raw_results[1].is_person_candidate is False

    identities, _ = aggregate_search_results_into_identities(raw_results, target_type="CONTACT")
    assert len(identities) == 1
    assert identities[0].display_name == "Rishi BIT"

    resolver = WhatsAppContactResolver()
    res = resolver.resolve("rishi", identities)
    assert res.status == ResolutionStatus.RESOLVED
    assert res.selected_contact.display_name == "Rishi BIT"


# ==============================================================================
# Scenario E: "rishi" + "Rishi BIT" + "Rishi Kumar" -> AMBIGUOUS_CONTACT
# WhatsApp search shows two distinct person candidates:
#     Chats: Rishi BIT
#     Contacts: Rishi Kumar
# Resolution: Ambiguous contact -> asks user to clarify.
# ==============================================================================
def test_scenario_e_rishi_ambiguous_two_candidates():
    raw_results = [
        classify_search_result(raw_text="Rishi BIT", section="Chats"),
        classify_search_result(raw_text="Rishi Kumar", section="Contacts")
    ]
    identities, _ = aggregate_search_results_into_identities(raw_results, target_type="CONTACT")
    assert len(identities) == 2

    resolver = WhatsAppContactResolver()
    res = resolver.resolve("rishi", identities)
    assert res.status == ResolutionStatus.AMBIGUOUS
    assert res.selected_contact is None
    assert len(res.candidates) == 2


# ==============================================================================
# Scenario F: "lingesa" -> "Lingesaaa 🏋️"
# Character elongation match with emoji -> resolves to "Lingesaaa 🏋️".
# ==============================================================================
def test_scenario_f_lingesa_elongation():
    raw_results = [
        classify_search_result(raw_text="Lingesaaa 🏋️", section="Chats")
    ]
    identities, _ = aggregate_search_results_into_identities(raw_results, target_type="CONTACT")
    resolver = WhatsAppContactResolver()
    res = resolver.resolve("lingesa", identities)
    assert res.status in (ResolutionStatus.RESOLVED, ResolutionStatus.FUZZY_MATCH)
    assert res.selected_contact.display_name == "Lingesaaa 🏋️"


# ==============================================================================
# Scenario G: Lingesaaa file + chat -> resolves chat
# WhatsApp search shows:
#     Chats: Lingesaaa 🏋️
#     Files: Exam Registration Receipt ... pdf • 1 page
# Resolution: File excluded -> resolves to Lingesaaa 🏋️ chat.
# ==============================================================================
def test_scenario_g_lingesa_file_and_chat():
    raw_results = [
        classify_search_result(raw_text="Lingesaaa 🏋️", section="Chats"),
        classify_search_result(raw_text="Exam Registration Receipt ... pdf • 1 page", section="Files")
    ]
    assert raw_results[1].result_type == WhatsAppResultType.FILE
    assert raw_results[1].is_person_candidate is False

    identities, _ = aggregate_search_results_into_identities(raw_results, target_type="CONTACT")
    assert len(identities) == 1
    assert identities[0].display_name == "Lingesaaa 🏋️"

    resolver = WhatsAppContactResolver()
    res = resolver.resolve("lingesa", identities)
    assert res.status in (ResolutionStatus.RESOLVED, ResolutionStatus.FUZZY_MATCH)
    assert res.selected_contact.display_name == "Lingesaaa 🏋️"


# ==============================================================================
# Scenario H: Group row "Lingesaaa 🏋️ is also in this group" -> not a contact candidate
# Must not generate recipient identity when searching for person.
# ==============================================================================
def test_scenario_h_group_snippet_not_a_candidate():
    raw_results = [
        classify_search_result(raw_text="AI ML'28\nLingesaaa 🏋️ is also in this group", section="Groups in common")
    ]
    assert raw_results[0].result_type == WhatsAppResultType.GROUP
    assert raw_results[0].is_person_candidate is False

    identities, _ = aggregate_search_results_into_identities(raw_results, target_type="CONTACT")
    assert len(identities) == 0


# ==============================================================================
# Scenario I & J: Partial token matching
# "rishi" matching "Rishi BIT"
# "john" matching "John Smith"
# ==============================================================================
def test_scenario_i_and_j_token_prefix_matching():
    resolver = WhatsAppContactResolver()

    # I: rishi -> Rishi BIT
    res_i = resolver.resolve("rishi", [ContactIdentity(display_name="Rishi BIT")])
    assert res_i.status == ResolutionStatus.RESOLVED
    assert res_i.selected_contact.display_name == "Rishi BIT"

    # J: john -> John Smith
    res_j = resolver.resolve("john", [ContactIdentity(display_name="John Smith")])
    assert res_j.status == ResolutionStatus.RESOLVED
    assert res_j.selected_contact.display_name == "John Smith"


# ==============================================================================
# Scenario K: Active chat header match -> VERIFIED
# Active chat header matches expected recipient -> send authorized.
# ==============================================================================
def test_scenario_k_active_chat_header_match():
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand = MockUIControl(name="Rishi BIT", control_type="ListItemControl")
    header = MockUIControl(name="Rishi BIT", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")
    sent_msg = MockUIControl(name="Hello from assistant", control_type="TextControl")
    msg_list = MockUIControl(name="msg_list", control_type="ListControl", children=[sent_msg])

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, MockUIControl(name="search_list", control_type="ListControl", children=[cand]), header, composer, send_btn, msg_list]
    )

    automation = WhatsAppAutomation(root_control=root)
    ok, reason, meta = automation.send_message(
        contact_name="rishi",
        message="Hello from assistant",
        recipient_type="NAME"
    )

    assert ok is True
    assert meta["verified"] is True
    assert meta["verification_status"] == "MESSAGE_SEND_VERIFIED"
    assert send_btn.invoked is True


# ==============================================================================
# Scenario L: Active chat header mismatch -> blocks send, CHAT_HEADER_MISMATCH
# Active chat header differs from expected recipient -> hard safety abort.
# ==============================================================================
def test_scenario_l_active_chat_header_mismatch():
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand = MockUIControl(name="Rishi BIT", control_type="ListItemControl")
    header = MockUIControl(name="Someone Else", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, MockUIControl(name="search_list", control_type="ListControl", children=[cand]), header, composer, send_btn]
    )

    automation = WhatsAppAutomation(root_control=root)
    ok, reason, meta = automation.send_message(
        contact_name="rishi",
        message="Hello from assistant",
        recipient_type="NAME"
    )

    assert ok is False
    assert meta["error"] == "CHAT_HEADER_MISMATCH"
    assert meta["verification_status"] in ("CHAT_NOT_VERIFIED", "CHAT_HEADER_MISMATCH")
    assert send_btn.invoked is False
    assert composer.typed_text == ""


# ==============================================================================
# Scenario M: Unverified DB phone -> not used
# contacts.db has unverified phone -> WhatsAppCapability clears phone for NAME requests.
# ==============================================================================
def test_scenario_m_unverified_db_phone_not_used():
    capability = WhatsAppCapability()
    action = AutomationAction(
        action_type="whatsapp_send",
        target="Rishi",
        text="Testing contacts.db safety",
        metadata={
            "recipient_type": "NAME",
            "phone": "+919876543210",
            "phone_source": "demo",
            "phone_verified": False
        }
    )

    # In execute(), phone must be cleared when phone_source is demo / unverified
    with patch.object(WhatsAppAutomation, "send_message") as mock_send:
        mock_send.return_value = (True, "Delivered", {"verified": True, "verification_status": "MESSAGE_SEND_VERIFIED"})
        res = capability.execute(action, AutomationContext())
        assert res.success is True
        mock_send.assert_called_once()
        call_kwargs = mock_send.call_args.kwargs
        assert call_kwargs["requested_phone"] is None
        assert call_kwargs["cached_phone"] is None


# ==============================================================================
# Scenario N: UI resolves contact with phone=None -> UI send proceeds
# Name-based recipient resolves in UI, header matches, no phone needed.
# ==============================================================================
def test_scenario_n_ui_send_proceeds_with_phone_none():
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand = MockUIControl(name="Rishi BIT", control_type="ListItemControl", phone_number=None)
    header = MockUIControl(name="Rishi BIT", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")
    sent_msg = MockUIControl(name="This is Venkata Reddy's assistant speaking", control_type="TextControl")
    msg_list = MockUIControl(name="msg_list", control_type="ListControl", children=[sent_msg])

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[search_box, MockUIControl(name="search_list", control_type="ListControl", children=[cand]), header, composer, send_btn, msg_list]
    )

    automation = WhatsAppAutomation(root_control=root)
    ok, reason, meta = automation.send_message(
        contact_name="rishi",
        message="This is Venkata Reddy's assistant speaking",
        recipient_type="NAME",
        requested_phone=None,
        cached_phone=None
    )

    assert ok is True
    assert meta["verified"] is True
    assert send_btn.invoked is True
    assert meta.get("phone") is None or meta.get("phone") == "<none>"


# ==============================================================================
# Scenario O: Generic WAITING response does not overwrite contact/message
# Resuming generic waiting goal (e.g. confirmation) does not overwrite task details.
# ==============================================================================
def test_scenario_o_generic_waiting_preserves_task_details():
    agent = ExecutiveAgent()
    goal = Goal(
        goal_text="Send message to Rishi BIT",
        plan=[{
            "action": "whatsapp_send",
            "contact": "Rishi BIT",
            "message": "Original important message",
            "phone": None
        }],
        status=GoalStatus.WAITING_CONFIRMATION
    )
    agent.goals[goal.goal_id] = goal

    with patch.object(agent, "_start_goal_execution") as mock_exec:
        res = agent.answer_waiting_goal("yes please proceed", goal_id=goal.goal_id)
        assert res is True
        # Contact and message MUST remain untouched!
        first_task = goal.task_queue[0]
        assert first_task["contact"] == "Rishi BIT"
        assert first_task["message"] == "Original important message"


# ==============================================================================
# Scenario P: Clarification in WAITING_FOR_CONTACT_SELECTION -> only recipient updated
# When user selects candidate (e.g. "Rishi BIT" or "1"), contact is updated,
# message text is strictly preserved.
# ==============================================================================
def test_scenario_p_contact_selection_updates_only_recipient():
    agent = ExecutiveAgent()
    goal = Goal(
        goal_text="Send message to Rishi",
        plan=[{
            "action": "whatsapp_send",
            "contact": "rishi",
            "message": "Keep this message intact!",
            "phone": None
        }],
        status=GoalStatus.WAITING_FOR_CONTACT_SELECTION
    )
    goal.waiting_for = "CONTACT_SELECTION"
    goal.waiting_candidates = ["Rishi BIT", "Rishi Kumar"]
    agent.goals[goal.goal_id] = goal

    with patch.object(agent, "_start_goal_execution") as mock_exec:
        # User selects "1" or "Rishi BIT"
        res = agent.answer_waiting_goal("1", goal_id=goal.goal_id)
        assert res is True
        first_task = goal.task_queue[0]
        assert first_task["contact"] == "Rishi BIT"
        assert first_task["message"] == "Keep this message intact!"
        assert goal.status == "RUNNING"


# ==============================================================================
# Scenario Q: Unrelated user speech -> does not mutate active task
# Background speech while waiting for contact selection is rejected.
# ==============================================================================
def test_scenario_q_unrelated_speech_rejected():
    agent = ExecutiveAgent()
    goal = Goal(
        goal_text="Send message to Rishi",
        plan=[{
            "action": "whatsapp_send",
            "contact": "rishi",
            "message": "Untouched message",
            "phone": None
        }],
        status=GoalStatus.WAITING_FOR_CONTACT_SELECTION
    )
    goal.waiting_for = "CONTACT_SELECTION"
    goal.waiting_candidates = ["Rishi BIT", "Rishi Kumar"]
    agent.goals[goal.goal_id] = goal

    with patch.object(agent, "_start_goal_execution") as mock_exec:
        # Unrelated conversational speech
        unrelated_speech = "and now i'm going to say we're going to go."
        res = agent.answer_waiting_goal(unrelated_speech, goal_id=goal.goal_id)
        assert res is False
        mock_exec.assert_not_called()

        # Goal MUST remain in WAITING_FOR_CONTACT_SELECTION without mutation
        assert goal.status in (GoalStatus.WAITING_FOR_CONTACT_SELECTION, "WAITING_FOR_CONTACT_SELECTION")
        first_task = goal.task_queue[0]
        assert first_task["contact"] == "rishi"
        assert first_task["message"] == "Untouched message"
