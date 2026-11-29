"""Phase 9R-C1 isolated MemoryManager vs LayeredMemoryManager episodic_memories schema conflict tests."""

from __future__ import annotations

import sqlite3
from unittest.mock import patch

import pytest

from persistence.task_state_store import TaskStateStore
from memory.layered_memory_manager import EpisodicMemoryRecord, LayeredMemoryManager
from memory.memory_manager import MemoryManager, reset_memory


def _get_table_columns(db_path: str, table: str) -> list[str]:
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        return [r[1] for r in rows]
    finally:
        conn.close()


def _reset_memory_singletons() -> None:
    reset_memory()
    LayeredMemoryManager.reset_instance()
    TaskStateStore.set_instance(None)


def test_mm_only_bootstrap_and_read_write(tmp_path):
    """MemoryManager initializes its own episodic_memories schema and supports episodic read/write."""
    _reset_memory_singletons()
    db_file = str(tmp_path / "mm_only.db")
    mm = MemoryManager(db_file)
    cols = _get_table_columns(db_file, "episodic_memories")
    assert set(cols) == {
        "id",
        "timestamp",
        "summary",
        "people",
        "applications",
        "project",
        "websites",
        "topic",
        "duration",
        "importance",
        "emotion",
        "follow_up",
        "embedding",
    }
    ok, _ = mm.remember("preference", "theme", "dark")
    assert ok is True
    assert "dark" in mm.recall("theme")

    with mm._db.conn() as c:
        c.execute(
            "INSERT INTO episodic_memories (timestamp, summary, people, applications, topic) VALUES (CURRENT_TIMESTAMP, ?, ?, ?, ?)",
            ("Reviewed Phase 9R-C1 architecture", '["Alice"]', '["VSCode"]', "architecture"),
        )
        row = c.execute("SELECT summary, people FROM episodic_memories").fetchone()
    assert row["summary"] == "Reviewed Phase 9R-C1 architecture"


def test_lmm_only_bootstrap_and_read_write(tmp_path):
    """Phase 9R-C5: LayeredMemoryManager initializes task_episode_strategies and reads/writes episodes."""
    _reset_memory_singletons()
    db_file = str(tmp_path / "lmm_only.db")
    task_store = TaskStateStore(db_path=str(tmp_path / "tasks.db"))
    lmm = LayeredMemoryManager(db_path=db_file, task_store=task_store)
    cols = _get_table_columns(db_file, "task_episode_strategies")
    assert set(cols) == {
        "episode_id",
        "task_type",
        "goal",
        "summary",
        "successful_strategy",
        "tool_sequence",
        "outcome",
        "lessons_learned",
        "timestamp",
    }
    stored = lmm.store_episodic_memory(
        EpisodicMemoryRecord(
            episode_id="ep_rc1_1",
            task_type="whatsapp_send",
            goal="Send status update",
            summary="Sent update cleanly",
            successful_strategy="Single step send",
            tool_sequence=["whatsapp.send_message"],
            outcome="SUCCESS",
        )
    )
    assert stored is True
    episodes = lmm.search_episodic_memories(task_type="whatsapp_send")
    assert len(episodes) == 1
    assert episodes[0].summary == "Sent update cleanly"


def test_shared_db_mm_then_lmm_reproduces_schema_conflict(tmp_path):
    """Phase 9R-C5: Bootstrapping MemoryManager then LayeredMemoryManager on a shared DB succeeds cleanly."""
    _reset_memory_singletons()
    shared_db = str(tmp_path / "shared_mm_first.db")
    task_store = TaskStateStore(db_path=shared_db)
    mm = MemoryManager(shared_db)
    lmm = LayeredMemoryManager(db_path=shared_db, task_store=task_store)
    assert set(_get_table_columns(shared_db, "episodic_memories")) >= {"id", "summary", "people"}
    assert set(_get_table_columns(shared_db, "task_episode_strategies")) >= {"episode_id", "successful_strategy"}
    assert mm.remember("preference", "theme", "dark")[0] is True
    assert lmm.store_episodic_memory(
        EpisodicMemoryRecord(
            episode_id="ep_shared_1",
            task_type="search",
            goal="Search docs",
            summary="Found docs",
            successful_strategy="Direct lookup",
            tool_sequence=[],
        )
    ) is True


def test_shared_db_lmm_then_mm_reproduces_episodic_query_conflict(tmp_path):
    """Phase 9R-C5: Bootstrapping LayeredMemoryManager then MemoryManager keeps both schemas intact."""
    _reset_memory_singletons()
    shared_db = str(tmp_path / "shared_lmm_first.db")
    task_store = TaskStateStore(db_path=shared_db)
    lmm = LayeredMemoryManager(db_path=shared_db, task_store=task_store)
    mm = MemoryManager(shared_db)

    ok_contact, _ = mm.remember("contact", "Bob", "+910000000001")
    assert ok_contact is True
    with mm._db.conn() as conn:
        rows = conn.execute("SELECT timestamp, summary, people, applications, topic FROM episodic_memories").fetchall()
        assert rows == []
    assert lmm.store_episodic_memory(
        EpisodicMemoryRecord(
            episode_id="ep_shared_2",
            task_type="music",
            goal="Play jazz",
            summary="Played jazz",
            successful_strategy="Spotify play",
            tool_sequence=[],
        )
    ) is True


def test_legacy_preexisting_mm_db_blocks_shared_lmm_migration(tmp_path):
    """Phase 9R-C5: Pre-existing legacy MemoryManager schema coexists cleanly with LayeredMemoryManager."""
    _reset_memory_singletons()
    legacy_db = str(tmp_path / "legacy_preexisting.db")
    conn = sqlite3.connect(legacy_db)
    try:
        conn.execute(
            """
            CREATE TABLE episodic_memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                summary TEXT NOT NULL,
                people TEXT,
                applications TEXT,
                project TEXT,
                websites TEXT,
                topic TEXT,
                duration INTEGER,
                importance INTEGER DEFAULT 5,
                emotion TEXT,
                follow_up TEXT,
                embedding TEXT
            )
            """
        )
        conn.execute("INSERT INTO episodic_memories (summary, people) VALUES ('legacy entry', '[]')")
        conn.commit()
    finally:
        conn.close()

    lmm = LayeredMemoryManager(db_path=legacy_db, task_store=TaskStateStore(db_path=str(tmp_path / "t.db")))
    with sqlite3.connect(legacy_db) as check_conn:
        row = check_conn.execute("SELECT summary FROM episodic_memories").fetchone()
        assert row[0] == "legacy entry"
    assert lmm.store_episodic_memory(
        EpisodicMemoryRecord(
            episode_id="ep_leg_mm_1",
            task_type="check",
            goal="Verify",
            summary="Verified cleanly",
            successful_strategy="Single call",
            tool_sequence=[],
        )
    ) is True


def test_separate_db_paths_avoid_conflict_and_keep_startup_unblocked(tmp_path, monkeypatch):
    """Using separate isolated DB paths avoids schema conflict, and fresh FastAPI startup does not invoke LMM."""
    _reset_memory_singletons()
    mm_db = str(tmp_path / "mm_iso.db")
    lmm_db = str(tmp_path / "lmm_iso.db")
    task_db = str(tmp_path / "tasks_iso.db")

    mm = MemoryManager(mm_db)
    lmm = LayeredMemoryManager(db_path=lmm_db, task_store=TaskStateStore(db_path=task_db))
    ok, _ = mm.remember("preference", "editor", "neovim")
    assert ok is True
    assert lmm.store_episodic_memory(
        EpisodicMemoryRecord(
            episode_id="ep_sep_1",
            task_type="check",
            goal="g",
            summary="Separate LMM works",
            successful_strategy="s",
            tool_sequence=[],
        )
    )

    # Verify active FastAPI startup path never instantiates LayeredMemoryManager
    sam_dir = tmp_path / "startup_iso"
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("SAM_DATA_DIR", str(sam_dir))
    monkeypatch.setenv("SAM_DATABASE_PATH", str(sam_dir / "database" / "server.db"))
    monkeypatch.setenv("SAM_LOG_DIR", str(sam_dir / "logs"))
    monkeypatch.setenv("SAM_AUTH_TOKEN", "test-token-9rc1")

    with patch.object(LayeredMemoryManager, "__init__", side_effect=AssertionError("LayeredMemoryManager must not run at startup")):
        from fastapi.testclient import TestClient
        from server.app import app

        with TestClient(app) as client:
            resp = client.get("/health")
            assert resp.status_code == 200
