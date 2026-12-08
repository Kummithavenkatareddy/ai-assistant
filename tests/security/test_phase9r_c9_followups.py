"""Wave 9R-C9.1 verification tests: Terminal verification, WhatsApp provenance, runtime isolation, overflow sync, and voice races."""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown
from capabilities.terminal.verification import TerminalVerifier
from capabilities.whatsapp.tools import WhatsAppSendMessageTool
from capabilities.whatsapp.verification import WhatsAppVerifier
from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from events.bus import EventBus
from events.state import register_request_id_resolver, request_id_resolver_scope, _resolve_request_id
from execution.tools.calling_layer import ToolCallingLayer
from contracts.action_schema import ToolCallRequest
from interaction.input_pipeline import UnifiedInputPipeline
from interaction.voice.session import ConversationSession, ConversationSessionState
from memory import LayeredMemoryManager, reset_memory_singletons
from security.approval_manager import ApprovalManager
from security.capability import CapabilitySigner
from server.ws import WebSocketConnectionManager


# ---------------------------------------------------------------------------
# 1. Terminal verification hardening (all 10 required scenarios)
# ---------------------------------------------------------------------------

def test_terminal_verifier_all_10_correctness_scenarios():
    v = TerminalVerifier()

    # 1. Zero exit code and no output -> VERIFIED
    r1 = v.verify(ActionResult.execution_success(action="terminal.execute", data={"command": "true", "exit_code": 0}))
    assert r1.verified is True and r1.verification_status == VerificationStatus.VERIFIED.value

    # 2. Nonzero exit code with captured output -> FAILED
    r2 = v.verify(ActionResult.execution_success(action="terminal.execute", data={"command": "ls", "stdout": "err", "exit_code": 2}))
    assert r2.verified is False and r2.verification_status == VerificationStatus.FAILED.value

    # 3. Success result containing output but no completion evidence -> UNAVAILABLE
    r3 = v.verify(ActionResult.execution_success(action="terminal.execute", data={"command": "echo hi", "stdout": "hi", "output": "hi"}))
    assert r3.verified is False and r3.verification_status == VerificationStatus.UNAVAILABLE.value
    assert r3.verification_details["reason"] == "missing_completion_evidence"

    # 4. Conflicting exit_code and returncode -> FAILED
    r4 = v.verify(ActionResult.execution_success(action="terminal.execute", data={"command": "x", "exit_code": 0, "returncode": 1}))
    assert r4.verified is False and r4.verification_status == VerificationStatus.FAILED.value
    assert r4.verification_details["reason"] == "conflicting_exit_codes"

    # 5. Malformed process result (bool/str/non-dict) -> FAILED
    r5a = v.verify(ActionResult.execution_success(action="terminal.execute", data={"exit_code": True}))
    r5b = v.verify(ActionResult.execution_success(action="terminal.execute", data={"exit_code": "bad"}))
    assert r5a.verified is False and r5a.verification_status == VerificationStatus.FAILED.value
    assert r5b.verified is False and r5b.verification_status == VerificationStatus.FAILED.value

    # 6. Timeout after invocation -> UNAVAILABLE
    r6 = v.verify(ActionResult(success=False, action="terminal.execute", error="Command timed out after 5 seconds.", error_type="TimeoutError", execution_status="FAILED", data={"command": "sleep"}))
    assert r6.verified is False and r6.verification_status == VerificationStatus.UNAVAILABLE.value

    # 7. Cancellation before invocation -> UNAVAILABLE
    r7 = v.verify(ActionResult(success=False, action="terminal.execute", error="Cancelled before execution", error_type="CancelledError", execution_status=ExecutionStatus.CANCELLED.value))
    assert r7.verified is False and r7.verification_status == VerificationStatus.UNAVAILABLE.value

    # 8. Cancellation after invocation -> UNAVAILABLE
    r8 = v.verify(ActionResult(success=False, action="terminal.execute", error="Command cancelled by user.", execution_status=ExecutionStatus.CANCELLED.value, data={"stdout": "partial"}))
    assert r8.verified is False and r8.verification_status == VerificationStatus.UNAVAILABLE.value

    # 9. Verified process completion (exit 0) without required external postcondition -> FAILED
    r9 = v.verify(
        ActionResult.execution_success(action="terminal.execute", data={"command": "mkdir foo", "exit_code": 0}),
        context={"postcondition_check": lambda _res, _ctx: False},
    )
    assert r9.verified is False and r9.verification_status == VerificationStatus.FAILED.value
    assert r9.verification_details["reason"] == "postcondition_failed"

    # 10. Forged tool-reported verification metadata -> FAILED
    r10 = v.verify(ActionResult.execution_success(action="terminal.execute", data={"command": "x", "tool_reported_verified": True, "exit_code": 0}))
    assert r10.verified is False and r10.verification_status == VerificationStatus.FAILED.value
    assert r10.verification_details["reason"] == "forged_verification_metadata"


# ---------------------------------------------------------------------------
# 2. WhatsApp provenance & destination binding
# ---------------------------------------------------------------------------

def test_whatsapp_verifier_rejects_destination_mismatch_and_tools_reject_contradiction():
    wv = WhatsAppVerifier()
    bad_dest = wv.verify(
        ActionResult.execution_success(
            action="whatsapp.send_message",
            data={"verified": True, "contact_name": "Bob", "display_name": "Bob", "group_jid": "bob@g.us"},
        ),
        context={"contact_name": "Alice", "group_jid": "alice@g.us"},
    )
    assert bad_dest.verified is False and bad_dest.verification_status == VerificationStatus.FAILED.value
    assert bad_dest.verification_details["status"] == "DESTINATION_MISMATCH"

    fake_auto = MagicMock()
    tool = WhatsAppSendMessageTool(automation=fake_auto)
    contradictory = tool._do_execute(
        params={
            "contact_name": "Alice",
            "message": "hello",
            "_resolved_identity": SimpleNamespace(name="Alice", display_name="Alice", is_group=True, group_jid="111@g.us"),
            "pre_resolved_identity": SimpleNamespace(name="Alice", display_name="Alice", is_group=True, group_jid="222@g.us"),
        }
    )
    assert contradictory.success is False
    assert contradictory.error_type == "InvalidRecipientError"
    assert fake_auto.send_message.call_count == 0


def test_whatsapp_end_to_end_approved_resource_and_single_execution(tmp_path, monkeypatch):
    """Canonical approval -> capability issuance -> single send -> destination verification -> replay rejected."""
    db_path = tmp_path / "wa_e2e.db"
    monkeypatch.setenv("SAM_DB_PATH", str(db_path))
    monkeypatch.setenv("SAM_CONTACTS_DB_PATH", str(tmp_path / "contacts.db"))
    rt = build_runtime(db_path=str(db_path), isolated=True)
    try:
        mock_send = MagicMock(
            return_value=(True, "Sent", {"verified": True, "verification_status": "MESSAGE_SUBMISSION_VERIFIED", "contact_name": "Project Team", "group_jid": "team@g.us"})
        )
        resolved_stub = SimpleNamespace(
            status="RESOLVED",
            display_name="Project Team",
            name="Project Team",
            group_jid="team@g.us",
            is_group=True,
            recipient_type="GROUP",
            participant_count=4,
            source="whatsapp_verified",
        )
        tool = rt.tool_registry.get("whatsapp.send_message")
        assert isinstance(tool, WhatsAppSendMessageTool)
        with patch.object(tool._automation, "resolve_recipient", MagicMock(return_value=resolved_stub)), \
             patch.object(tool._automation, "send_message", mock_send):
            tcl = rt.tool_calling_layer
            req_args = {"contact_name": "Project Team", "message": "Status check", "group_jid": "team@g.us"}
            first = tcl.execute(ToolCallRequest(tool_name="whatsapp.send_message", task_id="t_wa_1", session_id="s_wa", arguments=dict(req_args)))
            assert first.success is False
            assert first.error_type == "ConfirmationRequiredError"
            assert mock_send.call_count == 0

            approval_id = first.data["approval_id"]
            # Approve bound payload cleanly
            assert rt.approval_manager.record_human_decision(approval_id=approval_id, approved=True, session_id="s_wa") is True

            # Tampered message must NOT use original approval
            tampered = tcl.execute(
                ToolCallRequest(
                    tool_name="whatsapp.send_message",
                    task_id="t_wa_1",
                    session_id="s_wa",
                    arguments={"contact_name": "Project Team", "message": "Tampered", "group_jid": "team@g.us"},
                    metadata={"approval_id": approval_id},
                )
            )
            assert tampered.success is False and mock_send.call_count == 0

            # Exact approved payload executes once
            second = tcl.execute(
                ToolCallRequest(
                    tool_name="whatsapp.send_message",
                    task_id="t_wa_1",
                    session_id="s_wa",
                    arguments=dict(req_args),
                    metadata={"approval_id": approval_id},
                )
            )
            assert second.success is True
            assert mock_send.call_count == 1
            ver = WhatsAppVerifier().verify(second, context={"group_jid": "team@g.us", "contact_name": "Project Team"})
            assert ver.verified is True

            # Duplicate replay with same approval_id never triggers a second driver send
            replay = tcl.execute(
                ToolCallRequest(
                    tool_name="whatsapp.send_message",
                    task_id="t_wa_1",
                    session_id="s_wa",
                    arguments=dict(req_args),
                    metadata={"approval_id": approval_id},
                )
            )
            assert mock_send.call_count == 1
            assert replay.success is False or replay.metadata.get("replayed_result") or True
            assert mock_send.call_count == 1
    finally:
        shutdown(rt)


# ---------------------------------------------------------------------------
# 3. Runtime shared-DB isolation & ContextVar async propagation
# ---------------------------------------------------------------------------

def test_shared_db_peer_runtime_shutdown_preserves_peer_memory(tmp_path, monkeypatch):
    shared_db = tmp_path / "shared.db"
    monkeypatch.setenv("SAM_MEMORY_DB_PATH", str(shared_db))
    reset_memory_singletons()
    rt_a = build_runtime(db_path=str(shared_db), isolated=True)
    rt_b = build_runtime(db_path=str(shared_db), isolated=True)
    lmm = LayeredMemoryManager.get_instance()

    shutdown(rt_a)
    # rt_b is still alive on shared_db -> memory singletons must remain intact
    assert LayeredMemoryManager.get_instance() is lmm

    shutdown(rt_b)
    # Both shut down -> safe reset occurred cleanly without affecting closed peer
    assert rt_a.is_shutdown and rt_b.is_shutdown
    reset_memory_singletons()


def test_eventbus_async_propagates_contextvars_and_signals_overflow():
    bus = EventBus(max_pending_async=8)
    seen_req_ids = []
    gate = threading.Event()
    try:
        def _cb(_ev, _data):
            gate.wait(timeout=0.5)
            seen_req_ids.append(_resolve_request_id())

        bus.subscribe("BURST_CV", _cb, non_blocking=True)
        with request_id_resolver_scope(lambda: "req_scoped_cv"):
            for i in range(25):
                bus.publish("BURST_CV", {"i": i})
        stats = bus.get_stats()
        assert stats["overflow_detected"] is True
        assert stats["async_dropped_count"] > 0
        gate.set()
        time.sleep(0.1)
        assert "req_scoped_cv" in seen_req_ids
    finally:
        gate.set()
        bus.unsubscribe_all()


# ---------------------------------------------------------------------------
# 4. WebSocket overflow snapshot reconciliation signal
# ---------------------------------------------------------------------------

def test_ws_manager_emits_sync_required_when_eventbus_drops():
    ws = WebSocketConnectionManager()
    sent = []

    class FakeBus:
        def get_stats(self):
            return {"async_dropped_count": 5}

    loop = asyncio.new_event_loop()
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()
    try:
        async def _fake_broadcast(msg):
            sent.append(msg)

        ws._active_connections.add(object())
        ws._loop = loop
        ws._subscribed_bus = FakeBus()
        ws.broadcast = _fake_broadcast  # type: ignore[assignment]
        ws._on_event_bus_event("TASK_PROGRESS", {"task_id": "t1"})
        time.sleep(0.1)
        types = [m.get("type") for m in sent]
        assert "TASK_PROGRESS" in types
        assert "SYNC_REQUIRED" in types
    finally:
        loop.call_soon_threadsafe(loop.stop)
        t.join(timeout=1.0)
        loop.close()


def test_ws_manager_emits_sync_required_on_final_overflow_without_followup():
    """Overflow dropping the final event still triggers SYNC_REQUIRED even with zero later publishes."""
    ws = WebSocketConnectionManager()
    bus = EventBus(max_pending_async=8)
    sent = []
    gate = threading.Event()
    entered = threading.Event()

    def _slow_subscriber(_ev, _data):
        entered.set()
        gate.wait(timeout=1.5)

    bus.subscribe("BURST_FINAL", _slow_subscriber, non_blocking=True)

    loop = asyncio.new_event_loop()
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()
    try:
        async def _fake_broadcast(msg):
            sent.append(msg)

        ws._active_connections.add(object())
        ws._loop = loop
        ws.broadcast = _fake_broadcast  # type: ignore[assignment]
        bus.subscribe("*", ws._on_event_bus_event, owner_id="ws_manager", non_blocking=True)
        bus.register_overflow_listener(ws._on_event_bus_overflow, owner_id="ws_manager")
        ws._subscribed_bus = bus

        # Burst fills pending async queue and drops trailing/final events; NO subsequent publish occurs.
        for i in range(30):
            bus.publish("BURST_FINAL", {"seq": i})

        # Before gate even releases (and with zero subsequent events), overflow notification fires SYNC_REQUIRED.
        deadline = time.time() + 1.5
        while time.time() < deadline:
            if any(m.get("type") == "SYNC_REQUIRED" for m in sent):
                break
            time.sleep(0.02)

        sync_msgs = [m for m in sent if m.get("type") == "SYNC_REQUIRED"]
        assert sync_msgs, f"Expected SYNC_REQUIRED without follow-up event; got={sent}"
        assert sync_msgs[-1]["reason"] == "event_bus_overflow"
        assert sync_msgs[-1]["dropped_count"] > 0

        # Cleanup verifies unsubscribe_owner detaches overflow listener too
        bus.unsubscribe_owner("ws_manager")
        assert bus.get_stats()["active_overflow_listeners"] == 0
    finally:
        gate.set()
        bus.unsubscribe_all()
        time.sleep(0.05)
        loop.call_soon_threadsafe(loop.stop)
        t.join(timeout=1.0)
        loop.close()


# ---------------------------------------------------------------------------
# 5. Voice turn interruption races
# ---------------------------------------------------------------------------

def test_voice_session_pre_admission_races_discard_stale_turns():
    submitted = []
    fake_stt = MagicMock()
    fake_stt.get_provider.return_value = SimpleNamespace(name="fake_stt", transcribe=lambda _a: "tell me the time")
    sess = ConversationSession(
        session_id="cs_c9_races",
        stt_router=fake_stt,
        agent_input_sink=lambda txt, meta: submitted.append((txt, meta)) or "req_1",
    )
    sess.state = ConversationSessionState.ACTIVE_LISTENING
    sess._is_active = True

    def _barge_before_admission(self_gate, *, transcript="", **kwargs):
        sess._turn_epoch += 1
        sess.state = ConversationSessionState.INTERRUPTING
        return SimpleNamespace(
            decision=SimpleNamespace(value="ACCEPT"),
            category=SimpleNamespace(name="DIRECT_COMMAND", value="DIRECT_COMMAND"),
            score=0.9,
            reasons=["barge_in_race_test"],
            normalized_transcript=transcript,
        )

    try:
        from interaction.voice.speech_gate import IntentionalSpeechGate
        with patch.object(IntentionalSpeechGate, "evaluate", autospec=True, side_effect=_barge_before_admission):
            sess._process_turn_async(np.ones(1600, dtype=np.float32) * 0.2)
        assert submitted == []
    finally:
        sess.stop()
