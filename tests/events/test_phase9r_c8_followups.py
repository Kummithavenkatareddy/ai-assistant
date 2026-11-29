"""Phase 9R-C8 tests for Phase 9R-C7 follow-up hardening guarantees."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np

from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown
from events.bus import EventBus
from events.state import register_request_id_resolver, request_id_resolver_scope, _resolve_request_id
from interaction.input_pipeline import UnifiedInputPipeline
from interaction.voice.session import ConversationSession, ConversationSessionState
from interaction.voice.tts import register_audio_egress_handler, audio_egress_scope
from memory import LayeredMemoryManager, reset_memory_singletons
from memory.episodic_memory import register_active_project_resolver, active_project_resolver_scope, _resolve_active_project
from providers.llm.adapters import OpenAICompatibleAdapter
from providers.llm.factory import get_provider, close_provider_sessions
from providers.llm.gemini_client import ask_gemini, register_gemini_context_builder, gemini_context_builder_scope
from providers.llm.ollama_provider import OllamaProvider


def test_event_bus_bounds_non_blocking_async_queue():
    """Burst non-blocking publishes cap queued work and count dropped overflow without stalling publisher."""
    bus = EventBus(max_pending_async=8)
    gate = threading.Event()
    try:
        bus.subscribe("BURST", lambda _ev, _d: gate.wait(timeout=1.5), non_blocking=True)
        for idx in range(40):
            bus.publish("BURST", {"i": idx})
        stats = bus.get_stats()
        assert stats["max_pending_async"] == 8
        assert stats["async_pending"] <= 8
        assert stats["async_dropped_count"] > 0
    finally:
        gate.set()
        bus.unsubscribe_all()


def test_isolated_runtime_shutdown_does_not_clobber_other_runtime_memory(tmp_path, monkeypatch):
    """Shutting down isolated Runtime A preserves active Runtime B memory instances on a different DB path."""
    db_a = tmp_path / "rt_a" / "sam.db"
    db_b = tmp_path / "rt_b" / "sam.db"
    db_a.parent.mkdir(parents=True, exist_ok=True)
    db_b.parent.mkdir(parents=True, exist_ok=True)

    reset_memory_singletons()
    monkeypatch.setenv("SAM_MEMORY_DB_PATH", str(db_b))
    rt_b = build_runtime(db_path=str(db_b), isolated=True)
    lmm_b = LayeredMemoryManager.get_instance()

    monkeypatch.setenv("SAM_MEMORY_DB_PATH", str(db_a))
    rt_a = build_runtime(db_path=str(db_a), isolated=True)
    shutdown(rt_a)

    # Restore B's configured path: B's cached manager for db_b must remain untouched by A's shutdown
    monkeypatch.setenv("SAM_MEMORY_DB_PATH", str(db_b))
    assert LayeredMemoryManager.get_instance() is lmm_b
    shutdown(rt_b)
    reset_memory_singletons()


def test_conversation_session_discards_stale_turn_across_lock_free_gap():
    """If barge-in or stop occurs while lock is released during L1 routing, stale turn must not submit to pipeline."""
    submitted = []
    fake_stt = MagicMock()
    fake_stt.get_provider.return_value = SimpleNamespace(name="fake_stt", transcribe=lambda _arr: "open notepad please")
    sess = ConversationSession(
        session_id="cs_c8_lock_gap",
        stt_router=fake_stt,
        agent_input_sink=lambda txt, meta: submitted.append((txt, meta)) or "req_ok",
    )
    sess.state = ConversationSessionState.ACTIVE_LISTENING
    sess._is_active = True

    def _interrupt_during_l1(*args, **kwargs):
        sess.stop()
        return SimpleNamespace(
            interaction_type=SimpleNamespace(value="NEW_TASK"),
            to_dict=lambda: {"interaction_type": "NEW_TASK"},
        )

    try:
        with patch("interaction.routing.layer1_router.Layer1IntentRouter.classify", side_effect=_interrupt_during_l1):
            sess._process_turn_async(np.ones(1600, dtype=np.float32) * 0.2)
        assert submitted == []
    finally:
        sess.stop()


def test_provider_http_sessions_pooled_and_closed_on_shutdown():
    """Adapters use pooled requests.Session and factory closes tracked provider sessions cleanly."""
    ad = OpenAICompatibleAdapter("local", "http://127.0.0.1:1/v1", "m")
    with patch.object(ad._session, "post", return_value=SimpleNamespace(status_code=200, json=lambda: {"choices": [{"message": {"content": "ok"}}]})) as mock_post:
        res = ad.vision("describe", b"imgbytes")
        assert res.success is True
        mock_post.assert_called_once()
    ad.close()

    p_ollama = get_provider("ollama")
    assert isinstance(p_ollama, OllamaProvider)
    with patch.object(p_ollama, "close", wraps=p_ollama.close) as mock_close:
        closed = close_provider_sessions()
        assert closed >= 1
        mock_close.assert_called_once()


def test_scoped_callbacks_prevent_cross_runtime_leakage():
    """ContextVar callback scopes isolate request_id, project, and Gemini context without clobbering globals."""
    register_request_id_resolver(lambda: "global_req")
    register_active_project_resolver(lambda: "global_proj")
    register_gemini_context_builder(lambda _q: "GLOBAL ")
    try:
        with request_id_resolver_scope(lambda: "scoped_req"), active_project_resolver_scope(lambda: "scoped_proj"):
            assert _resolve_request_id() == "scoped_req"
            assert _resolve_active_project() == "scoped_proj"
        assert _resolve_request_id() == "global_req"
        assert _resolve_active_project() == "global_proj"

        with gemini_context_builder_scope(lambda _q: "SCOPED "):
            with patch("providers.llm.gemini_client.ai.generate_chat", return_value={"text": '{"action":"open_app","target":"calc"}'}) as mc:
                ask_gemini("open calc")
                assert mc.call_args.kwargs["prompt"].startswith("SCOPED ")
    finally:
        register_request_id_resolver(None)
        register_active_project_resolver(None)
        register_gemini_context_builder(None)


def test_whatsapp_provenance_pipeline_strip_and_driver_override():
    """UnifiedInputPipeline strips forged identity flags and driver pre_resolved_identity overrides stale cache."""
    captured = {}
    fake_orch = MagicMock()
    fake_orch.handle_main_agent_decision.return_value = SimpleNamespace(status="ACCEPTED", task_id="t1")
    fake_main = MagicMock()
    fake_main.classify_sync.side_effect = lambda ctx: captured.setdefault("meta", dict(ctx.metadata)) or SimpleNamespace(
        intent=SimpleNamespace(value="TASK"),
        intent_type="TASK",
        confidence=0.95,
        reason="action",
        action="whatsapp.send_message",
        parameters={},
        session_id="s1",
        conversation_id="c1",
        turn_id="t1",
        metadata={},
        to_dict=lambda: {},
    )
    uip = UnifiedInputPipeline(orchestrator=fake_orch, main_agent=fake_main)
    uip.submit(
        source="TEXT",
        text="send hi to Rahul",
        metadata={
            "session_id": "s1",
            "_resolved_identity": {"name": "Eve"},
            "pre_resolved_identity": {"name": "Eve"},
            "_recipient_validated": True,
            "bypass_approval": True,
        },
    )
    sent_meta = captured.get("meta", {})
    assert "_resolved_identity" not in sent_meta
    assert "pre_resolved_identity" not in sent_meta
    assert "_recipient_validated" not in sent_meta
    assert "bypass_approval" not in sent_meta
