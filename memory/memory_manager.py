"""
Persistent memory manager for Buddy.

All data lives in database/memory.db with four tables:

  contacts     — facts Buddy knows about people
  preferences  — user settings / key-value pairs
  shortcuts    — named file paths, URLs, or commands
  history      — log of every command Buddy processed

Public API (module-level helpers):
    remember(category, key, value)  → bool
    recall(query)                   → str   (human-readable answer)
    forget(category, key)           → bool
    log_history(command, action, params, result)
    
    # Table-specific CRUD
    contacts.add / get / update / delete / search
    preferences.set / get / delete / all
    shortcuts.add / get / update / delete / search
    history.add / recent / search
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Optional

from logs.logger import logger

_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "database", "memory.db",
)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ===========================================================================
# Database bootstrap
# ===========================================================================

class _DB:
    """Low-level SQLite wrapper shared by all table managers."""

    def __init__(self, path: str) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.path = path
        self._bootstrap()

    @contextmanager
    def conn(self):
        c = sqlite3.connect(self.path)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.close()

    def _bootstrap(self) -> None:
        with self.conn() as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS contacts (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    name       TEXT    NOT NULL,
                    relation   TEXT    NOT NULL DEFAULT '',
                    notes      TEXT    NOT NULL DEFAULT '',
                    created_at TEXT    NOT NULL,
                    updated_at TEXT    NOT NULL
                );

                CREATE TABLE IF NOT EXISTS preferences (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    key        TEXT    NOT NULL UNIQUE,
                    value      TEXT    NOT NULL,
                    updated_at TEXT    NOT NULL
                );

                CREATE TABLE IF NOT EXISTS shortcuts (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    name        TEXT    NOT NULL UNIQUE,
                    target      TEXT    NOT NULL,
                    description TEXT    NOT NULL DEFAULT '',
                    created_at  TEXT    NOT NULL,
                    updated_at  TEXT    NOT NULL
                );

                CREATE TABLE IF NOT EXISTS history (
                    id        INTEGER PRIMARY KEY AUTOINCREMENT,
                    command   TEXT    NOT NULL,
                    action    TEXT    NOT NULL,
                    params    TEXT    NOT NULL DEFAULT '{}',
                    result    TEXT    NOT NULL DEFAULT 'success',
                    timestamp TEXT    NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_contacts_name
                    ON contacts(name COLLATE NOCASE);
                CREATE INDEX IF NOT EXISTS idx_shortcuts_name
                    ON shortcuts(name COLLATE NOCASE);
                CREATE INDEX IF NOT EXISTS idx_history_ts
                    ON history(timestamp DESC);
            """)
        logger.info(f"[Memory] DB ready: {self.path}")


# ===========================================================================
# Contacts table manager
# ===========================================================================

class ContactsTable:
    """CRUD for the contacts table — facts about people."""

    def __init__(self, db: _DB) -> None:
        self._db = db

    def add(self, name: str, relation: str = "", notes: str = "") -> bool:
        """Insert or replace a contact. Returns True on success."""
        now = _now()
        try:
            with self._db.conn() as c:
                existing = c.execute(
                    "SELECT id FROM contacts WHERE name = ? COLLATE NOCASE",
                    (name,)
                ).fetchone()
                if existing:
                    c.execute(
                        "UPDATE contacts SET relation=?, notes=?, updated_at=? WHERE id=?",
                        (relation, notes, now, existing["id"]),
                    )
                else:
                    c.execute(
                        "INSERT INTO contacts (name, relation, notes, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (name, relation, notes, now, now),
                    )
            logger.info(f"[Memory:contacts] Saved '{name}': relation={relation!r}, notes={notes!r}")
            return True
        except Exception as exc:
            logger.error(f"[Memory:contacts] add failed: {exc}")
            return False

    def get(self, name: str) -> Optional[dict]:
        """Return a contact by name (case-insensitive), or None."""
        with self._db.conn() as c:
            row = c.execute(
                "SELECT * FROM contacts WHERE name = ? COLLATE NOCASE", (name,)
            ).fetchone()
        return dict(row) if row else None

    def search(self, query: str) -> list[dict]:
        """Return all contacts whose name or relation contains the query."""
        q = f"%{query}%"
        with self._db.conn() as c:
            rows = c.execute(
                "SELECT * FROM contacts WHERE name LIKE ? OR relation LIKE ? OR notes LIKE ? "
                "COLLATE NOCASE ORDER BY name",
                (q, q, q),
            ).fetchall()
        return [dict(r) for r in rows]

    def update(self, name: str, relation: str = None, notes: str = None) -> bool:
        """Patch fields on an existing contact. Returns False if not found."""
        existing = self.get(name)
        if not existing:
            logger.warning(f"[Memory:contacts] update: '{name}' not found.")
            return False
        new_relation = relation if relation is not None else existing["relation"]
        new_notes    = notes    if notes    is not None else existing["notes"]
        return self.add(name, new_relation, new_notes)

    def delete(self, name: str) -> bool:
        """Delete a contact by name. Returns True if deleted."""
        with self._db.conn() as c:
            cur = c.execute(
                "DELETE FROM contacts WHERE name = ? COLLATE NOCASE", (name,)
            )
            deleted = cur.rowcount > 0
        if deleted:
            logger.info(f"[Memory:contacts] Deleted '{name}'.")
        return deleted

    def all(self) -> list[dict]:
        with self._db.conn() as c:
            rows = c.execute("SELECT * FROM contacts ORDER BY name").fetchall()
        return [dict(r) for r in rows]


# ===========================================================================
# Preferences table manager
# ===========================================================================

class PreferencesTable:
    """CRUD for the preferences table — user settings as key-value pairs."""

    def __init__(self, db: _DB) -> None:
        self._db = db

    def set(self, key: str, value: str) -> bool:
        """Upsert a preference. Returns True on success."""
        now = _now()
        try:
            with self._db.conn() as c:
                c.execute(
                    "INSERT INTO preferences (key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (key.lower(), value, now),
                )
            logger.info(f"[Memory:preferences] Set '{key}' = {value!r}")
            return True
        except Exception as exc:
            logger.error(f"[Memory:preferences] set failed: {exc}")
            return False

    def get(self, key: str) -> Optional[str]:
        """Return a preference value by key, or None."""
        with self._db.conn() as c:
            row = c.execute(
                "SELECT value FROM preferences WHERE key = ? COLLATE NOCASE", (key,)
            ).fetchone()
        return row["value"] if row else None

    def delete(self, key: str) -> bool:
        """Delete a preference. Returns True if deleted."""
        with self._db.conn() as c:
            cur = c.execute(
                "DELETE FROM preferences WHERE key = ? COLLATE NOCASE", (key,)
            )
            deleted = cur.rowcount > 0
        if deleted:
            logger.info(f"[Memory:preferences] Deleted '{key}'.")
        return deleted

    def all(self) -> list[dict]:
        with self._db.conn() as c:
            rows = c.execute(
                "SELECT key, value, updated_at FROM preferences ORDER BY key"
            ).fetchall()
        return [dict(r) for r in rows]


# ===========================================================================
# Shortcuts table manager
# ===========================================================================

class ShortcutsTable:
    """CRUD for the shortcuts table — named file paths, URLs, or commands."""

    def __init__(self, db: _DB) -> None:
        self._db = db

    def add(self, name: str, target: str, description: str = "") -> bool:
        """Insert or replace a shortcut. Returns True on success."""
        now = _now()
        try:
            with self._db.conn() as c:
                c.execute(
                    "INSERT INTO shortcuts (name, target, description, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(name) DO UPDATE SET "
                    "  target=excluded.target, "
                    "  description=excluded.description, "
                    "  updated_at=excluded.updated_at",
                    (name, target, description, now, now),
                )
            logger.info(f"[Memory:shortcuts] Saved '{name}' => {target!r}")
            return True
        except Exception as exc:
            logger.error(f"[Memory:shortcuts] add failed: {exc}")
            return False

    def get(self, name: str) -> Optional[dict]:
        """Return a shortcut by name (case-insensitive), or None."""
        with self._db.conn() as c:
            row = c.execute(
                "SELECT * FROM shortcuts WHERE name = ? COLLATE NOCASE", (name,)
            ).fetchone()
        return dict(row) if row else None

    def search(self, query: str) -> list[dict]:
        """Return shortcuts whose name, target, or description contains the query."""
        q = f"%{query}%"
        with self._db.conn() as c:
            rows = c.execute(
                "SELECT * FROM shortcuts WHERE name LIKE ? OR target LIKE ? OR description LIKE ? "
                "COLLATE NOCASE ORDER BY name",
                (q, q, q),
            ).fetchall()
        return [dict(r) for r in rows]

    def update(self, name: str, target: str = None, description: str = None) -> bool:
        """Patch a shortcut. Returns False if not found."""
        existing = self.get(name)
        if not existing:
            logger.warning(f"[Memory:shortcuts] update: '{name}' not found.")
            return False
        new_target = target      if target      is not None else existing["target"]
        new_desc   = description if description is not None else existing["description"]
        return self.add(name, new_target, new_desc)

    def delete(self, name: str) -> bool:
        """Delete a shortcut by name. Returns True if deleted."""
        with self._db.conn() as c:
            cur = c.execute(
                "DELETE FROM shortcuts WHERE name = ? COLLATE NOCASE", (name,)
            )
            deleted = cur.rowcount > 0
        if deleted:
            logger.info(f"[Memory:shortcuts] Deleted '{name}'.")
        return deleted

    def all(self) -> list[dict]:
        with self._db.conn() as c:
            rows = c.execute("SELECT * FROM shortcuts ORDER BY name").fetchall()
        return [dict(r) for r in rows]


# ===========================================================================
# History table manager
# ===========================================================================

class HistoryTable:
    """Append-only log of every command Buddy processed."""

    def __init__(self, db: _DB) -> None:
        self._db = db

    def add(
        self,
        command: str,
        action: str,
        params: dict | None = None,
        result: str = "success",
    ) -> bool:
        try:
            with self._db.conn() as c:
                c.execute(
                    "INSERT INTO history (command, action, params, result, timestamp) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (command, action, json.dumps(params or {}), result, _now()),
                )
            return True
        except Exception as exc:
            logger.error(f"[Memory:history] log failed: {exc}")
            return False

    def recent(self, n: int = 10) -> list[dict]:
        """Return the n most-recent history entries."""
        with self._db.conn() as c:
            rows = c.execute(
                "SELECT * FROM history ORDER BY timestamp DESC, id DESC LIMIT ?", (n,)
            ).fetchall()
        return [dict(r) for r in rows]

    def search(self, query: str) -> list[dict]:
        """Return history entries whose command or action contains the query."""
        q = f"%{query}%"
        with self._db.conn() as c:
            rows = c.execute(
                "SELECT * FROM history WHERE command LIKE ? OR action LIKE ? "
                "ORDER BY timestamp DESC, id DESC LIMIT 50",
                (q, q),
            ).fetchall()
        return [dict(r) for r in rows]


# ===========================================================================
# MemoryManager — unified facade
# ===========================================================================

class MemoryManager:
    """
    Unified interface for Buddy's persistent memory.

    Usage:
        mem = MemoryManager()
        mem.contacts.add("Rahul", relation="class representative")
        mem.shortcuts.add("DBMS notes", r"C:\\Users\\...\\DBMS")
        answer = mem.recall("Who is Rahul?")
    """

    def __init__(self, db_path: str = _DB_PATH) -> None:
        self._db       = _DB(db_path)
        self.contacts    = ContactsTable(self._db)
        self.preferences = PreferencesTable(self._db)
        self.shortcuts   = ShortcutsTable(self._db)
        self.history     = HistoryTable(self._db)

    # ------------------------------------------------------------------
    # High-level helpers used by main.py
    # ------------------------------------------------------------------

    def remember(self, category: str, key: str, value: str) -> tuple[bool, str]:
        """
        Store a memory. Called by the 'memory_store' action dispatcher.

        Args:
            category: 'contact', 'preference', or 'shortcut'.
            key:      Subject (e.g. 'Rahul', 'theme', 'DBMS notes').
            value:    Information to store.

        Returns:
            (success, human_readable_confirmation_string)
        """
        cat = category.lower().strip()
        if cat in ("contact", "person", "people"):
            ok = self.contacts.add(key, relation=value)
            msg = f"Got it. I'll remember that {key} is {value}." if ok else f"I couldn't save that memory."
        elif cat == "preference":
            ok = self.preferences.set(key, value)
            msg = f"Preference saved: {key} is {value}." if ok else "Couldn't save preference."
        elif cat in ("shortcut", "path", "folder", "location"):
            ok = self.shortcuts.add(key, target=value)
            msg = f"Shortcut saved: {key} points to {value}." if ok else "Couldn't save shortcut."
        else:
            # Default: try to infer from key/value content
            # Store as a preference (generic key-value)
            ok = self.preferences.set(key, value)
            msg = f"I'll remember: {key} is {value}." if ok else "Couldn't save that."

        logger.info(f"[Memory] remember category={cat!r}, key={key!r}, value={value!r} => {ok}")
        return ok, msg

    def recall(self, query: str) -> str:
        """
        Search all tables for information matching the query.

        Returns a human-readable answer string.
        """
        q = query.strip().lower()
        results: list[str] = []

        # 1. Contacts
        contacts = self.contacts.search(q)
        for c in contacts:
            parts = [f"{c['name']} is {c['relation']}"] if c["relation"] else [c["name"]]
            if c["notes"]:
                parts.append(c["notes"])
            results.append(". ".join(parts))

        # 2. Shortcuts
        shortcuts = self.shortcuts.search(q)
        for s in shortcuts:
            desc = f" ({s['description']})" if s["description"] else ""
            results.append(f"{s['name']}{desc} is at {s['target']}")

        # 3. Preferences
        # Try direct key match first
        pref_val = self.preferences.get(q)
        if pref_val:
            results.append(f"{q} is set to {pref_val}")

        if results:
            answer = ". ".join(results) + "."
            logger.info(f"[Memory] recall({q!r}) => {answer!r}")
            return answer

        logger.info(f"[Memory] recall({q!r}) => no match found.")
        return f"I don't have any memory about '{query}'."

    def forget(self, category: str, key: str) -> tuple[bool, str]:
        """Delete a memory. Returns (success, message)."""
        cat = category.lower().strip()
        if cat in ("contact", "person"):
            ok = self.contacts.delete(key)
        elif cat == "preference":
            ok = self.preferences.delete(key)
        elif cat in ("shortcut", "path", "folder"):
            ok = self.shortcuts.delete(key)
        else:
            ok = (
                self.contacts.delete(key) or
                self.preferences.delete(key) or
                self.shortcuts.delete(key)
            )
        msg = f"I've forgotten about {key}." if ok else f"I don't have a memory for {key!r}."
        return ok, msg

    def log(self, command: str, action: str, params: dict | None = None, result: str = "success") -> None:
        """Convenience wrapper for history.add()."""
        self.history.add(command, action, params, result)


# ===========================================================================
# Module-level singleton
# ===========================================================================

_manager: Optional[MemoryManager] = None


def get_memory() -> MemoryManager:
    """Return the shared MemoryManager instance."""
    global _manager
    if _manager is None:
        _manager = MemoryManager()
    return _manager


# Convenience shortcuts
def remember(category: str, key: str, value: str) -> tuple[bool, str]:
    return get_memory().remember(category, key, value)


def recall(query: str) -> str:
    return get_memory().recall(query)


def forget(category: str, key: str) -> tuple[bool, str]:
    return get_memory().forget(category, key)


def log_history(command: str, action: str, params: dict | None = None, result: str = "success") -> None:
    get_memory().log(command, action, params, result)
