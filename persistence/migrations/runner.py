"""Canonical SQLite schema migration runner and ledger for SAM persistence."""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence


class SchemaMigrationError(RuntimeError):
    """Raised when a SQLite schema migration fails or encounters an incompatible table layout."""


@dataclass(frozen=True)
class MigrationSpec:
    """Declarative SQLite schema migration unit."""

    migration_id: str
    logical_domain: str
    description: str
    apply: Callable[[sqlite3.Connection], None]


_SCHEMA_MIGRATIONS_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    migration_id   TEXT PRIMARY KEY,
    logical_domain TEXT NOT NULL,
    description    TEXT NOT NULL DEFAULT '',
    applied_at_utc REAL NOT NULL
)
"""


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def get_table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    """Return the set of column names for ``table_name``, or empty set if absent."""
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    cols: set[str] = set()
    for row in rows:
        try:
            cols.add(row["name"])
        except (TypeError, KeyError, IndexError):
            cols.add(row[1])
    return cols


def get_applied_migrations(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    """Return applied schema_migrations rows in application order."""
    if not _table_exists(conn, "schema_migrations"):
        return []
    rows = conn.execute(
        "SELECT migration_id, logical_domain, description, applied_at_utc "
        "FROM schema_migrations ORDER BY applied_at_utc ASC, migration_id ASC"
    ).fetchall()
    result: List[Dict[str, Any]] = []
    for row in rows:
        if isinstance(row, sqlite3.Row):
            result.append(dict(row))
        else:
            result.append(
                {
                    "migration_id": row[0],
                    "logical_domain": row[1],
                    "description": row[2],
                    "applied_at_utc": row[3],
                }
            )
    return result


def run_migrations(
    conn: sqlite3.Connection,
    migrations: Sequence[MigrationSpec],
    *,
    lock: Optional[threading.RLock] = None,
) -> List[str]:
    """Apply pending migrations idempotently inside an atomic transaction."""
    if not migrations:
        return []

    def _execute_batch() -> List[str]:
        # Fast read check to avoid acquiring a write lock when schema is already up to date.
        if _table_exists(conn, "schema_migrations"):
            existing = {
                row[0]
                for row in conn.execute("SELECT migration_id FROM schema_migrations").fetchall()
            }
            if all(m.migration_id in existing for m in migrations):
                return []

        applied_now: List[str] = []
        started_tx = False
        savepoint: Optional[str] = None
        if conn.in_transaction:
            savepoint = f"sp_mig_{uuid.uuid4().hex[:8]}"
            conn.execute(f"SAVEPOINT {savepoint};")
        else:
            conn.execute("BEGIN IMMEDIATE;")
            started_tx = True

        try:
            conn.execute(_SCHEMA_MIGRATIONS_DDL)
            existing = {
                row[0]
                for row in conn.execute("SELECT migration_id FROM schema_migrations").fetchall()
            }
            for spec in migrations:
                if spec.migration_id in existing:
                    continue
                spec.apply(conn)
                conn.execute(
                    """
                    INSERT INTO schema_migrations (migration_id, logical_domain, description, applied_at_utc)
                    VALUES (?, ?, ?, ?)
                    """,
                    (spec.migration_id, spec.logical_domain, spec.description, time.time()),
                )
                existing.add(spec.migration_id)
                applied_now.append(spec.migration_id)

            if savepoint is not None:
                conn.execute(f"RELEASE SAVEPOINT {savepoint};")
            elif started_tx:
                conn.execute("COMMIT;")
            return applied_now
        except Exception as exc:
            if savepoint is not None:
                try:
                    conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint};")
                    conn.execute(f"RELEASE SAVEPOINT {savepoint};")
                except Exception:
                    pass
            elif started_tx:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
            if isinstance(exc, SchemaMigrationError):
                raise
            raise SchemaMigrationError(f"SQLite schema migration failed: {exc}") from exc

    if lock is not None:
        with lock:
            return _execute_batch()
    return _execute_batch()


__all__ = [
    "MigrationSpec",
    "SchemaMigrationError",
    "get_applied_migrations",
    "get_table_columns",
    "run_migrations",
]
