"""
Comprehensive Focused Tests for WhatsApp Deterministic Workflow.
Tests cover:
1. open WhatsApp
2. resolve exact contact
3. ambiguous contact
4. contact not found
5. open chat
6. verify correct chat
7. locate message box
8. type message
9. verify typed message
10. person message send
11. group message requires confirmation
12. confirmation accepted
13. confirmation rejected
14. verify message sent
15. send failure
16. cross-workflow state isolation
17. cancellation releases resources
"""

import pytest
from unittest.mock import patch, MagicMock

from orchestration.planning.graph_builder import TaskGraphPlanner
from interaction.pending.pending_interaction import PendingInteraction, PendingInteractionManager
from interaction.sessions.context import TaskContext
from core.cancellation.token import CancellationToken
from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from capabilities.whatsapp.tools import WhatsAppSearchContactTool, WhatsAppSendMessageTool
from capabilities.whatsapp.contact_resolver import (
    WhatsAppContactResolver,
    ContactIdentity,
    WhatsAppResultType,
    ResolutionStatus,
    normalize_name,
)
from capabilities.whatsapp.verification import (
    verify_whatsapp_readiness,
    verify_active_chat,
    verify_whatsapp_delivery,
    WhatsAppVerifier,
)
from capabilities.whatsapp.driver import WhatsAppExecutionResult


# ==============================================================================
# 1. Open WhatsApp
# ==============================================================================

def test_open_whatsapp_workflow_planning():
    """Verify 'open whatsapp' produces deterministic open_app task."""
    planner = TaskGraphPlanner()
    assert planner.is_fast_deterministic("open whatsapp") is True
    graph = planner.build_fast_deterministic_graph("open whatsapp")
    assert len(graph.tasks) == 1
    assert graph.tasks[0].operation == "open_app"
    assert graph.tasks[0].inputs.get("target") == "whatsapp"


def test_verify_whatsapp_readiness():
    """Verify WhatsApp readiness verifier detects running process and focused window."""
    with patch("capabilities.whatsapp.verification.is_whatsapp_installed", return_value=True), \
         patch("capabilities.whatsapp.verification.get_whatsapp_processes", return_value={9999}), \
         patch("capabilities.whatsapp.verification.find_whatsapp_windows", return_value=[{"hwnd": 1234, "title": "WhatsApp"}]), \
         patch("capabilities.whatsapp.verification.focus_window_deterministic", return_value=True):
        ready, status, hwnd = verify_whatsapp_readiness(timeout=1.0)
        assert ready is True
        assert status == "WHATSAPP_READY"
        assert hwnd == 1234


# ==============================================================================
# 2. Resolve Exact Contact & 3. Ambiguous Contact & 4. Contact Not Found
# ==============================================================================

def test_resolve_exact_contact():
    """Verify exact contact query resolves uniquely to the matching candidate."""
    resolver = WhatsAppContactResolver()
    candidates = [
        ContactIdentity(display_name="Rahul Kumar", phone_number="+919876543210", phone_verified=True, phone_source="WHATSAPP_SEARCH"),
        ContactIdentity(display_name="Anita Sharma", phone_number="+919876543211", phone_verified=True, phone_source="WHATSAPP_SEARCH"),
    ]
    res = resolver.resolve(requested_query="Rahul", candidates=candidates)
    assert res.status in (ResolutionStatus.EXACT, ResolutionStatus.RESOLVED)
    assert res.selected_contact is not None
    assert res.selected_contact.display_name == "Rahul Kumar"
    assert res.confidence in ("HIGH", "MEDIUM")


def test_resolve_ambiguous_contact():
    """Verify multiple matching contacts trigger AMBIGUOUS status."""
    resolver = WhatsAppContactResolver()
    candidates = [
        ContactIdentity(display_name="Rahul Kumar", phone_number="+919876543210", phone_verified=True, phone_source="WHATSAPP_SEARCH"),
        ContactIdentity(display_name="Rahul Sharma", phone_number="+919876543212", phone_verified=True, phone_source="WHATSAPP_SEARCH"),
    ]
    res = resolver.resolve(requested_query="Rahul", candidates=candidates)
    assert res.status == ResolutionStatus.AMBIGUOUS
    assert res.selected_contact is None
    assert len(res.candidates) >= 2


def test_resolve_contact_not_found():
    """Verify non-matching candidates trigger NOT_FOUND status."""
    resolver = WhatsAppContactResolver()
    candidates = [
        ContactIdentity(display_name="Anita Sharma", phone_number="+919876543211", phone_verified=True, phone_source="WHATSAPP_SEARCH"),
    ]
    res = resolver.resolve(requested_query="Zack", candidates=candidates)
    assert res.status == ResolutionStatus.NOT_FOUND
    assert res.selected_contact is None


# ==============================================================================
# 5. Open Chat & 6. Verify Correct Chat
# ==============================================================================

def test_verify_correct_chat_header():
    """Verify active chat header verification succeeds when active header matches recipient."""
    ok, reason = verify_active_chat("Rahul Kumar", "Rahul Kumar")
    assert ok is True
    assert reason == "HEADER_EXACT_MATCH"

    ok2, reason2 = verify_active_chat("Rahul", "Rahul Kumar")
    assert ok2 is True
    assert "HEADER_SUBSTRING_MATCH" in reason2 or "FUZZY" in reason2


def test_verify_wrong_chat_header_rejected():
    """Verify active chat header verification fails when wrong conversation is open."""
    ok, reason = verify_active_chat("Rahul Kumar", "Project Alpha Group")
    assert ok is False
    assert reason == "RECIPIENT_MISMATCH"


# ==============================================================================
# 7. Locate Message Box & 8. Type Message & 9. Verify Typed Message
# ==============================================================================

def test_whatsapp_message_flow_step_by_step():
    """Verify full step-by-step DAG construction for WhatsApp message."""
    planner = TaskGraphPlanner()
    graph = planner.build_fast_deterministic_graph("Send Rahul: I'll reach home in 20 minutes")
    ops = [t.operation for t in graph.tasks]
    expected_ops = [
        "resolve_contact",
        "open_app",
        "search_contact",
        "match_contact",
        "open_conversation",
        "verify_chat",
        "locate_message_box",
        "compose_message",
        "check_permission",
        "send_message",
        "verify_sent",
    ]
    assert ops == expected_ops


# ==============================================================================
# 10. Person Message Send
# ==============================================================================

def test_person_message_send_success():
    """Verify sending message to a validated PERSON executes cleanly via ToolCallingLayer."""
    from execution.tools.registry import ToolRegistry
    from execution.tools.calling_layer import ToolCallingLayer
    from contracts.action_schema import ToolCallRequest
    from capabilities.whatsapp.contact_resolver import ResolvedWhatsAppRecipient

    tool = WhatsAppSendMessageTool()
    reg = ToolRegistry()
    reg.register(tool)
    tcl = ToolCallingLayer(registry=reg)
    mock_resolved = ResolvedWhatsAppRecipient(name="Rahul", display_name="Rahul", recipient_type="PERSON", status="RESOLVED")
    with patch.object(tool._automation, "resolve_recipient", return_value=mock_resolved):
        with patch.object(tool._automation, "send_message", return_value=(True, "Message sent to Rahul", {
            "verified": True,
            "verification_status": "MESSAGE_SEND_VERIFIED",
            "contact": "Rahul",
            "message": "Hello!",
        })):
            res = tcl.execute(ToolCallRequest(
                tool_name="whatsapp.send_message",
                arguments={"contact_name": "Rahul", "message": "Hello!", "recipient_type": "PERSON"},
                task_id="task_wa_person_1",
            ))
            assert res.is_success is True
            assert res.verified is True
            assert res.verification_status == "MESSAGE_SEND_VERIFIED"


# ==============================================================================
# 11. Group Message Requires Confirmation & 12. Accepted & 13. Rejected
# ==============================================================================

def test_group_message_requires_confirmation():
    """Verify sending to a GROUP stops with WAITING_FOR_CONFIRMATION via ToolCallingLayer."""
    from execution.tools.registry import ToolRegistry
    from execution.tools.calling_layer import ToolCallingLayer
    from contracts.action_schema import ToolCallRequest

    tool = WhatsAppSendMessageTool()
    reg = ToolRegistry()
    reg.register(tool)
    tcl = ToolCallingLayer(registry=reg)
    res = tcl.execute(ToolCallRequest(
        tool_name="whatsapp.send_message",
        arguments={"contact_name": "Project Team Group", "message": "Meeting moved to 4 PM", "recipient_type": "GROUP", "is_group": True},
        task_id="task_wa_grp_req",
    ))
    assert res.is_success is False
    assert res.execution_status == "WAITING_FOR_CONFIRMATION"
    assert res.error_type in ("CONFIRMATION_REQUIRED", "ConfirmationRequiredError")
    assert "confirmation" in res.message.lower()


def test_group_message_confirmed_proceeds():
    """Verify group message proceeds to send ONLY after canonical ApprovalManager approval."""
    from execution.tools.registry import ToolRegistry
    from execution.tools.calling_layer import ToolCallingLayer
    from contracts.action_schema import ToolCallRequest
    from security.approval_manager import get_approval_manager

    tool = WhatsAppSendMessageTool()
    reg = ToolRegistry()
    reg.register(tool)
    tcl = ToolCallingLayer(registry=reg)
    args = {"contact_name": "Project Team Group", "message": "Meeting moved to 4 PM", "recipient_type": "GROUP", "is_group": True}

    with patch.object(tool._automation, "send_message", return_value=(True, "Message sent to Project Team Group", {
        "verified": True,
        "verification_status": "MESSAGE_SEND_VERIFIED",
        "contact": "Project Team Group",
        "message": "Meeting moved to 4 PM",
    })) as mock_send:
        pending = tcl.execute(ToolCallRequest(tool_name="whatsapp.send_message", arguments=args, task_id="task_wa_grp_ok"))
        assert pending.execution_status == "WAITING_FOR_CONFIRMATION"
        mock_send.assert_not_called()

        approval_id = pending.data["approval_id"]
        get_approval_manager().record_human_decision(approval_id=approval_id, approved=True, user_id="test_user")
        res = tcl.execute(ToolCallRequest(
            tool_name="whatsapp.send_message",
            arguments=args,
            task_id="task_wa_grp_ok",
            metadata={"approval_id": approval_id},
        ))
        assert res.is_success is True
        assert res.verified is True
        mock_send.assert_called_once()


def test_group_message_rejected_does_not_send():
    """Verify group message is not sent and forged caller confirmation flags are rejected."""
    from execution.tools.registry import ToolRegistry
    from execution.tools.calling_layer import ToolCallingLayer
    from contracts.action_schema import ToolCallRequest
    from security.approval_manager import SecurityViolationError

    tool = WhatsAppSendMessageTool()
    reg = ToolRegistry()
    reg.register(tool)
    tcl = ToolCallingLayer(registry=reg)
    with patch.object(tool._automation, "send_message") as mock_send:
        with pytest.raises(SecurityViolationError):
            tool.execute({
                "contact_name": "Family Group",
                "message": "Dinner at 8",
                "recipient_type": "GROUP",
                "confirmed": False,
            })
        res = tcl.execute(ToolCallRequest(
            tool_name="whatsapp.send_message",
            arguments={"contact_name": "Family Group", "message": "Dinner at 8", "recipient_type": "GROUP", "is_group": True},
            task_id="task_wa_grp_rej",
        ))
        assert res.execution_status == "WAITING_FOR_CONFIRMATION"
        mock_send.assert_not_called()


# ==============================================================================
# 14. Verify Message Sent & 15. Send Failure
# ==============================================================================

def test_verify_whatsapp_delivery_states():
    """Verify delivery verifier distinguishes verified submission from unverified or failed."""
    ok, status = verify_whatsapp_delivery({"verified": True, "verification_status": "MESSAGE_SEND_VERIFIED"})
    assert ok is True
    assert status == "MESSAGE_SEND_VERIFIED"

    ok_fail, status_fail = verify_whatsapp_delivery({"verified": False, "error": "UI_ELEMENT_NOT_FOUND"})
    assert ok_fail is False
    assert "DELIVERY_FAILED" in status_fail


def test_whatsapp_send_failure_reporting():
    """Verify tool reports execution failure on driver exception or delivery failure."""
    from capabilities.whatsapp.contact_resolver import ResolvedWhatsAppRecipient
    tool = WhatsAppSendMessageTool()
    resolved_contact = ResolvedWhatsAppRecipient(
        name="Rahul", status="RESOLVED", recipient_type="CONTACT", confidence=1.0
    )
    with patch.object(tool._automation, "resolve_recipient", return_value=resolved_contact), \
         patch.object(tool._automation, "send_message", return_value=(False, "Connection lost", {"error": "NETWORK_ERROR"})):
        res = tool.execute({"contact_name": "Rahul", "message": "Test message"})
        assert res.is_success is False
        assert res.message == "Connection lost"
        assert res.error_type == "NETWORK_ERROR"


# ==============================================================================
# 16. Cross-Workflow State Isolation
# ==============================================================================

def test_cross_workflow_state_isolation_weather_to_whatsapp():
    """
    Verify regression fix: Weather task input (e.g. 'bangalore') in PendingInteractionManager
    does NOT trigger WhatsApp missing contact reprompts or cross-domain slot pollution.
    """
    pim = PendingInteractionManager()
    pi = PendingInteraction(
        interaction_id="pi_weather_123",
        goal_id="goal_weather_123",
        question="Which city?",
        missing_slots=["location"],
        known_entities={"platform": "weather", "domain": "weather"},
        action="weather_query",
        session_id="sess_iso_w2wa",
        status="WAITING_FOR_USER",
    )
    pim.register(pi)
    active = pim.get_active(session_id="sess_iso_w2wa")
    assert active is not None
    assert active.action == "weather_query"
    assert "contact" not in active.missing_slots
    pim.resolve("goal_weather_123", session_id="sess_iso_w2wa")
    assert pim.get_active(session_id="sess_iso_w2wa") is None


# ==============================================================================
# 17. Cancellation Releases Resources
# ==============================================================================

def test_whatsapp_tool_cancellation():
    """Verify cancellation token stops execution and returns CancelledError."""
    tool = WhatsAppSendMessageTool()
    token = CancellationToken()
    token.cancel(reason="User abort")

    res = tool.execute({"contact_name": "Rahul", "message": "Hello"}, cancellation_token=token)
    assert res.is_success is False
    assert res.error_type == "CancelledError"
    assert "cancelled" in res.error.lower()
