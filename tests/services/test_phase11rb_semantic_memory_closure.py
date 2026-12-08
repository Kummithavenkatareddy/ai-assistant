"""Phase 11R-B Focused Acceptance Tests: Semantic Memory Operations & Residual Runtime Closure."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from agents.main_agent import MainAgent, MainAgentContext
from bootstrap.composition import build_runtime, reset_runtime
from bootstrap.lifecycle import shutdown, startup
from contracts.agents.intent import IntentType
from interaction.context.manager import ContextManager, DefaultMemoryProvider
from interaction.input_pipeline import UnifiedInputPipeline
from interaction.sessions.context import SessionContext, TurnContext
from interaction.voice.session import ConversationSession, ConversationSessionState
from interaction.voice.tts import TTSRuntime
from memory import reset_memory_singletons
from memory.episodic_memory import (
    EpisodeState,
    EpisodicMemoryManager,
    allow_episodic_background,
    shutdown_episodic_background,
)
from memory.models import MemoryItem, MemoryStatus, MemoryType
from memory.service.memory_service import get_memory_service
from persistence.database import reset_in_memory_connections
from persistence.task_state_store import TaskStateStore
from services.assistant_manager import AssistantManager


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
    yield {"tmp_path": tmp_path, "mem_db": mem_db, "sam_db": sam_db}
    shutdown_episodic_background(timeout_sec=0.5)
    allow_episodic_background()
    reset_memory_singletons()
    reset_in_memory_connections()


def test_01_implicit_programming_language_preference_and_key_sanitation(isolated_env):
    """Scenario 1: 'I prefer Python' stores under preference.programming_language, never preference.python."""
    pipeline = UnifiedInputPipeline()
    responses = []
    with patch("interaction.voice.speak.speak", side_effect=lambda t, **kw: responses.append(t)), patch(
        "events.user_stream.emit_user_event",
        side_effect=lambda ev, text, **kw: responses.append(text) if ev == "SAM_RESPONSE" else None,
    ):
        req_id = pipeline.submit(
            source="TEXT",
            text="I prefer Python",
            metadata={"session_id": "s11rb_1", "turn_id": "t1"},
        )
        assert req_id

    svc = get_memory_service()
    bad = svc.store.get_by_key("preference.python")
    good = svc.store.get_by_key("preference.programming_language")
    assert bad is None
    assert good is not None
    assert good.status == MemoryStatus.ACTIVE
    assert good.value == "Python"
    assert responses
    assert "programming language" in responses[-1].lower()
    assert "preferred python is python" not in responses[-1].lower()


def test_02_explicit_programming_language_preference_write(isolated_env):
    """Scenario 2: Explicit programming-language preference storage works cleanly."""
    pipeline = UnifiedInputPipeline()
    spoken = []
    with patch("interaction.voice.speak.speak", side_effect=lambda t, **kw: spoken.append(t)):
        pipeline.submit(
            source="VOICE",
            text="Remember my favorite programming language is Rust",
            metadata={"session_id": "s11rb_2", "turn_id": "t1"},
        )

    good = get_memory_service().store.get_by_key("preference.programming_language")
    assert good is not None
    assert good.value == "Rust"
    assert good.status == MemoryStatus.ACTIVE
    assert any("rust" in s.lower() and "programming language" in s.lower() for s in spoken)


def test_03_held_out_natural_recall_paraphrases_local_and_privacy_guard(isolated_env, monkeypatch):
    """Scenario 3: Held-out natural recall queries + Qwen structured memory + zero Cloud preference leakage."""
    pipeline = UnifiedInputPipeline()
    responses = []
    with patch("interaction.voice.speak.speak", side_effect=lambda t, **kw: responses.append(t)), patch(
        "events.user_stream.emit_user_event",
        side_effect=lambda ev, text, **kw: responses.append(text) if ev == "SAM_RESPONSE" else None,
    ):
        pipeline.submit(
            source="VOICE",
            text="Remember my preferred editor is Antigravity IDE.",
            metadata={"session_id": "s11rb_3", "turn_id": "t1"},
        )
        pipeline.submit(
            source="TEXT",
            text="I prefer Python",
            metadata={"session_id": "s11rb_3", "turn_id": "t2"},
        )

        # Held-out natural paraphrases across TEXT and VOICE
        for idx, (src, phrase, expected) in enumerate(
            [
                ("TEXT", "What programming language do I prefer?", "python"),
                ("VOICE", "which programming language do I prefer", "python"),
                ("VOICE", "which editor I will prefer", "antigravity"),
                ("TEXT", "What language do I usually write code in?", "python"),
                ("VOICE", "Could you check which IDE I use?", "antigravity"),
            ],
            start=3,
        ):
            responses.clear()
            pipeline.submit(
                source=src,
                text=phrase,
                metadata={"session_id": "s11rb_3", "turn_id": f"t{idx}"},
            )
            assert any(expected in s.lower() for s in responses), f"Missed recall for '{phrase}': {responses}"

    # Verify private preference queries NEVER fall back to external Cloud model
    agent = MainAgent()
    with patch.object(
        agent,
        "_classify_with_model",
        side_effect=AssertionError("Private preference must never hit Cloud fallback"),
    ):
        with patch.object(agent, "_classify_deterministic", return_value=None):
            with patch.object(agent, "_classify_with_local_semantic", return_value=None):
                res = agent.classify_sync(
                    MainAgentContext(
                        user_text="Do I like Emacs or VS Code as my personal editor preference?",
                        source="TEXT",
                        session_id="s11rb_3_priv",
                    )
                )
                assert res.intent_type == IntentType.CLARIFICATION_REQUIRED
                assert res.metadata.get("layer") == "L1_PRIVACY_GUARD"

    # Verify structured Qwen3-4B memory extraction path when enabled cleanly
    monkeypatch.setenv("SAM_DISABLE_LOCAL_SEMANTIC_ROUTING", "0")
    fake_lcp = MagicMock()
    fake_lcp.is_loaded.return_value = True
    fake_lcp.model_name = "qwen3-4b"
    fake_lcp.generate.return_value = json.dumps(
        {
            "intent_type": "MEMORY_OPERATION",
            "confidence": 0.96,
            "reason": "Structured local semantic memory recall",
            "memory_operation": "RECALL",
            "memory_category": "programming_language",
            "memory_query": "coding stack",
        }
    )
    agent2 = MainAgent(local_routing_runtime=fake_lcp)
    with patch.object(agent2, "_classify_deterministic", return_value=None):
        res2 = agent2.classify_sync(
            MainAgentContext(
                user_text="Check my stored coding language preference",
                source="TEXT",
                session_id="s11rb_3_qwen",
            )
        )
        assert res2.intent_type == IntentType.MEMORY_OPERATION
        assert res2.metadata.get("memory_operation") == "RECALL"
        assert res2.metadata.get("memory_slot") == "programming_language"


def test_04_contextual_preference_correction(isolated_env):
    """Scenario 4: 'Actually, I prefer Java now' resolves recent context & supersedes previous value cleanly."""
    pipeline = UnifiedInputPipeline()
    spoken = []
    with patch("interaction.voice.speak.speak", side_effect=lambda t, **kw: spoken.append(t)):
        pipeline.submit(
            source="TEXT",
            text="What programming language do I prefer?",
            metadata={"session_id": "s11rb_4", "turn_id": "t0"},
        )
        pipeline.submit(
            source="TEXT",
            text="I prefer Python",
            metadata={"session_id": "s11rb_4", "turn_id": "t1"},
        )
        pipeline.submit(
            source="VOICE",
            text="Actually, I prefer Java now",
            metadata={"session_id": "s11rb_4", "turn_id": "t2"},
        )
        spoken.clear()
        pipeline.submit(
            source="TEXT",
            text="What programming language do I prefer?",
            metadata={"session_id": "s11rb_4", "turn_id": "t3"},
        )

    cur = get_memory_service().store.get_by_key("preference.programming_language")
    assert cur is not None
    assert cur.value == "Java"
    assert any("java" in s.lower() for s in spoken)


def test_05_real_subprocess_restart_recall_before_change(isolated_env):
    """Scenario 5: Fresh subprocess recalls BOTH editor and programming_language before any mutation."""
    root = str(Path(__file__).resolve().parents[2])
    env = os.environ.copy()
    env["TESTING"] = "1"
    env["SAM_DATA_DIR"] = str(isolated_env["tmp_path"])
    env["SAM_MEMORY_DATABASE_PATH"] = str(isolated_env["mem_db"])
    env["SAM_DATABASE_PATH"] = str(isolated_env["sam_db"])
    env["SAM_DISABLE_LOCAL_SEMANTIC_ROUTING"] = "1"

    write_script = (
        "import sys; from unittest.mock import patch; "
        "from interaction.input_pipeline import UnifiedInputPipeline; "
        "p = UnifiedInputPipeline(); "
        "out = []; "
        "patch_obj = patch('interaction.voice.speak.speak', side_effect=lambda t, **kw: out.append(t)); "
        "patch_obj.start(); "
        "p.submit('VOICE', 'Remember my preferred editor is Antigravity IDE', {'session_id': 's_sub', 'turn_id': 't1'}); "
        "p.submit('TEXT', 'I prefer Python', {'session_id': 's_sub', 'turn_id': 't2'}); "
        "patch_obj.stop(); "
        "print('|'.join(out))"
    )
    r1 = subprocess.run([sys.executable, "-c", write_script], cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    assert r1.returncode == 0, r1.stderr

    recall_script = (
        "from unittest.mock import patch; "
        "from interaction.input_pipeline import UnifiedInputPipeline; "
        "p = UnifiedInputPipeline(); "
        "out = []; "
        "patch_obj = patch('interaction.voice.speak.speak', side_effect=lambda t, **kw: out.append(t)); "
        "patch_obj.start(); "
        "p.submit('VOICE', 'which programming language do I prefer', {'session_id': 's_sub2', 'turn_id': 't1'}); "
        "p.submit('VOICE', 'which editor I will prefer', {'session_id': 's_sub2', 'turn_id': 't2'}); "
        "patch_obj.stop(); "
        "print('|'.join(out))"
    )
    r2 = subprocess.run([sys.executable, "-c", recall_script], cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    assert r2.returncode == 0, r2.stderr
    low = r2.stdout.lower()
    assert "python" in low
    assert "antigravity" in low


def test_06_unknown_and_ambiguous_preference_fail_closed(isolated_env):
    """Scenario 6: Unknown preference reports absent accurately; ambiguous writes/recalls ask clarification."""
    pipeline = UnifiedInputPipeline()
    responses = []
    with patch("interaction.voice.speak.speak", side_effect=lambda t, **kw: responses.append(t)), patch(
        "events.user_stream.emit_user_event",
        side_effect=lambda ev, text, **kw: responses.append(text) if ev == "SAM_RESPONSE" else None,
    ):
        pipeline.submit(
            source="TEXT",
            text="What database do I prefer?",
            metadata={"session_id": "s11rb_6", "turn_id": "t1"},
        )
        assert any("don't know" in s.lower() or "isn't stored" in s.lower() for s in responses), f"Got: {responses}"

        # Direct MemoryService policy check on truly ambiguous implicit preference (never invents preference.<val>)
        svc = get_memory_service()
        item = svc.remember("I prefer xyzzy123")
        assert item is None
        assert svc._last_policy_decision is not None
        assert svc._last_policy_decision.action == "CLARIFY"
        assert svc.store.get_by_key("preference.xyzzy123") is None


def test_07_08_specific_forget_and_ambiguous_bulk_forget(isolated_env):
    """Scenarios 7 & 8: Specific forget deletes only target; ambiguous bulk forget mutates 0 records."""
    pipeline = UnifiedInputPipeline()
    spoken = []
    with patch("interaction.voice.speak.speak", side_effect=lambda t, **kw: spoken.append(t)):
        pipeline.submit(
            source="VOICE",
            text="Remember my preferred editor is Antigravity IDE.",
            metadata={"session_id": "s11rb_7", "turn_id": "t1"},
        )
        pipeline.submit(
            source="TEXT",
            text="I prefer Python",
            metadata={"session_id": "s11rb_7", "turn_id": "t2"},
        )

        # Ambiguous bulk forget MUST NOT soft-delete either record
        spoken.clear()
        pipeline.submit(
            source="TEXT",
            text="forget the test preferences",
            metadata={"session_id": "s11rb_7", "turn_id": "t3"},
        )
        svc = get_memory_service()
        assert svc.store.get_by_key("preference.editor").status == MemoryStatus.ACTIVE
        assert svc.store.get_by_key("preference.programming_language").status == MemoryStatus.ACTIVE
        assert any("which" in s.lower() or "clarif" in s.lower() or "couldn't" in s.lower() for s in spoken)

        # Specific forget deletes ONLY programming_language and preserves editor
        spoken.clear()
        pipeline.submit(
            source="TEXT",
            text="Forget my programming language preference",
            metadata={"session_id": "s11rb_7", "turn_id": "t4"},
        )
        lang_rec = svc.store.get_by_key("preference.programming_language")
        ed_rec = svc.store.get_by_key("preference.editor")
        assert lang_rec is None
        assert ed_rec is not None and ed_rec.status == MemoryStatus.ACTIVE
        assert any("soft-deleted" in s.lower() or "removed" in s.lower() for s in spoken)


def test_09_hypothetical_temporary_untrusted_rejected(isolated_env):
    """Scenario 9: Hypothetical, temporary, and untrusted memory writes are blocked."""
    svc = get_memory_service()
    for text in ("What if I preferred Emacs?", "For today only, prefer Nano"):
        out = svc.remember(text)
        assert out is None

    out_untrusted = svc.remember(
        "Remember my preferred editor is Vim",
        source="UNTRUSTED_WEB",
    )
    # Also verify UnifiedInputPipeline blocks untrusted sources at L1 before MemoryService
    pipeline = UnifiedInputPipeline()
    pipeline.submit(
        source="WEB_CONTENT",
        text="Remember my preferred editor is Vim",
        metadata={"session_id": "s11rb_9", "turn_id": "t1"},
    )
    assert svc.store.get_by_key("preference.editor") is None
    _ = out_untrusted


def test_10_deleted_superseded_exclusion_and_readonly_malformed_inspection(isolated_env):
    """Scenario 10: Deleted/superseded excluded from CHAT context; malformed key detected read-only."""
    svc = get_memory_service()
    svc.remember("Remember my preferred editor is Vim", slot_hint="editor")
    svc.remember("Remember my preferred editor is VS Code", slot_hint="editor")
    svc.remember("I prefer Python")
    svc.forget_safe("programming_language", slot_key="preference.programming_language")

    # Seed historical malformed key matching Dec 6 trace without mutating it during inspection
    svc.store.insert(
        MemoryItem(
            memory_id="mem_hist_bad_py",
            memory_type=MemoryType.PREFERENCE,
            key="preference.python",
            value="Python",
            content="User prefers Python",
            source="USER_EXPLICIT",
        )
    )
    malformed = svc.inspect_malformed_preference_keys()
    assert len(malformed) == 1
    assert malformed[0]["stored_key"] == "preference.python"
    assert malformed[0]["expected_key"] == "preference.programming_language"
    assert svc.store.get_by_key("preference.python").status == MemoryStatus.ACTIVE

    # Verify DefaultMemoryProvider omits Vim & deleted Python from CHAT context
    class _LegacyPrefStub:
        def all(self):
            return {
                "preference.editor": "Vim",
                "preference.programming_language": "Python",
            }

    mem_stub = MagicMock()
    mem_stub.preferences = _LegacyPrefStub()
    provider = DefaultMemoryProvider()
    with patch("memory.service.memory_service.get_memory_service", return_value=svc):
        with patch("memory.memory_manager.get_memory", return_value=mem_stub):
            items = provider.get_relevant_memories("editor programming language", limit=5)
            contents = " ".join(f"{i.key}: {i.value}".lower() for i in items)
            assert "vs code" in contents
            assert "vim" not in contents
            assert "programming_language" not in contents


def test_11_wake_cue_and_startup_greeting_ack_metadata(isolated_env):
    """Scenario 11: Wake cue and startup greeting emit unique request_ids with session & generation."""
    captured = []
    session = ConversationSession()
    session._client_session_id = "client-sess-99"
    with patch(
        "interaction.voice.speak.speak",
        side_effect=lambda *a, **kw: captured.append(kw),
    ):
        session.activate()
    assert len(captured) == 1
    assert str(captured[0]["request_id"]).startswith(f"WAKE-ACK-{session.session_id}-")
    assert captured[0]["response_generation"] == session._response_generation
    session.stop()

    greet_calls = []
    with patch("services.assistant_manager.WakeWordService"), patch(
        "services.assistant_manager.ConfigManager"
    ):
        mgr = AssistantManager()
        with patch.object(
            mgr.speech,
            "speak",
            side_effect=lambda *a, **kw: greet_calls.append(kw),
        ):
            mgr.release_initial_greeting(speak_tts=True)
            time.sleep(0.05)
    assert len(greet_calls) == 1
    assert str(greet_calls[0]["request_id"]).startswith("GREETING-")
    assert greet_calls[0]["response_generation"] == 0


def test_12_tts_playback_stopped_ack_dedup_and_stale_gen_guard(isolated_env):
    """Scenario 12: TTSRuntime drops bare STOP(gen=None), stale gens, and duplicate STOP ACKs."""
    rt = TTSRuntime()
    events = []
    try:
        ev = threading.Event()
        with rt._state_lock:
            rt._active_request_id = "TTS-000100"
            rt._active_client_session_id = "sess-a"
            rt._active_response_generation = 4
            rt._client_playback_event = ev

        with patch.object(rt, "_set_state", side_effect=lambda st, rid, extra=None: events.append((st, rid, extra))):
            # Bare STOP with gen=None ignored cleanly
            rt.on_client_playback_stopped_ack(request_id="STOP", session_id="sess-a", response_generation=None)
            assert len(events) == 0
            assert not ev.is_set()

            # Older generation ignored cleanly
            rt.on_client_playback_stopped_ack(request_id="TTS-000099", session_id="sess-a", response_generation=3)
            assert len(events) == 0
            assert not ev.is_set()

            # Valid matching ACK transitions & unblocks once; duplicate is ignored
            rt.on_client_playback_stopped_ack(request_id="TTS-000100", session_id="sess-a", response_generation=4, latency_ms=1.2)
            rt.on_client_playback_stopped_ack(request_id="TTS-000100", session_id="sess-a", response_generation=4, latency_ms=1.3)
            assert len(events) == 1
            assert ev.is_set()
    finally:
        rt.shutdown()


def test_13_speech_stop_interrupts_without_cancelling_unrelated_task(isolated_env):
    """Scenario 13: 'okay stop' resolves to STOP_SPEECH and preserves unrelated running background task."""
    store = TaskStateStore(db_path=str(isolated_env["mem_db"]))
    task_id = "task_unrelated_bg_1"
    store.record_task_created(
        task_id=task_id,
        workflow_id="wf_bg_1",
        action="Download dataset",
        status="RUNNING",
    )

    pipeline = UnifiedInputPipeline()
    pipeline._orchestrator = MagicMock()
    spoken = []
    interrupted = []
    with patch("interaction.voice.speak.speak", side_effect=lambda t, **kw: spoken.append(t)), patch(
        "interaction.voice.speak.interrupt_speech",
        side_effect=lambda **kw: interrupted.append(kw),
    ):
        pipeline.submit(
            source="VOICE",
            text="okay stop",
            metadata={
                "session_id": "s11rb_13",
                "turn_id": "t_stop_1",
                "speech_playback_active": True,
                "recent_speech_or_barge_in": True,
                "response_generation": 2,
            },
        )

    assert len(interrupted) == 1
    rec = store.get_canonical_task(task_id)
    assert rec is not None and rec.status == "RUNNING"
    pipeline._orchestrator.handle_cancellation_request.assert_not_called()
    assert not any("which task" in s.lower() for s in spoken)


def test_14_episodic_shutdown_ownership_and_late_write_discard(isolated_env):
    """Scenario 14: Shutdown blocks new commits, cancels queued tasks, and discards late OpenRouter completion."""
    allow_episodic_background()
    mgr = EpisodicMemoryManager()

    # Phase A: verify shutdown cancels queued commits and discards an in-flight summarization completion
    started = threading.Event()
    release_llm = threading.Event()
    inserted_calls = []

    def slow_gateway(prompt: str) -> str:
        started.set()
        release_llm.wait(timeout=3.0)
        return json.dumps(
            {
                "meaningful": True,
                "summary": "Late post-shutdown episode that must never persist",
                "importance": 8,
            }
        )

    ep1 = EpisodeState()
    ep1.conversations.append({"role": "user", "content": "Hello"})
    ep2 = EpisodeState()
    ep2.conversations.append({"role": "user", "content": "Queued item"})

    with patch("memory.episodic_memory._summarize_with_gateway", side_effect=slow_gateway), patch(
        "providers.llm.gateway.generate_embeddings",
        side_effect=lambda txt: inserted_calls.append(txt) or {"embedding": [0.1, 0.2]},
    ):
        mgr._commit_episode_async_ref = mgr._commit_episode_in_background
        from memory.episodic_memory import _submit_episodic_background

        fut1 = _submit_episodic_background(mgr._commit_episode_in_background, ep1, "test_active")
        fut2 = _submit_episodic_background(mgr._commit_episode_in_background, ep2, "test_queued")
        assert fut1 is not None and fut2 is not None
        assert started.wait(timeout=2.0)

        # Begin bounded shutdown while fut1 is running inside slow_gateway & fut2 is queued
        stats = shutdown_episodic_background(timeout_sec=0.05)
        assert stats["shutting_down"] is True
        assert stats["cancelled_queued"] == 1
        assert stats["timed_out_in_flight"] == 1

        # New submission after shutdown must be rejected immediately
        fut3 = _submit_episodic_background(mgr._commit_episode_in_background, ep2, "test_after")
        assert fut3 is None

        # Let slow_gateway finish AFTER shutdown and verify zero embeddings & zero DB rows written
        release_llm.set()
        fut1.result(timeout=2.0)

    assert inserted_calls == []
    with mgr._db.conn() as c:
        count = c.execute("SELECT COUNT(*) FROM episodic_memories").fetchone()[0]
    assert count == 0
