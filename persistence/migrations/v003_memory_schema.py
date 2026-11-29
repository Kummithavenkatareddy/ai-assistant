"""Canonical SQLite schema migrations for memory stores and episodic_memories conflict resolution."""

from __future__ import annotations

import sqlite3
import threading
from typing import List, Optional

from persistence.migrations.runner import (
    MigrationSpec,
    SchemaMigrationError,
    get_table_columns,
    run_migrations,
)

_TASK_EPISODE_STRATEGIES_DDL = """
CREATE TABLE IF NOT EXISTS task_episode_strategies (
    episode_id          TEXT PRIMARY KEY,
    task_type           TEXT NOT NULL DEFAULT '',
    goal                TEXT NOT NULL DEFAULT '',
    summary             TEXT NOT NULL DEFAULT '',
    successful_strategy TEXT NOT NULL DEFAULT '',
    tool_sequence       TEXT NOT NULL DEFAULT '[]',
    outcome             TEXT NOT NULL DEFAULT 'SUCCESS',
    lessons_learned     TEXT NOT NULL DEFAULT '',
    timestamp           REAL NOT NULL
)
"""

_TASK_EPISODE_STRATEGIES_IDX = (
    "CREATE INDEX IF NOT EXISTS idx_task_episode_strat_type ON task_episode_strategies(task_type)"
)

_MEMORY_MANAGER_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS contacts (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        name       TEXT    NOT NULL,
        relation   TEXT    NOT NULL DEFAULT '',
        notes      TEXT    NOT NULL DEFAULT '',
        created_at TEXT    NOT NULL,
        updated_at TEXT    NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS preferences (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        key        TEXT    NOT NULL UNIQUE,
        value      TEXT    NOT NULL,
        updated_at TEXT    NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS shortcuts (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        name        TEXT    NOT NULL UNIQUE,
        target      TEXT    NOT NULL,
        description TEXT    NOT NULL DEFAULT '',
        created_at  TEXT    NOT NULL,
        updated_at  TEXT    NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS history (
        id        INTEGER PRIMARY KEY AUTOINCREMENT,
        command   TEXT    NOT NULL,
        action    TEXT    NOT NULL,
        params    TEXT    NOT NULL DEFAULT '{}',
        result    TEXT    NOT NULL DEFAULT 'success',
        timestamp TEXT    NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS projects (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        name       TEXT    NOT NULL UNIQUE,
        objective  TEXT    NOT NULL DEFAULT '',
        status     TEXT    NOT NULL DEFAULT 'active',
        created_at TEXT    NOT NULL,
        updated_at TEXT    NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS project_tasks (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL,
        task_text  TEXT    NOT NULL,
        status     TEXT    NOT NULL DEFAULT 'pending',
        created_at TEXT    NOT NULL,
        updated_at TEXT    NOT NULL,
        FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS session_summaries (
        id                  INTEGER PRIMARY KEY AUTOINCREMENT,
        summary_text        TEXT    NOT NULL,
        achievements        TEXT    NOT NULL DEFAULT '[]',
        next_suggested_task TEXT    NOT NULL DEFAULT '',
        timestamp           TEXT    NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS working_memories (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        project_name TEXT    NOT NULL DEFAULT 'global',
        content      TEXT    NOT NULL,
        importance   REAL    NOT NULL DEFAULT 5.0,
        frequency    INTEGER NOT NULL DEFAULT 1,
        is_pinned    INTEGER NOT NULL DEFAULT 0,
        created_at   TEXT    NOT NULL,
        updated_at   TEXT    NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS vision_history (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp  TEXT    NOT NULL,
        question   TEXT    NOT NULL,
        active_app TEXT    NOT NULL,
        analysis   TEXT    NOT NULL,
        provider   TEXT    NOT NULL,
        metrics    TEXT    NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS episodic_memories (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp    TEXT    NOT NULL,
        summary      TEXT    NOT NULL,
        people       TEXT    NOT NULL DEFAULT '[]',
        applications TEXT    NOT NULL DEFAULT '[]',
        project      TEXT    NOT NULL DEFAULT 'global',
        websites     TEXT    NOT NULL DEFAULT '[]',
        topic        TEXT    NOT NULL DEFAULT '',
        duration     REAL    NOT NULL DEFAULT 0.0,
        importance   INTEGER NOT NULL DEFAULT 5,
        emotion      TEXT    NOT NULL DEFAULT 'neutral',
        follow_up    TEXT    NOT NULL DEFAULT '',
        embedding    TEXT    NOT NULL DEFAULT '[]'
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS daily_summaries (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        date         TEXT    NOT NULL UNIQUE,
        summary_text TEXT    NOT NULL,
        timestamp    TEXT    NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_contacts_name ON contacts(name COLLATE NOCASE)",
    "CREATE INDEX IF NOT EXISTS idx_shortcuts_name ON shortcuts(name COLLATE NOCASE)",
    "CREATE INDEX IF NOT EXISTS idx_history_ts ON history(timestamp DESC)",
    "CREATE INDEX IF NOT EXISTS idx_working_memories_proj ON working_memories(project_name)",
    "CREATE INDEX IF NOT EXISTS idx_vision_history_ts ON vision_history(timestamp DESC)",
    "CREATE INDEX IF NOT EXISTS idx_episodic_memories_ts ON episodic_memories(timestamp DESC)",
)

_LAYERED_MEMORY_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS conversation_sessions (
        session_id      TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL DEFAULT '',
        active_topic    TEXT NOT NULL DEFAULT 'General',
        user_mood       TEXT NOT NULL DEFAULT 'neutral',
        turns           TEXT NOT NULL DEFAULT '[]',
        last_active_at  REAL NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_conv_sess_id ON conversation_sessions(session_id)",
    _TASK_EPISODE_STRATEGIES_DDL,
    _TASK_EPISODE_STRATEGIES_IDX,
    """
    CREATE TABLE IF NOT EXISTS semantic_knowledge (
        record_id        TEXT PRIMARY KEY,
        concept          TEXT NOT NULL DEFAULT '',
        category         TEXT NOT NULL DEFAULT '',
        content          TEXT NOT NULL DEFAULT '',
        related_entities TEXT NOT NULL DEFAULT '[]',
        confidence       REAL NOT NULL DEFAULT 1.0,
        source           TEXT NOT NULL DEFAULT 'USER_EXPLICIT',
        timestamp        REAL NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_semantic_cat ON semantic_knowledge(category)",
    """
    CREATE TABLE IF NOT EXISTS user_preferences (
        preference_id      TEXT PRIMARY KEY,
        key                TEXT UNIQUE NOT NULL,
        category           TEXT NOT NULL DEFAULT '',
        value              TEXT NOT NULL DEFAULT '',
        applicable_tools   TEXT NOT NULL DEFAULT '[]',
        applicable_intents TEXT NOT NULL DEFAULT '[]',
        timestamp          REAL NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_user_pref_cat ON user_preferences(category)",
)

_AUTHORITATIVE_MEMORY_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS persistent_memories (
        memory_id         TEXT PRIMARY KEY,
        memory_type       TEXT NOT NULL,
        key               TEXT NOT NULL DEFAULT '',
        value             TEXT NOT NULL,
        content           TEXT NOT NULL,
        entity_id         TEXT,
        user_id           TEXT NOT NULL DEFAULT 'default_user',
        source            TEXT NOT NULL DEFAULT 'USER_EXPLICIT',
        confidence        REAL NOT NULL DEFAULT 1.0,
        importance        REAL NOT NULL DEFAULT 5.0,
        created_at        REAL NOT NULL,
        updated_at        REAL NOT NULL,
        last_accessed_at  REAL NOT NULL,
        access_count      INTEGER NOT NULL DEFAULT 0,
        status            TEXT NOT NULL DEFAULT 'ACTIVE',
        version           INTEGER NOT NULL DEFAULT 1,
        embedding_version TEXT NOT NULL DEFAULT '1.0.0',
        sensitivity       TEXT NOT NULL DEFAULT 'INTERNAL',
        superseded_by     TEXT,
        metadata          TEXT NOT NULL DEFAULT '{}'
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_pm_type_status ON persistent_memories(memory_type, status)",
    "CREATE INDEX IF NOT EXISTS idx_pm_key ON persistent_memories(key, status)",
    "CREATE INDEX IF NOT EXISTS idx_pm_user ON persistent_memories(user_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_pm_updated ON persistent_memories(updated_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS memory_tombstones (
        memory_id  TEXT PRIMARY KEY,
        deleted_at REAL NOT NULL,
        reason     TEXT NOT NULL DEFAULT 'USER_FORGET'
    )
    """,
)

_MM_EXPECTED_COLS = {"id", "timestamp", "summary", "people"}
_LMM_LEGACY_COLS = {"episode_id", "task_type", "goal", "summary", "successful_strategy"}


def _migrate_conflicting_episodic_memories(conn: sqlite3.Connection) -> None:
    """Resolve historical MemoryManager vs LayeredMemoryManager episodic_memories collision losslessly."""
    cols = get_table_columns(conn, "episodic_memories")
    if not cols:
        return

    is_mm_shape = _MM_EXPECTED_COLS.issubset(cols)
    is_lmm_legacy_shape = _LMM_LEGACY_COLS.issubset(cols)

    if is_mm_shape and is_lmm_legacy_shape:
        raise SchemaMigrationError(
            "Hybrid/corrupt 'episodic_memories' table has both MemoryManager and LayeredMemoryManager columns."
        )

    if is_lmm_legacy_shape:
        conn.execute(_TASK_EPISODE_STRATEGIES_DDL)
        conn.execute(_TASK_EPISODE_STRATEGIES_IDX)
        # Fail closed if duplicate primary keys exist in task_episode_strategies with different content
        conflicts = conn.execute(
            """
            SELECT e.episode_id FROM episodic_memories e
            JOIN task_episode_strategies t ON e.episode_id = t.episode_id
            WHERE COALESCE(e.task_type, '') IS NOT COALESCE(t.task_type, '')
               OR COALESCE(e.goal, '') IS NOT COALESCE(t.goal, '')
               OR COALESCE(e.summary, '') IS NOT COALESCE(t.summary, '')
               OR COALESCE(e.successful_strategy, '') IS NOT COALESCE(t.successful_strategy, '')
               OR COALESCE(e.tool_sequence, '[]') IS NOT COALESCE(t.tool_sequence, '[]')
               OR COALESCE(e.outcome, 'SUCCESS') IS NOT COALESCE(t.outcome, 'SUCCESS')
               OR COALESCE(e.lessons_learned, '') IS NOT COALESCE(t.lessons_learned, '')
               OR ABS(COALESCE(e.timestamp, 0.0) - COALESCE(t.timestamp, 0.0)) > 1e-6
            """
        ).fetchall()
        if conflicts:
            raise SchemaMigrationError(
                f"Conflicting duplicate episode_id content detected during migration: {[r[0] for r in conflicts]}"
            )
        conn.execute(
            """
            INSERT OR IGNORE INTO task_episode_strategies (
                episode_id, task_type, goal, summary, successful_strategy,
                tool_sequence, outcome, lessons_learned, timestamp
            )
            SELECT
                episode_id,
                COALESCE(task_type, ''),
                COALESCE(goal, ''),
                COALESCE(summary, ''),
                COALESCE(successful_strategy, ''),
                COALESCE(tool_sequence, '[]'),
                COALESCE(outcome, 'SUCCESS'),
                COALESCE(lessons_learned, ''),
                COALESCE(timestamp, 0.0)
            FROM episodic_memories
            """
        )
        src_count = conn.execute("SELECT COUNT(*) FROM episodic_memories").fetchone()[0]
        matched_count = conn.execute(
            """
            SELECT COUNT(*) FROM episodic_memories e
            JOIN task_episode_strategies t ON e.episode_id = t.episode_id
            WHERE COALESCE(e.task_type, '') IS COALESCE(t.task_type, '')
              AND COALESCE(e.goal, '') IS COALESCE(t.goal, '')
              AND COALESCE(e.summary, '') IS COALESCE(t.summary, '')
              AND COALESCE(e.successful_strategy, '') IS COALESCE(t.successful_strategy, '')
              AND COALESCE(e.tool_sequence, '[]') IS COALESCE(t.tool_sequence, '[]')
              AND COALESCE(e.outcome, 'SUCCESS') IS COALESCE(t.outcome, 'SUCCESS')
              AND COALESCE(e.lessons_learned, '') IS COALESCE(t.lessons_learned, '')
              AND ABS(COALESCE(e.timestamp, 0.0) - COALESCE(t.timestamp, 0.0)) <= 1e-6
            """
        ).fetchone()[0]
        if matched_count != src_count:
            raise SchemaMigrationError(
                f"Episodic strategy content verification failed: matched {matched_count} of {src_count} source rows."
            )
        conn.execute("DROP INDEX IF EXISTS idx_episodic_type")
        conn.execute("DROP TABLE episodic_memories")
        return

    if is_mm_shape:
        return

    raise SchemaMigrationError(
        f"Unrecognized existing 'episodic_memories' column set ({sorted(cols)}); failing closed."
    )


def _apply_memory_manager_tables(conn: sqlite3.Connection) -> None:
    for stmt in _MEMORY_MANAGER_STATEMENTS:
        conn.execute(stmt)


def _apply_layered_memory_tables(conn: sqlite3.Connection) -> None:
    for stmt in _LAYERED_MEMORY_STATEMENTS:
        conn.execute(stmt)


def _apply_authoritative_memory_tables(conn: sqlite3.Connection) -> None:
    for stmt in _AUTHORITATIVE_MEMORY_STATEMENTS:
        conn.execute(stmt)


_MIGRATION_CONFLICT_RES = MigrationSpec(
    migration_id="007_memory_legacy_episodic_migration",
    logical_domain="memory",
    description="Relocate legacy LayeredMemoryManager episodic_memories rows into task_episode_strategies",
    apply=_migrate_conflicting_episodic_memories,
)

_MIGRATION_MM_TABLES = MigrationSpec(
    migration_id="008_memory_manager_tables",
    logical_domain="memory",
    description="Create canonical MemoryManager tables including user-activity episodic_memories",
    apply=_apply_memory_manager_tables,
)

_MIGRATION_LMM_TABLES = MigrationSpec(
    migration_id="009_layered_memory_tables",
    logical_domain="memory",
    description="Create canonical LayeredMemoryManager tables using task_episode_strategies",
    apply=_apply_layered_memory_tables,
)

_MIGRATION_AUTH_TABLES = MigrationSpec(
    migration_id="010_authoritative_memory_tables",
    logical_domain="memory",
    description="Create canonical AuthoritativeMemoryStore tables",
    apply=_apply_authoritative_memory_tables,
)

MEMORY_MANAGER_MIGRATIONS = (_MIGRATION_CONFLICT_RES, _MIGRATION_MM_TABLES)
LAYERED_MEMORY_MIGRATIONS = (_MIGRATION_CONFLICT_RES, _MIGRATION_LMM_TABLES)
AUTHORITATIVE_MEMORY_MIGRATIONS = (_MIGRATION_AUTH_TABLES,)


def ensure_memory_manager_schema(
    conn: sqlite3.Connection,
    *,
    lock: Optional[threading.RLock] = None,
) -> List[str]:
    return run_migrations(conn, MEMORY_MANAGER_MIGRATIONS, lock=lock)


def ensure_layered_memory_schema(
    conn: sqlite3.Connection,
    *,
    lock: Optional[threading.RLock] = None,
) -> List[str]:
    return run_migrations(conn, LAYERED_MEMORY_MIGRATIONS, lock=lock)


def ensure_authoritative_memory_schema(
    conn: sqlite3.Connection,
    *,
    lock: Optional[threading.RLock] = None,
) -> List[str]:
    return run_migrations(conn, AUTHORITATIVE_MEMORY_MIGRATIONS, lock=lock)


__all__ = [
    "AUTHORITATIVE_MEMORY_MIGRATIONS",
    "LAYERED_MEMORY_MIGRATIONS",
    "MEMORY_MANAGER_MIGRATIONS",
    "ensure_authoritative_memory_schema",
    "ensure_layered_memory_schema",
    "ensure_memory_manager_schema",
]
