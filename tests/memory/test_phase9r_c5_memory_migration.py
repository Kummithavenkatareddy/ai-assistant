"""Phase 9R-C5 Wave 6 matrix tests: lossless episodic_memories vs task_episode_strategies migration."""

from __future__ import annotations

import sqlite3
import pytest

from memory.layered_memory_manager import EpisodicMemoryRecord, LayeredMemoryManager
from memory.memory_manager import MemoryManager, reset_memory
from memory.storage.sqlite_store import AuthoritativeMemoryStore
from persistence.migrations import SchemaMigrationError, get_applied_migrations, get_table_columns
from persistence.task_state_store import TaskStateStore


def _reset_all() -> None:
    reset_memory()
    LayeredMemoryManager.reset_instance()
    TaskStateStore.set_instance(None)


def _create_legacy_lmm_db(db_file: str) -> None:
    with sqlite3.connect(db_file) as conn:
        conn.executescript(
            """
            CREATE TABLE episodic_memories (
                episode_id TEXT PRIMARY KEY,
                task_type TEXT NOT NULL DEFAULT '',
                goal TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT '',
                successful_strategy TEXT NOT NULL DEFAULT '',
                tool_sequence TEXT NOT NULL DEFAULT '[]',
                outcome TEXT NOT NULL DEFAULT 'SUCCESS',
                lessons_learned TEXT NOT NULL DEFAULT '',
                timestamp REAL NOT NULL
            );
            CREATE INDEX idx_episodic_type ON episodic_memories(task_type);
            INSERT INTO episodic_memories VALUES (
                'ep_old_1', 'email_send', 'Send report', 'Sent report cleanly',
                'Direct tool execution', '["mail.send"]', 'SUCCESS', 'Verify subject', 1700000001.0
            );
            INSERT INTO episodic_memories VALUES (
                'ep_old_2', 'browser_open', 'Open docs', 'Opened docs cleanly',
                'browser.open', '["browser.open"]', 'SUCCESS', 'Check URL', 1700000002.0
            );
            """
        )


def test_case1_case2_fresh_single_store_schemas(tmp_path):
    _reset_all()
    mm_db = str(tmp_path / "fresh_mm.db")
    lmm_db = str(tmp_path / "fresh_lmm.db")
    ts = TaskStateStore(db_path=str(tmp_path / "t.db"))

    _ = MemoryManager(mm_db)
    _ = LayeredMemoryManager(db_path=lmm_db, task_store=ts)

    with sqlite3.connect(mm_db) as c:
        assert {"id", "summary", "people", "applications"}.issubset(get_table_columns(c, "episodic_memories"))
    with sqlite3.connect(lmm_db) as c:
        assert {"episode_id", "task_type", "successful_strategy"}.issubset(
            get_table_columns(c, "task_episode_strategies")
        )


def test_case3_case4_shared_fresh_db_both_init_orders(tmp_path):
    _reset_all()
    db_a = str(tmp_path / "shared_mm_first.db")
    ts_a = TaskStateStore(db_path=db_a)
    mm_a = MemoryManager(db_a)
    lmm_a = LayeredMemoryManager(db_path=db_a, task_store=ts_a)
    assert mm_a.remember("preference", "lang", "python")[0]
    assert lmm_a.store_episodic_memory(
        EpisodicMemoryRecord("ep_a", "code", "Write tests", "Done", "TDD", [])
    )

    _reset_all()
    db_b = str(tmp_path / "shared_lmm_first.db")
    ts_b = TaskStateStore(db_path=db_b)
    lmm_b = LayeredMemoryManager(db_path=db_b, task_store=ts_b)
    mm_b = MemoryManager(db_b)
    assert lmm_b.store_episodic_memory(
        EpisodicMemoryRecord("ep_b", "code", "Refactor", "Done", "Modular", [])
    )
    assert mm_b.remember("preference", "mode", "fast")[0]


def test_case5_legacy_lmm_db_migrates_losslessly_when_mm_opens_first(tmp_path):
    _reset_all()
    db_file = str(tmp_path / "legacy_lmm_mm_first.db")
    _create_legacy_lmm_db(db_file)

    mm = MemoryManager(db_file)
    with sqlite3.connect(db_file) as c:
        assert {"id", "summary", "people"}.issubset(get_table_columns(c, "episodic_memories"))
        rows = c.execute("SELECT episode_id, goal FROM task_episode_strategies ORDER BY episode_id").fetchall()
        assert rows == [("ep_old_1", "Send report"), ("ep_old_2", "Open docs")]

    lmm = LayeredMemoryManager(db_path=db_file, task_store=TaskStateStore(db_path=str(tmp_path / "t.db")))
    found = lmm.search_episodic_memories(task_type="email_send")
    assert len(found) == 1 and found[0].episode_id == "ep_old_1"
    assert mm.remember("preference", "editor", "zed")[0]


def test_case6_legacy_lmm_db_migrates_losslessly_when_lmm_opens_first(tmp_path):
    _reset_all()
    db_file = str(tmp_path / "legacy_lmm_first.db")
    _create_legacy_lmm_db(db_file)

    lmm = LayeredMemoryManager(db_path=db_file, task_store=TaskStateStore(db_path=str(tmp_path / "t.db")))
    eps = lmm.search_episodic_memories(goal="Open docs")
    assert len(eps) == 1 and eps[0].episode_id == "ep_old_2"

    mm = MemoryManager(db_file)
    with mm._db.conn() as c:
        c.execute(
            "INSERT INTO episodic_memories (timestamp, summary, people, applications, topic) VALUES ('2026-01-01', 'User session', '[]', '[]', 'dev')"
        )
        assert c.execute("SELECT summary FROM episodic_memories").fetchone()[0] == "User session"


def test_case7_case8_unknown_or_corrupt_episodic_schema_fails_closed(tmp_path):
    _reset_all()
    bad_db = str(tmp_path / "corrupt_episodic.db")
    with sqlite3.connect(bad_db) as c:
        c.execute("CREATE TABLE episodic_memories (weird_col TEXT PRIMARY KEY, junk INT)")
        c.execute("INSERT INTO episodic_memories VALUES ('preserve_me', 1)")
        c.commit()

    with pytest.raises(SchemaMigrationError, match="Unrecognized existing 'episodic_memories'"):
        MemoryManager(bad_db)

    with pytest.raises(SchemaMigrationError, match="Unrecognized existing 'episodic_memories'"):
        LayeredMemoryManager(db_path=bad_db, task_store=TaskStateStore(db_path=str(tmp_path / "t2.db")))

    with sqlite3.connect(bad_db) as c:
        assert c.execute("SELECT weird_col FROM episodic_memories").fetchone()[0] == "preserve_me"


def test_case9_unified_single_sqlite_db_across_all_canonical_stores(tmp_path):
    _reset_all()
    unified_db = str(tmp_path / "unified.db")
    ts = TaskStateStore(db_path=unified_db)
    mm = MemoryManager(unified_db)
    lmm = LayeredMemoryManager(db_path=unified_db, task_store=ts)
    ams = AuthoritativeMemoryStore(db_path=unified_db)

    assert mm.remember("preference", "theme", "light")[0]
    assert lmm.store_episodic_memory(
        EpisodicMemoryRecord("ep_u1", "verify", "Unified DB", "All stores share DB", "Canonical", [])
    )
    assert ams is not None
    with sqlite3.connect(unified_db) as c:
        ids = {m["migration_id"] for m in get_applied_migrations(c)}
        assert {
            "001_task_approval_base_tables",
            "007_memory_legacy_episodic_migration",
            "008_memory_manager_tables",
            "009_layered_memory_tables",
            "010_authoritative_memory_tables",
        }.issubset(ids)
