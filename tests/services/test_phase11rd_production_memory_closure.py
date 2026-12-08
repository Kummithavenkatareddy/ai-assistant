"""Phase 11R-D Production Memory Routing, Privacy & Clarification Continuity Acceptance Tests."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock, patch

import pytest

from agents.main_agent import MainAgent, MainAgentContext, set_main_agent
from contracts.agents.intent import IntentType
from interaction.input_pipeline import UnifiedInputPipeline
from interaction.pending.pending_interaction import (
    get_pending_interaction_manager,
    reset_pending_interaction_manager,
)
from interaction.sessions.manager import reset_session_manager
from memory import reset_memory_singletons
from memory.episodic_memory import allow_episodic_background, shutdown_episodic_background
from memory.models import MemoryStatus, MemoryType
from memory.policy.memory_policy import MemoryPolicy
from memory.service.memory_service import get_memory_service
from persistence.database import reset_in_memory_connections
from persistence.task_state_store import CanonicalTaskState, get_task_state_store


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    mem_db = tmp_path / "memory.db"
    sam_db = tmp_path / "sam.db"
    contacts_db = tmp_path / "contacts.db"
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("SAM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SAM_MEMORY_DATABASE_PATH", str(mem_db))
    monkeypatch.setenv("SAM_DATABASE_PATH", str(sam_db))
    monkeypatch.setenv("SAM_CONTACTS_DATABASE_PATH", str(contacts_db))
    monkeypatch.setenv("SAM_DISABLE_LOCAL_SEMANTIC_ROUTING", "1")
    allow_episodic_background()
    reset_in_memory_connections()
    reset_memory_singletons()
    reset_pending_interaction_manager()
    reset_session_manager()
    set_main_agent(None)
    yield {"tmp_path": tmp_path, "mem_db": mem_db, "sam_db": sam_db}
    shutdown_episodic_background(timeout_sec=0.5)
    allow_episodic_background()
    set_main_agent(None)
    reset_pending_interaction_manager()
    reset_session_manager()
    reset_memory_singletons()
    reset_in_memory_connections()


def _snapshot_all_rows(svc):
    with svc.store._conn() as conn:
        rows = conn.execute(
            "SELECT memory_id, memory_type, key, value, status, version, superseded_by "
            "FROM persistent_memories ORDER BY created_at ASC, rowid ASC"
        ).fetchall()
    return [dict(r) for r in rows]


@pytest.mark.parametrize("source", ["TEXT", "VOICE"])
def test_01_02_clean_rust_correction_with_punctuation_text_and_voice_prod_config(isolated_env, monkeypatch, source):
    """Cases 1 & 2: Exact Dec 8 'Actually, I prefer Rust for programming.' succeeds in TEXT & VOICE even with parked tasks & active local Qwen."""
    class ProdQwenReturningClarifyIfReached:
        model_name = "Qwen3-4B-Instruct-2507"
        def is_ready(self):
            return True
        def generate(self, **kwargs):
            return json.dumps({
                "intent_type": "CLARIFICATION_REQUIRED",
                "confidence": 0.95,
                "reason": "",
                "memory_operation": "CLARIFY",
                "memory_category": "",
                "memory_value": "",
                "memory_query": "",
                "memory_targets": [],
            })

    monkeypatch.delenv("SAM_DISABLE_LOCAL_SEMANTIC_ROUTING", raising=False)
    set_main_agent(MainAgent(local_routing_runtime=ProdQwenReturningClarifyIfReached()))
    pipeline = UnifiedInputPipeline()

    # Reproduce historical parked WAITING_FOR_USER task on default_session from Dec 8 prod DB
    get_task_state_store().save_canonical_task(
        CanonicalTaskState(
            task_id=f"task_parked_{source.lower()}",
            session_id="default_session",
            conversation_id="default_conversation",
            goal="search for buses from nellore to bangalore",
            status="WAITING_FOR_USER",
        )
    )

    responses = []
    with patch("providers.llm.gateway.generate_embeddings", side_effect=AssertionError("Cloud embeddings forbidden")), patch(
        "interaction.voice.speak.speak", side_effect=lambda t, **kw: responses.append(t)
    ), patch(
        "events.user_stream.emit_user_event",
        side_effect=lambda ev, text, **kw: responses.append(text) if ev == "SAM_RESPONSE" else None,
    ):
        pipeline.submit("TEXT", "Remember my preferred editor is VS Code", {"session_id": "default_session", "turn_id": "t1"})
        pipeline.submit("TEXT", "I prefer Python", {"session_id": "default_session", "turn_id": "t2"})
        pipeline.submit("TEXT", "which editor and programming language do I prefer?", {"session_id": "default_session", "turn_id": "t3"})
        responses.clear()
        pipeline.submit(
            source,
            "Actually, I prefer Rust for programming.",
            {"session_id": "default_session", "turn_id": f"t4_{source}"},
        )

    svc = get_memory_service()
    rows = _snapshot_all_rows(svc)
    assert svc.store.get_by_key("preference.editor").value == "VS Code"
    assert svc.store.get_by_key("preference.programming_language").value == "Rust"
    assert len([r for r in rows if r["key"] == "preference.programming_language" and r["status"] == "SUPERSEDED"]) == 1
    assert get_pending_interaction_manager().get_active(session_id="default_session") is None
    assert any("programming language preference to rust" in r.lower() for r in responses)


def test_03_malformed_rest_for_program_preserves_editor_and_asks_specific_clarification(isolated_env):
    """Case 3: Malformed 'actually I prefer rest for program' causes 0 wrong-category writes and targeted clarification."""
    pipeline = UnifiedInputPipeline()
    responses = []
    with patch("providers.llm.gateway.generate_embeddings", side_effect=AssertionError("Cloud embeddings forbidden")), patch(
        "interaction.voice.speak.speak", side_effect=lambda t, **kw: responses.append(t)
    ), patch(
        "events.user_stream.emit_user_event",
        side_effect=lambda ev, text, **kw: responses.append(text) if ev == "SAM_RESPONSE" else None,
    ):
        pipeline.submit("VOICE", "Remember my preferred editor is VS Code", {"session_id": "s11rd_3", "turn_id": "t1"})
        pipeline.submit("TEXT", "I prefer Python", {"session_id": "s11rd_3", "turn_id": "t2"})
        pipeline.submit("VOICE", "What editor do I prefer?", {"session_id": "s11rd_3", "turn_id": "t3"})
        svc = get_memory_service()
        before = _snapshot_all_rows(svc)
        responses.clear()

        pipeline.submit("VOICE", "actually I prefer rest for program", {"session_id": "s11rd_3", "turn_id": "t4"})

    after = _snapshot_all_rows(svc)
    assert after == before
    assert svc.store.get_by_key("preference.editor").value == "VS Code"
    assert svc.store.get_by_key("preference.programming_language").value == "Python"
    assert responses and "could you please clarify what you would like me to do?" not in responses[-1].lower()
    assert "category" in responses[-1].lower()


def test_04_05_close_generic_fact_bypass_and_preserve_valid_facts(isolated_env):
    """Cases 4 & 5: Malformed 'editrix gs code, remember the typefifer pipeline' cannot persist FACT; valid facts and clean multi-remember still work."""
    pipeline = UnifiedInputPipeline()
    responses = []
    with patch("providers.llm.gateway.generate_embeddings", side_effect=AssertionError("Cloud embeddings forbidden")), patch(
        "interaction.voice.speak.speak", side_effect=lambda t, **kw: responses.append(t)
    ), patch(
        "events.user_stream.emit_user_event",
        side_effect=lambda ev, text, **kw: responses.append(text) if ev == "SAM_RESPONSE" else None,
    ):
        # Exact Dec 8 malformed utterance at 15:53:57
        pipeline.submit(
            "VOICE",
            "Remember my preferred editrix gs code, remember the typefifer pipeline",
            {"session_id": "s11rd_4", "turn_id": "t1"},
        )
        svc = get_memory_service()
        assert _snapshot_all_rows(svc) == []
        assert any("unclear" in r.lower() or "category" in r.lower() for r in responses)

        # Direct MemoryPolicy guard check
        pol_dec = MemoryPolicy(store=svc.store).evaluate_input(
            "Remember my preferred editrix gs code, remember the typefifer pipeline"
        )
        assert pol_dec.should_persist is False
        assert pol_dec.action == "CLARIFY"

        # Valid general facts MUST continue persisting cleanly
        responses.clear()
        pipeline.submit("TEXT", "Remember that my birthday is June 5", {"session_id": "s11rd_4", "turn_id": "t2"})
        pipeline.submit("VOICE", "Remember the server port is 8080", {"session_id": "s11rd_4", "turn_id": "t3"})
        pipeline.submit("TEXT", "Remember that I prefer Helix for my editor and espresso for beverage", {"session_id": "s11rd_4", "turn_id": "t4_single"})
        # Clean compound remember saves both cleanly (open-ended preference categories without hardcoding)
        pipeline.submit(
            "TEXT",
            "Remember my preferred database is PostgreSQL, remember I prefer Firefox for my browser",
            {"session_id": "s11rd_4", "turn_id": "t5"},
        )

    rows = _snapshot_all_rows(svc)
    facts = [r for r in rows if r["memory_type"] == "FACT"]
    assert any("birthday is june 5" in r["value"].lower() for r in facts)
    assert any("server port is 8080" in r["value"].lower() for r in facts)
    assert svc.store.get_by_key("preference.database").value == "PostgreSQL"
    assert svc.store.get_by_key("preference.browser").value == "Firefox"


def test_06_incomplete_private_memory_causes_zero_task_admission_and_zero_cloud_calls(isolated_env):
    """Case 6: Incomplete 'So update my prefer data to' triggers zero task admission, zero Planner/OpenRouter, and zero Gemini embeddings."""
    pipeline = UnifiedInputPipeline()
    responses = []

    with patch("providers.llm.gateway.generate_embeddings", side_effect=AssertionError("Cloud embeddings forbidden")), patch(
        "providers.llm.gateway.generate_chat", side_effect=AssertionError("Cloud chat forbidden")
    ), patch(
        "agents.planner_agent.PlannerAgent.plan", side_effect=AssertionError("PlannerAgent forbidden")
    ), patch(
        "interaction.voice.speak.speak", side_effect=lambda t, **kw: responses.append(t)
    ), patch(
        "events.user_stream.emit_user_event",
        side_effect=lambda ev, text, **kw: responses.append(text) if ev == "SAM_RESPONSE" else None,
    ):
        pipeline.submit("VOICE", "So update my prefer data to", {"session_id": "s11rd_6", "turn_id": "t1"})

        # Also simulate Qwen/model trying to emit ACTIONABLE_TASK on a private memory utterance
        bad_decision = MainAgent()._validate_decision(
            MainAgent()._fallback_classification(
                MainAgentContext(user_text="So update my prefer data to", session_id="s11rd_6", source="VOICE")
            ),
            MainAgentContext(user_text="So update my prefer data to", session_id="s11rd_6", source="VOICE"),
        )
        assert bad_decision.intent_type == IntentType.CLARIFICATION_REQUIRED

    store = get_task_state_store()
    with store._conn() as conn:
        t_cnt = conn.execute("SELECT COUNT(*) FROM canonical_tasks").fetchone()[0]
    assert t_cnt == 0
    pi = get_pending_interaction_manager().get_active(session_id="s11rd_6")
    assert pi is not None
    assert pi.workflow_type == "MEMORY_CLARIFICATION"
    assert responses and "could you please clarify what you would like me to do?" not in responses[-1].lower()


def test_07_08_voice_text_clarification_continuity_isolation_and_unrelated_query(isolated_env):
    """Cases 7 & 8: Voice clarification resolves via typed answer in same logical session; unrelated queries do not resolve it; separate sessions stay isolated."""
    pipeline = UnifiedInputPipeline()
    responses = []

    # Simulate live active ConversationSession holding VOICE session 'sess_903c64b8'
    fake_cs = MagicMock()
    fake_cs.session_id = "sess_903c64b8"
    fake_cs.conversation_id = "conv_sess_903c64b8"

    with patch("providers.llm.gateway.generate_embeddings", side_effect=AssertionError("Cloud embeddings forbidden")), patch(
        "interaction.voice.session._global_conversation_session", fake_cs
    ), patch(
        "interaction.voice.speak.speak", side_effect=lambda t, **kw: responses.append(t)
    ), patch(
        "events.user_stream.emit_user_event",
        side_effect=lambda ev, text, **kw: responses.append(text) if ev == "SAM_RESPONSE" else None,
    ):
        pipeline.submit("VOICE", "Remember my preferred editor is VS Code", {"session_id": "sess_903c64b8", "turn_id": "t1"})
        pipeline.submit("VOICE", "I prefer Python", {"session_id": "sess_903c64b8", "turn_id": "t2"})
        pipeline.submit("VOICE", "actually I prefer rest for program", {"session_id": "sess_903c64b8", "turn_id": "t3"})

        pi = get_pending_interaction_manager().get_active(session_id="sess_903c64b8")
        assert pi is not None
        assert pi.workflow_type == "MEMORY_CLARIFICATION"
        assert pi.user_id == "default_user"

        # Case 8: Unrelated recall query & casual greeting on TEXT must NOT accidentally resolve the pending mutation
        responses.clear()
        pipeline.submit("TEXT", "Which editor do I prefer?", {"session_id": "default_session", "turn_id": "t4"})
        assert any("vs code" in r.lower() for r in responses)
        assert get_pending_interaction_manager().get_active(session_id="sess_903c64b8") is not None

        pipeline.submit("TEXT", "Thanks", {"session_id": "default_session", "turn_id": "t4b"})
        assert get_pending_interaction_manager().get_active(session_id="sess_903c64b8") is not None

        # Isolated different user/session cannot see or resolve sess_903c64b8's clarification
        assert get_pending_interaction_manager().get_active(session_id="other_session", user_id="other_user") is None

        # Case 7: Typed TEXT follow-up in same logical browser conversation resolves VOICE clarification cleanly
        responses.clear()
        pipeline.submit("TEXT", "programming language to Rust", {"session_id": "default_session", "turn_id": "t5"})

    svc = get_memory_service()
    assert svc.store.get_by_key("preference.editor").value == "VS Code"
    assert svc.store.get_by_key("preference.programming_language").value == "Rust"
    assert get_pending_interaction_manager().get_active(session_id="sess_903c64b8") is None


def test_ws_submit_command_inherits_live_conversation_session(isolated_env):
    """Case 7b (WP4 transport): WebSocket SUBMIT_COMMAND binds active ConversationSession id when omitted by browser."""
    from server.ws import WebSocketConnectionManager

    mgr = WebSocketConnectionManager()
    fake_ws = MagicMock()
    async def _noop(*args, **kwargs):
        return None
    fake_ws.send_text = _noop

    fake_cs = MagicMock()
    fake_cs.session_id = "sess_903c64b8"
    fake_cs.conversation_id = "conv_sess_903c64b8"

    captured_meta = {}
    mock_pipe = MagicMock()
    mock_pipe.submit.side_effect = lambda source, text, metadata=None: captured_meta.update(metadata or {}) or "req_ws_1"

    with patch("interaction.voice.session._global_conversation_session", fake_cs), patch(
        "server.ws.get_unified_pipeline", return_value=mock_pipe
    ):
        asyncio.run(
            mgr.handle_client_message(
                fake_ws,
                json.dumps({"type": "SUBMIT_COMMAND", "text": "Actually, I prefer Rust for programming."}),
            )
        )

    assert captured_meta.get("session_id") == "sess_903c64b8"
    assert captured_meta.get("conversation_id") == "conv_sess_903c64b8"


def test_09_10_11_combined_recall_selective_deletion_and_heldout_paraphrases(isolated_env):
    """Cases 9, 10 & 11: Combined recall before/after correction, selective deletion preserves editor, and held-out paraphrases work cleanly."""
    pipeline = UnifiedInputPipeline()
    responses = []
    with patch("providers.llm.gateway.generate_embeddings", side_effect=AssertionError("Cloud embeddings forbidden")), patch(
        "interaction.voice.speak.speak", side_effect=lambda t, **kw: responses.append(t)
    ), patch(
        "events.user_stream.emit_user_event",
        side_effect=lambda ev, text, **kw: responses.append(text) if ev == "SAM_RESPONSE" else None,
    ):
        pipeline.submit("VOICE", "Remember my preferred editor is VS Code", {"session_id": "s11rd_9", "turn_id": "t1"})
        pipeline.submit("TEXT", "I prefer Python", {"session_id": "s11rd_9", "turn_id": "t2"})

        # Case 9 (before correction)
        responses.clear()
        pipeline.submit("TEXT", "which editor and programming language do I prefer?", {"session_id": "s11rd_9", "turn_id": "t3"})
        assert "vs code" in responses[-1].lower() and "python" in responses[-1].lower()

        # Case 11a: Unseen paraphrase correction
        pipeline.submit("VOICE", "Switch my coding language preference to Rust, please.", {"session_id": "s11rd_9", "turn_id": "t4"})
        # Case 9 (after correction)
        responses.clear()
        pipeline.submit("VOICE", "which editor and programming language do I prefer?", {"session_id": "s11rd_9", "turn_id": "t5"})
        assert "vs code" in responses[-1].lower() and "rust" in responses[-1].lower()

        # Case 11b: Unseen "Instead of ..." paraphrase + held-out open-ended category
        pipeline.submit("TEXT", "Instead of Rust, I prefer Go for programming.", {"session_id": "s11rd_9", "turn_id": "t6"})
        pipeline.submit("VOICE", "Actually, my preferred cloud provider is Hetzner.", {"session_id": "s11rd_9", "turn_id": "t7"})
        pipeline.submit("TEXT", "My timezone preference is UTC+05:30.", {"session_id": "s11rd_9", "turn_id": "t8"})

        # Case 10: Selective deletion preserves editor=VS Code
        responses.clear()
        pipeline.submit("VOICE", "forget my programming language preference", {"session_id": "s11rd_9", "turn_id": "t9"})
        assert "removed your programming language" in responses[-1].lower()

    svc = get_memory_service()
    assert svc.store.get_by_key("preference.editor").value == "VS Code"
    assert svc.store.get_by_key("preference.programming_language") is None
    assert svc.store.get_by_key("preference.cloud_provider").value == "Hetzner"
    assert svc.store.get_by_key("preference.timezone").value == "UTC+05:30"
