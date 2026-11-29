"""Canonical versioned SQLite schema migrations for WhatsApp ContactDB."""

from __future__ import annotations

import sqlite3
import threading
from typing import List, Optional

from persistence.migrations.runner import MigrationSpec, get_table_columns, run_migrations


def _apply_contacts_base_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS contacts (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            name            TEXT    NOT NULL,
            phone           TEXT    NOT NULL UNIQUE,
            aliases         TEXT    NOT NULL DEFAULT '',
            phone_verified  INTEGER NOT NULL DEFAULT 0,
            source          TEXT    NOT NULL DEFAULT 'local_cache'
        )
        """
    )


def _apply_contacts_provenance_upgrade(conn: sqlite3.Connection) -> None:
    cols = get_table_columns(conn, "contacts")
    if not cols:
        return
    if "phone_verified" not in cols:
        conn.execute("ALTER TABLE contacts ADD COLUMN phone_verified INTEGER NOT NULL DEFAULT 0")
    if "source" not in cols:
        conn.execute("ALTER TABLE contacts ADD COLUMN source TEXT NOT NULL DEFAULT 'local_cache'")
    conn.execute("UPDATE contacts SET phone_verified = 0 WHERE source = 'demo'")


CONTACTS_MIGRATIONS = (
    MigrationSpec(
        migration_id="005_contacts_base_table",
        logical_domain="contacts",
        description="Create WhatsApp contacts cache table",
        apply=_apply_contacts_base_table,
    ),
    MigrationSpec(
        migration_id="006_contacts_provenance_upgrade",
        logical_domain="contacts",
        description="Ensure phone_verified and source provenance columns and demote demo rows",
        apply=_apply_contacts_provenance_upgrade,
    ),
)


def ensure_contacts_schema(
    conn: sqlite3.Connection,
    *,
    lock: Optional[threading.RLock] = None,
) -> List[str]:
    """Run canonical ContactDB schema migrations."""
    return run_migrations(conn, CONTACTS_MIGRATIONS, lock=lock)


__all__ = ["CONTACTS_MIGRATIONS", "ensure_contacts_schema"]
