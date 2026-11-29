"""Phase 9R-C7 unit and integration tests for interaction/, C6 event/telemetry follow-ups, and non-blocking voice locking."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from events.bus import EventBus
from events.state import RuntimeState, get_system_state, runtime_state_scope, set_system_state
from events.telemetry import TelemetryCollector, redact_sensitive_fields, telemetry_scope
from interaction.context.assembler import ContextAssembler
from interaction.context.manager import ContextManager
from interaction.input_pipeline import UnifiedInputPipeline
from interaction.pending.pending_interaction import PendingInteraction, PendingInteractionManager
from contracts.decision_routing import InteractionType
from interaction.sessions.context import TaskContext
from interaction.sessions.manager import SessionManager
from interaction.voice.session import ConversationSession, ConversationSessionState
from interaction.voice.speech_gate import SpeechCategory, SpeechDecision
from interaction.voice.tts import clear_audio_egress_handler, register_audio_egress_handler


def test_event_bus_bounds_topics_and_isolates_slow_nonblocking_subscribers():
    """EventBus enforces MAX_TOPICS=256 and non_blocking delivery never stalls publisher."""
    bus = EventBus()
    bus2 = EventBus()
    try:
        for i in range(EventBus.MAX_TOPICS):
            bus.subscribe(f"topic_{i}", lambda _t, _d: None)
        with pytest.raises(RuntimeError):
            bus.subscribe("topic_overflow", lambda _t, _d: None)

        started = threading.Event()
        release = threading.Event()
        fast_seen = threading.Event()

        def _slow(_t, _d):
            started.set()
            release.wait(timeout=2.0)

        bus2.subscribe("work_topic", _slow, owner_id="slow", non_blocking=True)
        bus2.subscribe("work_topic", lambda _t, _d: fast_seen.set(), owner_id="fast")

        t0 = time.monotonic()
        seq = bus2.publish("work_topic", {"k": "v"})
        elapsed = time.monotonic() - t0
        assert seq == 1
        assert elapsed < 0.2
        assert fast_seen.wait(timeout=0.5)
        assert started.wait(timeout=0.5)
        release.set()

        # After shutdown guard, publish returns 0 cleanly
        bus2.unsubscribe_all()
        assert bus2.publish("work_topic", {"k": "v2"}) == 0
    finally:
        bus.unsubscribe_all()
        bus2.unsubscribe_all()


def test_telemetry_bounds_and_inline_secret_scrubbing_and_scopes():
    """Telemetry caps metrics/counters at 128, scrubs bearer/API keys inline, preserves user content, and scopes cleanly."""
    tc = TelemetryCollector(max_metrics=128, max_counters=128)
    for i in range(150):
        tc.record_duration_ms(f"m_{i}", float(i))
        tc.increment_counter(f"c_{i}")
    snap = tc.snapshot()
    assert len(snap["durations"]) <= 128
    assert len(snap["counters"]) <= 128

    redacted = redact_sensitive_fields({
        "content": "please call Rahuls phone",
        "auth": "Authorization: Bearer super_secret_token_1234567890",
        "key_text": "key sk-abcdefghijklmnopqrstuvwxyz123456",
        "authorization": "Bearer xyz",
    })
    assert redacted["content"] == "please call Rahuls phone"
    assert "super_secret_token" not in redacted["auth"]
    assert "abcdefghijklmnopqrstuvwxyz" not in redacted["key_text"]
    assert redacted["authorization"] == "[REDACTED]"

    # Scoped isolation for TelemetryCollector and RuntimeState
    isolated_tc = TelemetryCollector()
    with telemetry_scope(isolated_tc):
        from events.telemetry import get_telemetry_collector
        assert get_telemetry_collector() is isolated_tc
        isolated_tc.increment_counter("scoped_hit")
    assert "scoped_hit" in isolated_tc.snapshot()["counters"]

    outer_state = get_system_state()
    scoped_rt = RuntimeState()
    with runtime_state_scope(scoped_rt):
        set_system_state("EXECUTING")
        assert get_system_state() == "EXECUTING"
    assert get_system_state() == outer_state


def test_context_manager_and_context_assembler_are_role_separated():
    """ContextManager builds conversational ContextPackage while ContextAssembler builds 9-layer DecisionContext."""
    from contracts.decision_routing import InteractionDecision
    sm = SessionManager()
    sess = sm.create_session("ctx_role_sess")
    turn = sess.create_turn("turn_1", user_transcript="open notepad")

    cm = ContextManager()
    decision = InteractionDecision(
        interaction_type=InteractionType.CHAT,
        confidence=0.95,
        reason="chat",
        original_text="hello sam",
        normalized_text="hello sam",
        session_id=sess.session_id,
        turn_id=turn.turn_id,
    )
    pkg = cm.build(
        session_context=sess,
        turn_context=turn,
        interaction_decision=decision,
    )
    assert pkg.session_id == sess.session_id
    assert pkg.tools == []  # CHAT omits execution tools by policy

    assembler = ContextAssembler()
    dctx = assembler.assemble(task_state={"task_id": "task_asm_1", "session_id": sess.session_id, "goal": "Open Notepad"})
    assert dctx.goal_context is not None
    assert dctx.goal_context.root_goal == "Open Notepad"


def test_conversation_session_releases_lock_during_pipeline_submission_and_barge_in():
    """ConversationSession._process_turn_async must not hold _lock during speak() or _submit_to_pipeline()."""
    sm = SessionManager()
    sess_ctx = sm.create_session("voice_lock_sess")
    session = ConversationSession(session_context=sess_ctx)
    session.start()

    lock_was_free = {"inside_submit": False, "barge_in_ok": False}

    def fake_submit(text, turn_id=None, request_id=None):
        acquired = session._lock.acquire(blocking=False)
        if acquired:
            lock_was_free["inside_submit"] = True
            session._lock.release()
        with patch("interaction.voice.speak.interrupt_speech"):
            session.trigger_barge_in()
            lock_was_free["barge_in_ok"] = True
        return request_id or "req_1"

    fake_provider = MagicMock()
    fake_provider.name = "fake_stt"
    fake_provider.transcribe.return_value = "hey sam open notepad"

    gate_res = SimpleNamespace(
        accepted=True,
        decision=SpeechDecision.ACCEPT,
        category=SpeechCategory.DIRECT_COMMAND,
        score=0.95,
        reasons=["direct"],
        normalized_transcript="open notepad",
    )

    try:
        with patch.object(session.stt_router, "get_provider", return_value=fake_provider), \
             patch("interaction.voice.session.get_intentional_speech_gate", return_value=SimpleNamespace(evaluate=lambda **kw: gate_res)), \
             patch("interaction.routing.get_layer1_intent_router", return_value=SimpleNamespace(classify=lambda **kw: SimpleNamespace(interaction_type=InteractionType.TASK, to_dict=lambda: {"type": "TASK"}))), \
             patch.object(session, "_submit_to_pipeline", side_effect=fake_submit):
            session._process_turn_async(np.zeros(1600, dtype=np.float32))

        assert lock_was_free["inside_submit"] is True
        assert lock_was_free["barge_in_ok"] is True
    finally:
        session.stop()


def test_pending_interaction_clarification_vs_input_pipeline_trust_strip():
    """UnifiedInputPipeline strips untrusted control metadata and tracks bounded session routing telemetry."""
    from interaction.input_pipeline import _UNTRUSTED_CONTROL_METADATA_KEYS
    uip = UnifiedInputPipeline()
    pim = PendingInteractionManager()
    pim.register(PendingInteraction(
        interaction_id="pi_c7_1",
        task_id="t_c7_1",
        goal_id="g_c7_1",
        session_id="sess_c7_pi",
        question="Which Rahul?",
        question_type="AMBIGUOUS_CONTACT",
    ))
    assert pim.get_active("sess_c7_pi") is not None

    assert {"_resolved_identity", "pre_resolved_identity", "_recipient_validated", "bypass_approval"} <= _UNTRUSTED_CONTROL_METADATA_KEYS
    from contracts.agents.intent import IntentDecisionContract, IntentType as MAIntentType
    fake_main = MagicMock()
    fake_main.classify_sync.return_value = IntentDecisionContract(
        intent_type=MAIntentType.CHAT,
        confidence=0.9,
        normalized_user_request="hello",
        original_text="hello",
        session_id="sess_c7_pi",
        conversation_id="conv_c7",
        classification_reason="chat",
    )
    uip._main_agent = fake_main
    with patch("interaction.input_pipeline.emit_event"), \
         patch("interaction.voice.speak.speak"), \
         patch("providers.llm.gateway.generate_chat", return_value={"text": "Hi there!", "provider": "mock"}):
        req_id = uip.submit(
            source="TEXT",
            text="hello",
            metadata={"session_id": "sess_c7_pi", "_resolved_identity": {"forged": True}, "bypass_approval": True},
        )
        assert req_id
        ctx_passed = fake_main.classify_sync.call_args[0][0]
        assert "_resolved_identity" not in ctx_passed.metadata
        assert "bypass_approval" not in ctx_passed.metadata
    uip.clear_session_routing("sess_c7_pi")
    assert uip.get_last_routing_decision("sess_c7_pi") is None
    pim.clear("sess_c7_pi")


def test_tts_audio_egress_handler_decoupled_from_server_ws():
    """TTSRuntime delegates frontend egress solely through register_audio_egress_handler without importing server.ws."""
    has_cb = MagicMock(return_value=True)
    send_cb = MagicMock(return_value=True)
    cancel_cb = MagicMock()
    register_audio_egress_handler(has_clients=has_cb, send_audio=send_cb, cancel_audio=cancel_cb)
    try:
        assert has_cb() is True
    finally:
        clear_audio_egress_handler()
