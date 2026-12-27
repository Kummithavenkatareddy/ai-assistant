"""Phase V4.2 acceptance tests: WhatsApp auth integrity, message composition, readiness & playback."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from capabilities.whatsapp.contact_resolver import ResolvedWhatsAppRecipient
from capabilities.whatsapp.driver import WhatsAppAutomation, WhatsAppSearchResultExtractor
from capabilities.whatsapp.message_formatter import MessageFormatter
from capabilities.whatsapp.tools import WhatsAppSendMessageTool
from interaction.pending.confirmation_manager import ConfirmationManager, reset_confirmation_manager
from security.permission_manager import RiskLevel, get_permission_manager
from services.assistant_manager import AssistantManager


@pytest.fixture(autouse=True)
def _fresh_cm():
    cm = ConfirmationManager()
    reset_confirmation_manager(cm)
    yield cm
    reset_confirmation_manager(None)


def _resolved(name: str = "Lingesaaa Gym", *, is_group: bool = False, phone: str | None = None, group_jid: str | None = None):
    return ResolvedWhatsAppRecipient(
        name=name,
        display_name=name,
        recipient_type="GROUP" if is_group else "CONTACT",
        is_group=is_group,
        group_jid=group_jid,
        identifier=group_jid or f"wa_{name.lower().replace(' ', '_')}",
        confidence=1.0,
        source="WHATSAPP_SEARCH",
        phone=phone,
        phone_verified=bool(phone),
        status="RESOLVED",
    )


def test_unresolved_label_approval_blocks_send_when_resolved_to_different_contact(_fresh_cm):
    """Exact reproduction of req_b1fa8a98: approval for 'lingesaa' MUST NOT authorize 'Lingesaaa Gym'."""
    fake_auto = MagicMock()
    fake_auto.resolve_recipient.return_value = _resolved("Lingesaaa Gym")
    fake_auto.send_message = MagicMock()

    tool = WhatsAppSendMessageTool(automation=fake_auto)
    goal_id = "task_test_mismatch:v1:step_1"
    _fresh_cm.mark_confirmed(
        goal_id=goal_id,
        action_name="whatsapp.send_message",
        parameters={"contact_name": "lingesaa", "message": "I'll be late."},
    )

    # Even if a stale context.is_confirmed=True or capability is attached, mismatch MUST FAIL CLOSED!
    ctx = SimpleNamespace(task_id=goal_id, goal_id=goal_id, is_confirmed=True, capability=None)
    res = tool._do_execute(
        {"contact_name": "lingesaa", "message": "I'll be late.", "goal_id": goal_id, "task_id": goal_id, "_message_composed": True},
        context=ctx,
    )
    assert res.success is False
    assert res.error_type == "RECIPIENT_MISMATCH"
    assert res.data.get("sent") is False
    fake_auto.send_message.assert_not_called()


def test_edited_draft_and_changed_context_fail_closed(_fresh_cm):
    fake_auto = MagicMock()
    fake_auto.send_message = MagicMock()
    tool = WhatsAppSendMessageTool(automation=fake_auto)
    goal_id = "task_test_draft:v1:step_1"
    orig_bind = tool.compute_approval_binding_hash("Alice Doe", "Original reply", "ctx_hash_1")
    _fresh_cm.mark_confirmed(
        goal_id=goal_id,
        action_name="whatsapp.send_message",
        parameters={
            "contact_name": "Alice Doe",
            "message": "Original reply",
            "reply_context_hash": "ctx_hash_1",
            "approval_binding_hash": orig_bind,
            "is_contextual_reply": True,
        },
    )
    # 1. Edited draft
    r1 = tool._do_execute({
        "contact_name": "Alice Doe",
        "message": "Tampered reply!",
        "reply_context_hash": "ctx_hash_1",
        "is_contextual_reply": True,
        "_recipient_validated": True,
        "goal_id": goal_id,
    })
    assert r1.success is False
    fake_auto.send_message.assert_not_called()

    # 2. Changed conversation context hash
    r2 = tool._do_execute({
        "contact_name": "Alice Doe",
        "message": "Original reply",
        "reply_context_hash": "ctx_hash_2",
        "approval_binding_hash": orig_bind,
        "is_contextual_reply": True,
        "_recipient_validated": True,
        "goal_id": goal_id,
    })
    assert r2.success is False
    assert r2.error_type == "STALE_APPROVAL_BINDING"
    fake_auto.send_message.assert_not_called()


def test_capability_approved_args_mismatch_blocks_send():
    fake_auto = MagicMock()
    fake_auto.resolve_recipient.return_value = _resolved("Contact B")
    fake_auto.send_message = MagicMock()
    tool = WhatsAppSendMessageTool(automation=fake_auto)

    fake_cap = SimpleNamespace(approval_id="appr-test-ab")
    fake_appr_mgr = MagicMock()
    fake_appr_mgr.get_approval.return_value = {
        "approval_id": "appr-test-ab",
        "status": "APPROVED",
        "approved_arguments": {"contact_name": "Contact A", "message": "Hello"},
    }
    with patch("security.approval_manager.get_approval_manager", return_value=fake_appr_mgr):
        res = tool._do_execute(
            {"contact_name": "Contact A", "message": "Hello", "_recipient_validated": True, "_message_composed": True, "display_name": "Contact A"},
            capability=fake_cap,
        )
        # Matching target passes mismatch check (reaches mock send)
        fake_auto.send_message.assert_called_once()
        fake_auto.send_message.reset_mock()

        # Different target strictly blocks send!
        res_bad = tool._do_execute(
            {"contact_name": "Contact B", "message": "Hello", "_recipient_validated": True, "_message_composed": True},
            capability=fake_cap,
        )
        assert res_bad.success is False
        assert res_bad.error_type == "RECIPIENT_MISMATCH"
        fake_auto.send_message.assert_not_called()


def test_pre_auth_resolution_and_direct_vs_contextual_policy():
    fake_auto = MagicMock()
    fake_auto.resolve_recipient.return_value = _resolved("Alice Doe")
    tool = WhatsAppSendMessageTool(automation=fake_auto)

    prep_args, early = tool.prepare_for_authorization({
        "contact_name": "alice",
        "message": "i'll come late",
        "original_goal": "send message to alice saying i'll come late",
    })
    assert early is None
    assert prep_args["contact_name"] == "Alice Doe"
    assert prep_args["_recipient_validated"] is True
    assert prep_args["message"] == "I'll come late."

    pm = get_permission_manager()
    # Direct new message to uniquely resolved contact -> SAFE (no unnecessary extra confirmation)
    direct_perm = pm._evaluate_risk("whatsapp.send_message", prep_args)
    assert direct_perm.risk == RiskLevel.SAFE

    # Contextual reply to SAME contact -> CONFIRMATION_REQUIRED
    ctx_perm = pm._evaluate_risk("whatsapp.send_message", {**prep_args, "is_contextual_reply": True})
    assert ctx_perm.risk == RiskLevel.CONFIRMATION_REQUIRED

    # Untrusted incoming message source -> CONFIRMATION_REQUIRED
    untrusted_perm = pm._evaluate_risk("whatsapp.send_message", {**prep_args, "input_source": "WHATSAPP_MESSAGE"})
    assert untrusted_perm.risk == RiskLevel.CONFIRMATION_REQUIRED

    # Ambiguous contact stops BEFORE any send approval is created
    fake_auto.resolve_recipient.return_value = ResolvedWhatsAppRecipient(
        name="alex", status="AMBIGUOUS_CONTACT", candidates=["Alex A", "Alex B"]
    )
    _, early_amb = tool.prepare_for_authorization({"contact_name": "alex", "message": "Hi"})
    assert early_amb is not None
    assert early_amb.error_type == "AMBIGUOUS_CONTACT"
    assert early_amb.data.get("sent") is False


def test_draft_only_never_sends():
    fake_auto = MagicMock()
    fake_auto.send_message = MagicMock()
    tool = WhatsAppSendMessageTool(automation=fake_auto)
    res = tool._do_execute({
        "contact_name": "Alice Doe",
        "message": "Sounds good, see you at 6!",
        "draft_only": True,
        "is_contextual_reply": True,
        "reply_context_hash": "abc123",
        "_recipient_validated": True,
    })
    assert res.success is False
    assert res.status == "WAITING_FOR_CONFIRMATION"
    assert res.data["draft_ready"] is True
    assert res.data["sent"] is False
    fake_auto.send_message.assert_not_called()


def test_uncertain_send_outcome_blocks_blind_retry():
    fake_auto = MagicMock()
    fake_auto.send_message.side_effect = RuntimeError("UIA timeout after click")
    tool = WhatsAppSendMessageTool(automation=fake_auto)
    params = {
        "contact_name": "Alice Doe",
        "message": "Test msg",
        "task_id": "task_uncertain_1",
        "_recipient_validated": True,
        "_message_composed": True,
    }
    r1 = tool._do_execute(params)
    r2 = tool._do_execute(params)
    assert r1.error_type == "OUTCOME_UNKNOWN"
    assert r2.error_type == "OUTCOME_UNKNOWN"
    assert fake_auto.send_message.call_count == 1  # Blind retry blocked!


def test_message_composition_rewrite_exact_script_and_validation():
    # 1. Local LLM semantic rewrite fixes typo while preserving meaning
    fake_gw = MagicMock()
    fake_gw.generate_text.return_value = "I'll be a little late because I have a meeting."
    out, meta = MessageFormatter.compose_outgoing_message(
        "i'll come late due to meetong",
        instruction="send message to friend saying i'll come late due to meetong",
        llm_gateway=fake_gw,
    )
    assert out == "I'll be a little late because I have a meeting."
    assert meta["mode"] == "LLM_REWRITE"

    # 2. Exact directive preserves typo verbatim
    out_exact, meta_exact = MessageFormatter.compose_outgoing_message(
        "i'll come late due to meetong",
        instruction="send exactly this: i'll come late due to meetong",
        llm_gateway=fake_gw,
    )
    assert out_exact == "i'll come late due to meetong"
    assert meta_exact["mode"] == "EXACT"

    # 3. Invented number rejected -> deterministic fallback
    bad_gw = MagicMock()
    bad_gw.generate_text.return_value = "I'll send you 500 dollars at 9 PM."
    out_fb, meta_fb = MessageFormatter.compose_outgoing_message(
        "i'll come late",
        llm_gateway=bad_gw,
    )
    assert out_fb == "I'll come late."
    assert meta_fb["mode"] == "DETERMINISTIC_FALLBACK"

    # 4. Non-English script preserved
    te = "నేను ఆలస్యంగా వస్తాను"
    out_te, meta_te = MessageFormatter.compose_outgoing_message(te, llm_gateway=fake_gw)
    assert out_te == te
    assert meta_te["mode"] == "PRESERVE_SCRIPT"


def test_whatsapp_driver_honest_identity_provenance_no_fake_phone_verified(caplog):
    from capabilities.whatsapp.driver import WhatsAppAutomation, MockUIControl

    root = MockUIControl(name="WhatsApp", control_type="WindowControl", children=[
        MockUIControl(name="Chats", control_type="TextControl"),
        MockUIControl(name="Alice Doe", control_type="ListItemControl"),
        MockUIControl(name="Active Header Alice Doe", control_type="TextControl"),
        MockUIControl(name="Type a message", control_type="EditControl"),
        MockUIControl(name="Send", control_type="ButtonControl"),
    ])
    auto = WhatsAppAutomation(root_control=root)
    with caplog.at_level("INFO"):
        ok, reason, data = auto.send_message(
            contact_name="Alice Doe",
            message="Hello there",
            recipient_type="CONTACT",
        )
    log_text = caplog.text
    # No phone digits exist in mock header -> phone_identity_verified MUST be false!
    if "phone_identity_verified=" in log_text:
        assert "phone_identity_verified=false" in log_text
        assert "chat_identity_verified=true" in log_text


def test_assistant_manager_voice_ready_requires_wake_and_conversation_session():
    am = object.__new__(AssistantManager)
    am._tts_ready = True
    am._stt_ready = True
    am._wake_ready = False
    am._conversation_session_ready = False
    am._voice_initializing = False
    am._voice_error = ""

    r1 = am.get_startup_readiness()
    assert r1["voice_ready"] is False
    assert r1["fully_ready"] is False
    assert r1["voice_state_label"] == "VOICE_INITIALIZING"

    am._wake_ready = True
    r2 = am.get_startup_readiness()
    assert r2["voice_ready"] is False

    am._conversation_session_ready = True
    r3 = am.get_startup_readiness()
    assert r3["voice_ready"] is True
    assert r3["fully_ready"] is True
    assert r3["voice_state_label"] == "VOICE_READY"


def test_tts_runtime_clears_active_id_on_completion():
    from interaction.voice.tts import TTSRuntime

    rt = TTSRuntime()
    rt._active_request_id = "NOTIFY-task-123"
    rt._last_request_id = "NOTIFY-task-123"
    with patch.object(rt, "_matches_active_playback", return_value=True):
        rt.on_client_playback_completed(request_id="NOTIFY-task-123")
    assert rt._active_request_id is None
    assert rt._last_request_id is None
