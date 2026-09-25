"""
Regression tests for WhatsApp Recipient Integrity.
Guarantees the Hard Invariant:
    requested_identity == resolved_identity == selected_identity == verified_identity
A request for 'rishi' must NEVER send to 'Rakshita H R'.
"""

import pytest
from unittest.mock import MagicMock, patch

from services.automation.whatsapp_automation import (
    WhatsAppAutomation,
    MockUIControl,
    WhatsAppState,
)
from services.automation.whatsapp_contact_resolver import (
    WhatsAppContactResolver,
    ContactIdentity,
    ResolutionStatus,
    check_recipient_integrity,
)
from automation.whatsapp_capability import WhatsAppCapability


# ==============================================================================
# Exact Reproduction Scenario
# "send message to rishi about yourself" -> must NOT send to "Rakshita H R"
# ==============================================================================
def test_regression_rishi_cannot_send_to_rakshita():
    """
    Direct reproduction of the production bug:
    User requests 'rishi', but WhatsApp UI search contains 'Rakshita H R'.
    Resolver and Automation MUST reject this candidate and NEVER send.
    """
    resolver = WhatsAppContactResolver()
    rakshita = ContactIdentity(display_name="Rakshita H R")
    res = resolver.resolve(requested_query="rishi", candidates=[rakshita])

    # 1. Resolver must NOT score 'Rakshita H R' as an EXACT or valid match for 'rishi'
    assert res.status == ResolutionStatus.NOT_FOUND, f"Expected NOT_FOUND but got {res.status}"
    assert res.selected_contact is None or res.selected_contact.display_name != "Rakshita H R"

    # 2. Automation must NOT send to 'Rakshita H R'
    search_box = MockUIControl(name="Search", control_type="EditControl")
    rakshita_cand = MockUIControl(name="Rakshita H R", control_type="ListItemControl")
    header = MockUIControl(name="Rakshita H R", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[
            search_box,
            MockUIControl(name="search_list", control_type="ListControl", children=[rakshita_cand]),
            header,
            composer,
            send_btn,
        ],
    )

    automation = WhatsAppAutomation(root_control=root)
    ok, reason, meta = automation.send_message(
        contact_name="rishi",
        message="about yourself",
        recipient_type="NAME"
    )

    assert ok is False
    assert meta["error"] in ("CONTACT_NOT_FOUND", "RECIPIENT_MISMATCH")
    assert send_btn.invoked is False
    assert composer.typed_text == ""


# ==============================================================================
# Test 1: Exact unique contact match -> allowed
# ==============================================================================
def test_1_exact_unique_contact_match_allowed():
    """Exact unique contact match -> send allowed and verified."""
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand = MockUIControl(name="Rishi", control_type="ListItemControl")
    header = MockUIControl(name="Rishi", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[
            search_box,
            MockUIControl(name="search_list", control_type="ListControl", children=[cand]),
            header,
            composer,
            send_btn,
        ],
    )

    automation = WhatsAppAutomation(root_control=root)
    with patch.object(automation, "_verify_last_sent_message", return_value=True):
        ok, reason, meta = automation.send_message(
            contact_name="rishi",
            message="Hello Rishi",
            recipient_type="NAME"
        )

    assert ok is True
    assert meta["contact"] == "Rishi"
    assert meta["verified"] is True
    assert send_btn.invoked is True
    assert composer.typed_text == "Hello Rishi"


# ==============================================================================
# Test 2: Exact unique group match -> allowed
# ==============================================================================
def test_2_exact_unique_group_match_allowed():
    """Exact unique group match -> send allowed and verified."""
    search_box = MockUIControl(name="Search", control_type="EditControl")
    grp_cand = MockUIControl(name="Family Group", control_type="ListItemControl")
    header = MockUIControl(name="Family Group", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[
            search_box,
            MockUIControl(name="search_list", control_type="ListControl", children=[grp_cand]),
            header,
            composer,
            send_btn,
        ],
    )

    automation = WhatsAppAutomation(root_control=root)
    with patch.object(automation, "_verify_last_sent_message", return_value=True):
        ok, reason, meta = automation.send_message(
            contact_name="Family Group",
            message="Hello everyone",
            recipient_type="GROUP"
        )

    assert ok is True
    assert meta["contact"] == "Family Group"
    assert send_btn.invoked is True
    assert composer.typed_text == "Hello everyone"


# ==============================================================================
# Test 3: Multiple possible matches -> AMBIGUOUS_CONTACT, no send
# ==============================================================================
def test_3_multiple_possible_matches_ambiguous_no_send():
    """Multiple candidate matches for ambiguous query -> AMBIGUOUS_CONTACT, no send."""
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand1 = MockUIControl(name="Alex Morgan", control_type="ListItemControl")
    cand2 = MockUIControl(name="Alex Smith", control_type="ListItemControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[
            search_box,
            MockUIControl(name="search_list", control_type="ListControl", children=[cand1, cand2]),
            composer,
            send_btn,
        ],
    )

    automation = WhatsAppAutomation(root_control=root)
    ok, reason, meta = automation.send_message(
        contact_name="Alex",
        message="Hey Alex",
        recipient_type="NAME"
    )

    assert ok is False
    assert meta["error"] == "AMBIGUOUS_CONTACT"
    assert meta["verification_status"] == "AMBIGUOUS"
    assert send_btn.invoked is False
    assert composer.typed_text == ""


# ==============================================================================
# Test 4: No match -> CONTACT_NOT_FOUND, no send
# ==============================================================================
def test_4_no_match_contact_not_found_no_send():
    """Search returns no candidates -> CONTACT_NOT_FOUND, no send."""
    search_box = MockUIControl(name="Search", control_type="EditControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[
            search_box,
            MockUIControl(name="search_list", control_type="ListControl", children=[]),
            composer,
            send_btn,
        ],
    )

    automation = WhatsAppAutomation(root_control=root)
    ok, reason, meta = automation.send_message(
        contact_name="NonExistentPerson",
        message="Hello",
        recipient_type="NAME"
    )

    assert ok is False
    assert meta["error"] == "CONTACT_NOT_FOUND"
    assert send_btn.invoked is False
    assert composer.typed_text == ""


# ==============================================================================
# Test 5: Search result differs from requested recipient -> RECIPIENT_MISMATCH, no send
# ==============================================================================
def test_5_search_result_differs_recipient_mismatch_no_send():
    """Search produces a contact that differs from requested recipient -> RECIPIENT_MISMATCH, no send."""
    search_box = MockUIControl(name="Search", control_type="EditControl")
    # Suppose candidate is 'John' but requested recipient is 'rishi'
    cand = MockUIControl(name="John Doe", control_type="ListItemControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[
            search_box,
            MockUIControl(name="search_list", control_type="ListControl", children=[cand]),
            composer,
            send_btn,
        ],
    )

    automation = WhatsAppAutomation(root_control=root)
    ok, reason, meta = automation.send_message(
        contact_name="rishi",
        message="Hello",
        recipient_type="NAME"
    )

    assert ok is False
    assert meta["error"] in ("RECIPIENT_MISMATCH", "CONTACT_NOT_FOUND")
    assert send_btn.invoked is False
    assert composer.typed_text == ""


# ==============================================================================
# Test 6: Existing/stale WhatsApp chat is open -> must not be treated as valid recipient
# ==============================================================================
def test_6_stale_open_chat_not_treated_as_valid_recipient():
    """
    WhatsApp already has a chat open with 'Rakshita H R'.
    User requests 'rishi'.
    Search finds candidate 'Rishi', but clicking fails to open or header stays 'Rakshita H R'.
    The stale open chat must NOT satisfy the send operation -> blocks send!
    """
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand = MockUIControl(name="Rishi", control_type="ListItemControl")
    # Header shows stale chat 'Rakshita H R'
    header = MockUIControl(name="Rakshita H R", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[
            search_box,
            MockUIControl(name="search_list", control_type="ListControl", children=[cand]),
            header,
            composer,
            send_btn,
        ],
    )

    automation = WhatsAppAutomation(root_control=root)
    ok, reason, meta = automation.send_message(
        contact_name="rishi",
        message="Hello Rishi",
        recipient_type="NAME"
    )

    assert ok is False
    assert meta["error"] == "CHAT_HEADER_MISMATCH"
    assert meta["verification_status"] == "CHAT_NOT_VERIFIED"
    assert send_btn.invoked is False
    assert composer.typed_text == ""


# ==============================================================================
# Test 7: Verification identifies a different recipient -> operation is FAILURE
# ==============================================================================
def test_7_post_send_recipient_verification_fails_on_mismatch():
    """
    If post-send header verification detects the active chat is not the requested recipient,
    the operation MUST be marked FAILURE with RECIPIENT_MISMATCH.
    """
    search_box = MockUIControl(name="Search", control_type="EditControl")
    cand = MockUIControl(name="Rishi", control_type="ListItemControl")
    header = MockUIControl(name="Rishi", control_type="HeaderControl")
    composer = MockUIControl(name="Type a message", control_type="EditControl")
    send_btn = MockUIControl(name="Send", control_type="ButtonControl")

    root = MockUIControl(
        name="WhatsApp Root",
        control_type="PaneControl",
        children=[
            search_box,
            MockUIControl(name="search_list", control_type="ListControl", children=[cand]),
            header,
            composer,
            send_btn,
        ],
    )

    automation = WhatsAppAutomation(root_control=root)
    # Simulate post-send header changing unexpectedly to 'Someone Else'
    original_get_header = automation._get_active_chat_header_title
    call_count = [0]

    def mock_get_header(ctrl):
        call_count[0] += 1
        if call_count[0] == 1:
            return "Rishi"  # Pre-send check passes
        return "Someone Else"  # Post-send check finds wrong recipient!

    with patch.object(automation, "_get_active_chat_header_title", side_effect=mock_get_header), \
         patch.object(automation, "_verify_last_sent_message", return_value=True):
        ok, reason, meta = automation.send_message(
            contact_name="rishi",
            message="Hello",
            recipient_type="NAME"
        )

    assert ok is False
    assert meta["error"] == "RECIPIENT_MISMATCH"
    assert meta["verification_status"] == "RECIPIENT_MISMATCH"


# ==============================================================================
# Test 8: phone=None or missing recipient identity -> NEVER send
# ==============================================================================
def test_8_missing_recipient_identity_never_sends():
    """Missing both contact_name and phone -> immediate rejection, never send."""
    automation = WhatsAppAutomation()
    ok, reason, meta = automation.send_message(
        contact_name="",
        message="Hello",
        requested_phone=None
    )

    assert ok is False
    assert meta["error"] in ("INVALID_RECIPIENT", "INVALID_CONTACT")

    from automation.desktop_automation_router import AutomationAction, AutomationContext
    capability = WhatsAppCapability()
    action = AutomationAction(
        action_type="whatsapp_send",
        target="",
        text="Hello",
        metadata={"contact": "", "message": "Hello", "phone": None}
    )
    res = capability.execute(action, AutomationContext())
    assert res.success is False
    assert res.error_type in ("INVALID_TARGET", "INVALID_RECIPIENT", "UNKNOWN_CONTACT")


# ==============================================================================
# Test 9: TailCallback recipient integrity check
# ==============================================================================
def test_9_tail_callback_recipient_integrity_override():
    """
    When TailCallback receives a late worker result for whatsapp_send where
    the recipient does not match requested contact, it MUST override late success to FAILURE.
    """
    from core.executive_agent import ExecutiveAgent, Goal
    from core.event_bus import EventBus

    agent = ExecutiveAgent()
    goal = Goal(goal_id="test_goal_1", goal_text="send message to rishi about yourself")
    goal.task_queue = ["whatsapp_send contact=rishi message=about yourself"]

    worker = MagicMock()
    worker.join = MagicMock()

    # Worker mistakenly returned late success for 'Rakshita H R'
    result_container = {
        "res": {
            "success": True,
            "status": "COMPLETED",
            "contact": "Rakshita H R",
            "message": "about yourself",
            "verified": True,
            "verification_status": "MESSAGE_SEND_VERIFIED",
        }
    }

    lock = MagicMock()
    lock.release = MagicMock()

    agent._run_tail_callback(
        goal=goal,
        worker_thread=worker,
        result_container=result_container,
        acquired_locks=[lock],
        tracking_task_str="whatsapp_send contact=rishi message=about yourself",
        action_name="whatsapp_send",
        params={"contact": "rishi", "message": "about yourself"}
    )

    # Goal must be FAILED, NOT COMPLETED!
    assert goal.status == "FAILED"
    assert len(goal.failed_tasks) > 0
    last_res = goal.execution_results[-1]
    assert last_res["success"] is False
    assert last_res["error"] == "RECIPIENT_MISMATCH"
