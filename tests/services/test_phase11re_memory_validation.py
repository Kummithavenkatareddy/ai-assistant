"""Phase 11R-E Memory Value Validation, Read-Only Recall, Cross-Modal WS Clarification & Background Privacy Tests."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock, patch

import pytest

from agents.main_agent import MainAgent, MainAgentContext, set_main_agent
from contracts.agents.intent import IntentDecisionContract, IntentType, MemoryDecisionPayload, MemoryTargetSpec
from interaction.input_pipeline import UnifiedInputPipeline
from interaction.pending.pending_interaction import (
    get_pending_interaction_manager,
    reset_pending_interaction_manager,
)
from interaction.sessions.manager import get_session_manager, reset_session_manager
from memory import reset_memory_singletons
from memory.episodic_memory import (
    EpisodicMemoryManager,
    allow_episodic_background,
    get_episodic_memory_manager,
    reset_episodic_memory_manager,
    shutdown_episodic_background,
)
from memory.models import MemoryStatus, MemoryType
from memory.policy.memory_policy import MemoryPolicy, validate_memory_mutation_fields
from memory.service.memory_service import get_memory_service
from persistence.database import reset_in_memory_connections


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
    reset_episodic_memory_manager()
    reset_pending_interaction_manager()
    reset_session_manager()
    set_main_agent(None)
    yield {"tmp_path": tmp_path, "mem_db": mem_db, "sam_db": sam_db}
    shutdown_episodic_background(timeout_sec=0.5)
    allow_episodic_background()
    set_main_agent(None)
    reset_pending_interaction_manager()
    reset_session_manager()
    reset_episodic_memory_manager()
    reset_memory_singletons()
    reset_in_memory_connections()


def _snapshot_all_rows(svc):
    with svc.store._conn() as conn:
        rows = conn.execute(
            "SELECT memory_id, key, value, content, status, version, superseded_by "
            "FROM persistent_memories ORDER BY created_at ASC, memory_id ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def _seed_editor_and_java(svc, session_id: str = "sess_11re"):
    ed = svc.remember("Remember my preferred editor is VS Code")
    java = svc.remember("Remember my preferred programming language is Java")
    assert ed is not None and ed.key == "preference.editor"
    assert java is not None and java.key == "preference.programming_language"
    sm = get_session_manager()
    sm.get_or_create_session(session_id)
    t_prev = sm.start_turn(user_input="What is my programming language?", session_id=session_id, source="VOICE")
    sm.complete_turn(
        turn_id=t_prev.turn_id,
        response_text="Your preferred programming language is Java.",
        response_status="COMPLETED",
        session_id=session_id,
    )
    return ed, java


def test_wp1_live_fault_missing_value_for_programming_preserves_java(isolated_env):
    """Dec 8 fault: 'actually I prefer for programming' must NOT overwrite Java with 'for programming'."""
    svc = get_memory_service()
    ed, java = _seed_editor_and_java(svc, session_id="sess_5d589934")
    before = _snapshot_all_rows(svc)

    ma = MainAgent()
    set_main_agent(ma)
    pipeline = UnifiedInputPipeline(main_agent=ma)
    responses = []

    with (
        patch("interaction.voice.speak.speak", side_effect=lambda t, **kw: responses.append(t)),
        patch("events.user_stream.emit_user_event", side_effect=lambda *a, **kw: None),
        patch.object(ma, "_classify_with_model", side_effect=AssertionError("Must not escalate to cloud LLM")),
    ):
        pipeline.submit("VOICE", "actually I prefer for programming", {"session_id": "sess_5d589934", "turn_id": "t_fault"})

    after = _snapshot_all_rows(svc)
    assert after == before
    cur_java = svc.store.get_by_key("preference.programming_language")
    assert cur_java is not None and cur_java.status == MemoryStatus.ACTIVE and cur_java.value == "Java"
    cur_ed = svc.store.get_by_key("preference.editor")
    assert cur_ed is not None and cur_ed.status == MemoryStatus.ACTIVE and cur_ed.value == "VS Code"

    pending = get_pending_interaction_manager().get_active(session_id="sess_5d589934")
    assert pending is not None
    assert pending.workflow_type == "MEMORY_CLARIFICATION"
    assert pending.original_operation == "UPDATE"
    assert pending.missing_slots == ["value"]
    assert pending.known_entities.get("candidate_slot") == "programming_language"
    assert pending.expected_memory_id == java.memory_id
    assert pending.expected_record_version == 1
    assert any("programming language" in r.lower() for r in responses)


@pytest.mark.parametrize(
    "bad_utterance",
    [
        "actually I prefer for programming",
        "I prefer as my editor",
        "Change my preferred programming language to",
        "Switch my preferred programming language to for coding",
        "Update my preferred editor to for programming",
        "Remember my preferred database is",
        "Actually I prefer it instead",
        "Actually I prefer dot",
        "My preferred programming language is programming language",
    ],
)
def test_wp1_systematic_field_omission_and_qualifier_only_mutations_rejected_across_all_boundaries(isolated_env, bad_utterance):
    """All invalid/incomplete/conflicting/qualifier-only utterances fail closed before SQLite mutation."""
    svc = get_memory_service()
    _seed_editor_and_java(svc, session_id="sess_omission")
    before = _snapshot_all_rows(svc)

    # Boundary 1: MemoryPolicy + MemoryService direct
    pol = MemoryPolicy().evaluate_input(bad_utterance)
    assert pol.should_persist is False
    direct = svc.remember(bad_utterance)
    assert direct is None
    assert _snapshot_all_rows(svc) == before

    # Boundary 2: Even forged direct MemoryService write with explicit key & bad value fails closed
    forged = svc.remember("Actually, change my preferred programming language to for programming", key="preference.programming_language")
    assert forged is None
    assert _snapshot_all_rows(svc) == before

    # Boundary 3: UnifiedInputPipeline + MainAgent end-to-end
    ma = MainAgent()
    set_main_agent(ma)
    pipeline = UnifiedInputPipeline(main_agent=ma)
    with (
        patch("interaction.voice.speak.speak"),
        patch("events.user_stream.emit_user_event"),
        patch.object(ma, "_classify_with_model", side_effect=AssertionError("Must not call cloud LLM")),
    ):
        pipeline.submit("VOICE", bad_utterance, {"session_id": "sess_omission", "turn_id": "t_bad"})
    assert _snapshot_all_rows(svc) == before


def test_wp1_layer2_and_layer3_block_bad_model_proposed_value_while_allowing_open_ended_values(isolated_env):
    """Layer 3 validates Qwen/cloud proposals identically; open-ended categories/values still succeed."""
    svc = get_memory_service()
    _seed_editor_and_java(svc, session_id="sess_l3")
    before = _snapshot_all_rows(svc)
    ma = MainAgent()
    ctx = MainAgentContext(user_text="actually I prefer for programming", session_id="sess_l3", source="VOICE")

    bad_contract = IntentDecisionContract(
        intent_type=IntentType.MEMORY_OPERATION,
        confidence=0.98,
        normalized_user_request="actually I prefer for programming",
        original_text="actually I prefer for programming",
        session_id="sess_l3",
        memory_decision=MemoryDecisionPayload(
            operation="UPDATE",
            targets=[MemoryTargetSpec(operation="UPDATE", slot="programming_language", value="for programming")],
        ),
        metadata={"memory_operation": "UPDATE", "memory_slot": "programming_language", "memory_value": "for programming"},
    )
    validated = ma._validate_decision(bad_contract, ctx)
    assert validated.intent_type == IntentType.CLARIFICATION_REQUIRED
    assert validated.metadata.get("memory_clarification") is True
    assert _snapshot_all_rows(svc) == before

    # Open-ended unfamiliar categories & values (DuckDB, Zig) remain allowed without whitelists
    pipeline = UnifiedInputPipeline(main_agent=ma)
    with patch("interaction.voice.speak.speak"), patch("events.user_stream.emit_user_event"):
        pipeline.submit("TEXT", "Remember my preferred database is DuckDB.", {"session_id": "sess_l3", "turn_id": "t_db"})
        pipeline.submit("VOICE", "Actually I prefer Zig for programming.", {"session_id": "sess_l3", "turn_id": "t_zig"})

    db_item = svc.store.get_by_key("preference.database")
    zig_item = svc.store.get_by_key("preference.programming_language")
    assert db_item is not None and db_item.value == "DuckDB"
    assert zig_item is not None and zig_item.value == "Zig"


def test_wp2_read_only_recall_and_clarification_never_mutate_or_ask_to_save(isolated_env):
    """Dec 8 read fault: 'which is my preferred programming language' recalls Java read-only; ambiguous read stays read-only."""
    svc = get_memory_service()
    _seed_editor_and_java(svc, session_id="sess_read")
    before = _snapshot_all_rows(svc)

    ma = MainAgent()
    set_main_agent(ma)
    pipeline = UnifiedInputPipeline(main_agent=ma)
    responses = []

    with (
        patch("interaction.voice.speak.speak", side_effect=lambda t, **kw: responses.append(t)),
        patch("events.user_stream.emit_user_event"),
        patch.object(ma, "_classify_with_model", side_effect=AssertionError("Must not call cloud LLM")),
    ):
        pipeline.submit("VOICE", "which is my preferred programming language", {"session_id": "sess_read", "turn_id": "t_r1"})
        assert responses[-1] == "Your preferred programming language is Java."
        assert _snapshot_all_rows(svc) == before

        # Ambiguous bare recall triggers read-only MEMORY_READ_CLARIFICATION, NEVER save/update
        pipeline.submit("VOICE", "What is my preference?", {"session_id": "sess_read", "turn_id": "t_r2"})
        assert "save" not in responses[-1].lower()
        p_read = get_pending_interaction_manager().get_active(session_id="sess_read")
        assert p_read is not None
        assert p_read.workflow_type == "MEMORY_READ_CLARIFICATION"
        assert p_read.original_operation == "RECALL"

        # Answering the read clarification recalls the value read-only without mutating SQLite
        pipeline.submit("VOICE", "programming language", {"session_id": "sess_read", "turn_id": "t_r3"})
        assert responses[-1] == "Your preferred programming language is Java."
        assert get_pending_interaction_manager().get_active(session_id="sess_read") is None
        assert _snapshot_all_rows(svc) == before

        # Even if local semantic model returns CLARIFICATION_REQUIRED on a question, Layer 3 enforces read-only
        async def _fake_qwen_clar(ctx_q, cancellation_token=None, timeout=None):
            return IntentDecisionContract(
                intent_type=IntentType.CLARIFICATION_REQUIRED,
                confidence=0.95,
                normalized_user_request=ctx_q.user_text,
                original_text=ctx_q.user_text,
                session_id=ctx_q.session_id,
                classification_reason="Local semantic ambiguous read",
            )

        with patch.object(ma, "_classify_with_local_semantic", side_effect=_fake_qwen_clar):
            q_dec = ma._validate_decision(
                IntentDecisionContract(
                    intent_type=IntentType.CLARIFICATION_REQUIRED,
                    confidence=0.95,
                    normalized_user_request="which is that thing I prefer?",
                    original_text="which is that thing I prefer?",
                    session_id="sess_read",
                ),
                MainAgentContext(user_text="which is that thing I prefer?", session_id="sess_read", source="VOICE"),
            )
            assert q_dec.metadata.get("intended_operation") == "RECALL"
            assert q_dec.metadata.get("workflow_type") == "MEMORY_READ_CLARIFICATION"
            assert "save" not in (q_dec.user_facing_clarification or "").lower()


def test_wp2_short_clarification_answers_dart_and_dot_rejection_and_cancel(isolated_env):
    """Accepts 'Dart' / 'Dart Language' when category known; rejects 'dot' / 'programming language dot language' without guessing."""
    svc = get_memory_service()
    _seed_editor_and_java(svc, session_id="sess_clar")
    ma = MainAgent()
    set_main_agent(ma)
    pipeline = UnifiedInputPipeline(main_agent=ma)
    responses = []

    with (
        patch("interaction.voice.speak.speak", side_effect=lambda t, **kw: responses.append(t)),
        patch("events.user_stream.emit_user_event"),
    ):
        pipeline.submit("VOICE", "actually I prefer for programming", {"session_id": "sess_clar", "turn_id": "t1"})
        assert svc.store.get_by_key("preference.programming_language").value == "Java"

        # Malformed noise answer 'dot' must NOT guess 'Dart' and must preserve pending category
        pipeline.submit("VOICE", "dot", {"session_id": "sess_clar", "turn_id": "t2"})
        assert svc.store.get_by_key("preference.programming_language").value == "Java"
        p_mid = get_pending_interaction_manager().get_active(session_id="sess_clar")
        assert p_mid is not None and p_mid.known_entities.get("candidate_slot") == "programming_language"

        # Malformed echoed garble 'programming language dot language' must NOT corrupt DB
        pipeline.submit("VOICE", "programming language dot language", {"session_id": "sess_clar", "turn_id": "t3"})
        assert svc.store.get_by_key("preference.programming_language").value == "Java"
        p_mid2 = get_pending_interaction_manager().get_active(session_id="sess_clar")
        assert p_mid2 is not None and p_mid2.known_entities.get("candidate_slot") == "programming_language"

        # Unrelated recall & chat do NOT clear pending
        pipeline.submit("VOICE", "which editor do I prefer?", {"session_id": "sess_clar", "turn_id": "t4"})
        assert responses[-1] == "Your preferred editor is VS Code."
        assert get_pending_interaction_manager().get_active(session_id="sess_clar") is not None

        # Valid concise answer 'Dart Language' resolves in 1 step
        pipeline.submit("VOICE", "Dart Language", {"session_id": "sess_clar", "turn_id": "t5"})
        cur = svc.store.get_by_key("preference.programming_language")
        assert cur is not None and cur.value == "Dart Language"
        assert get_pending_interaction_manager().get_active(session_id="sess_clar") is None

        # Cancel flow on another pending clarification
        pipeline.submit("VOICE", "Change my preferred editor to", {"session_id": "sess_clar", "turn_id": "t6"})
        assert get_pending_interaction_manager().get_active(session_id="sess_clar") is not None
        pipeline.submit("VOICE", "cancel", {"session_id": "sess_clar", "turn_id": "t7"})
        assert svc.store.get_by_key("preference.editor").value == "VS Code"
        assert get_pending_interaction_manager().get_active(session_id="sess_clar") is None


def test_wp3_real_websocket_cross_modal_voice_to_text_and_text_to_voice_and_guards(isolated_env):
    """Real WebSocket SUBMIT_COMMAND + ConversationSession VOICE cross-modal clarification, isolation, version conflict & duplicate protection."""
    from server.ws import WebSocketConnectionManager

    svc = get_memory_service()
    ed, java = _seed_editor_and_java(svc, session_id="sess_ws_11re")
    ma = MainAgent()
    set_main_agent(ma)
    pipeline = UnifiedInputPipeline(main_agent=ma)

    ws_mgr = WebSocketConnectionManager()
    fake_ws = MagicMock()
    sent_frames = []

    async def _send_text(payload: str):
        sent_frames.append(json.loads(payload))

    fake_ws.send_text = _send_text
    ws_mgr._active_connections.add(fake_ws)
    ws_mgr._connection_locks[fake_ws] = asyncio.Lock()
    ws_mgr._client_sessions[fake_ws] = "sess_ws_11re"

    fake_cs = MagicMock()
    fake_cs.session_id = "sess_ws_11re"
    fake_cs.conversation_id = "conv_ws_11re"

    responses = []
    with (
        patch("interaction.voice.session._global_conversation_session", fake_cs),
        patch("server.ws.get_unified_pipeline", return_value=pipeline),
        patch("interaction.voice.speak.speak", side_effect=lambda t, **kw: responses.append(t)),
        patch("events.user_stream.emit_user_event"),
    ):
        # 1) VOICE -> incomplete update ('actually I prefer for programming')
        req1 = pipeline.submit(
            "VOICE",
            "actually I prefer for programming",
            {"session_id": "sess_ws_11re", "conversation_id": "conv_ws_11re", "turn_id": "v1"},
        )
        assert svc.store.get_by_key("preference.programming_language").value == "Java"
        p1 = get_pending_interaction_manager().get_active(session_id="sess_ws_11re")
        assert p1 is not None and p1.expected_record_version == 1

        # 2) Unrelated session & unrelated user MUST remain isolated
        assert get_pending_interaction_manager().get_active(session_id="other_session", user_id="default_user") is None
        assert get_pending_interaction_manager().get_active(session_id="sess_ws_11re", user_id="other_user") is None
        pipeline.submit("TEXT", "Rust", {"session_id": "other_session", "user_id": "default_user", "turn_id": "iso1"})
        assert svc.store.get_by_key("preference.programming_language").value == "Java"
        assert get_pending_interaction_manager().get_active(session_id="sess_ws_11re") is not None

        # 3) Real WebSocket TEXT SUBMIT_COMMAND ('My preferred programming language is Dart.') resolves VOICE clarification once
        asyncio.run(
            ws_mgr.handle_client_message(
                fake_ws,
                json.dumps({"type": "SUBMIT_COMMAND", "text": "My preferred programming language is Dart."}),
            )
        )
        assert any(f.get("type") == "COMMAND_ACCEPTED" for f in sent_frames)
        cur_lang = svc.store.get_by_key("preference.programming_language")
        cur_ed = svc.store.get_by_key("preference.editor")
        assert cur_lang is not None and cur_lang.value == "Dart" and cur_lang.memory_id != java.memory_id
        assert cur_ed is not None and cur_ed.value == "VS Code"
        assert svc.get(java.memory_id).status == MemoryStatus.SUPERSEDED
        assert get_pending_interaction_manager().get_active(session_id="sess_ws_11re") is None

        # 4) Duplicate answer protection (second identical submission causes zero extra mutations)
        before_dup = _snapshot_all_rows(svc)
        asyncio.run(
            ws_mgr.handle_client_message(
                fake_ws,
                json.dumps({"type": "SUBMIT_COMMAND", "text": "My preferred programming language is Dart."}),
            )
        )
        assert _snapshot_all_rows(svc) == before_dup

        # 5) Reversed flow: WebSocket TEXT starts pending editor clarification, VOICE 'Cursor' resolves
        asyncio.run(
            ws_mgr.handle_client_message(
                fake_ws,
                json.dumps({"type": "SUBMIT_COMMAND", "text": "Change my preferred editor to"}),
            )
        )
        assert svc.store.get_by_key("preference.editor").value == "VS Code"
        p_ed = get_pending_interaction_manager().get_active(session_id="sess_ws_11re")
        assert p_ed is not None and p_ed.known_entities.get("candidate_slot") == "editor"

        pipeline.submit("VOICE", "Cursor", {"session_id": "sess_ws_11re", "conversation_id": "conv_ws_11re", "turn_id": "v2"})
        assert svc.store.get_by_key("preference.editor").value == "Cursor"
        assert get_pending_interaction_manager().get_active(session_id="sess_ws_11re") is None

        # 6) Stale record version / memory_id conflict protection
        pipeline.submit("VOICE", "actually I prefer for programming", {"session_id": "sess_ws_11re", "turn_id": "v3"})
        p_stale = get_pending_interaction_manager().get_active(session_id="sess_ws_11re")
        assert p_stale is not None and p_stale.expected_memory_id == cur_lang.memory_id
        # External mutation changes Dart -> Go (new memory_id)
        svc.remember("Remember my preferred programming language is Go")
        assert svc.store.get_by_key("preference.programming_language").value == "Go"
        # Submitting answer 'Elixir' bound to stale p_stale rejects stale overwrite
        conflict_dec = IntentDecisionContract(
            intent_type=IntentType.MEMORY_OPERATION,
            confidence=0.97,
            normalized_user_request="Elixir",
            original_text="Elixir",
            session_id="sess_ws_11re",
            memory_decision=MemoryDecisionPayload(
                operation="UPDATE",
                targets=[MemoryTargetSpec(operation="UPDATE", slot="programming_language", value="Elixir")],
            ),
            metadata={
                "memory_operation": "UPDATE",
                "memory_slot": "programming_language",
                "memory_value": "Elixir",
                "pending_interaction_id": p_stale.goal_id,
                "expected_record_version": p_stale.expected_record_version,
                "expected_memory_id": p_stale.expected_memory_id,
                "expected_key": "preference.programming_language",
                "raw_payload": "Actually, change my preferred programming language to Elixir",
            },
        )
        with patch.object(ma, "classify_sync", return_value=conflict_dec):
            pipeline.submit("VOICE", "Elixir", {"session_id": "sess_ws_11re", "turn_id": "v4"})
        assert svc.store.get_by_key("preference.programming_language").value == "Go"
        assert "changed since we started clarifying" in responses[-1].lower()


def test_wp4_background_privacy_blocks_cloud_egress_for_private_preferences_and_allows_normal_work(isolated_env):
    """EpisodicMemoryManager must never send private preference/clarification/secret content to cloud LLM or cloud embeddings."""
    ep = get_episodic_memory_manager()
    cloud_chat_calls = []
    cloud_emb_calls = []

    def _fake_chat(**kwargs):
        cloud_chat_calls.append(kwargs)
        return {
            "text": json.dumps({
                "meaningful": True,
                "summary": "Worked on Sam AI Assistant memory validation",
                "people": [],
                "applications": ["VS Code"],
                "project": "ai-assistant",
                "websites": [],
                "topic": "Engineering",
                "importance": 7,
                "emotion": "focused",
                "follow_up": "",
            })
        }

    def _fake_emb(text):
        cloud_emb_calls.append(text)
        return {"embedding": [0.1, 0.2, 0.3]}

    with (
        patch("providers.llm.gateway.generate_chat", side_effect=_fake_chat),
        patch("providers.llm.gateway.generate_embeddings", side_effect=_fake_emb),
    ):
        # 1) Episode containing private preference & clarification utterances -> ZERO cloud calls
        ep.log_conversation_message("user", "actually I prefer for programming")
        ep.log_conversation_message("assistant", "Your preference phrase was incomplete, which preference category should I save?")
        ep.log_conversation_message("user", "My preferred programming language is Dart.")
        assert ep.current_episode.contains_private_content is True
        ep.commit_current_episode("Topic changed", synchronous=True)
        assert cloud_chat_calls == []
        assert cloud_emb_calls == []

        # 2) Explicit private remember & private query & private daily summary -> ZERO cloud calls
        ep.remember_explicitly("remember this: my preferred programming language is Dart", [])
        ep.retrieve_relevant_memories("which is my preferred programming language")
        assert cloud_chat_calls == []
        assert cloud_emb_calls == []

        # 3) Legitimate non-private work episode still summarizes normally
        ep.log_conversation_message("user", "Reviewed test_phase11re architecture documentation in VS Code.")
        ep.commit_current_episode("Coding session ended", synchronous=True)
        assert len(cloud_chat_calls) == 1
        assert len(cloud_emb_calls) == 1
