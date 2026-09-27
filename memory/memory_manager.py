"""
Persistent memory manager for sam.

All data lives in database/memory.db with four tables:

  contacts     — facts sam knows about people
  preferences  — user settings / key-value pairs
  shortcuts    — named file paths, URLs, or commands
  history      — log of every command sam processed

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
import math
import time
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
        c = sqlite3.connect(self.path, timeout=30.0)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=30000")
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

                CREATE TABLE IF NOT EXISTS projects (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    name        TEXT    NOT NULL UNIQUE,
                    objective   TEXT    NOT NULL DEFAULT '',
                    status      TEXT    NOT NULL DEFAULT 'active',
                    created_at  TEXT    NOT NULL,
                    updated_at  TEXT    NOT NULL
                );

                CREATE TABLE IF NOT EXISTS project_tasks (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id  INTEGER NOT NULL,
                    task_text   TEXT    NOT NULL,
                    status      TEXT    NOT NULL DEFAULT 'pending',
                    created_at  TEXT    NOT NULL,
                    updated_at  TEXT    NOT NULL,
                    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS session_summaries (
                    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                    summary_text        TEXT    NOT NULL,
                    achievements        TEXT    NOT NULL DEFAULT '[]',
                    next_suggested_task TEXT    NOT NULL DEFAULT '',
                    timestamp           TEXT    NOT NULL
                );

                CREATE TABLE IF NOT EXISTS working_memories (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_name TEXT    NOT NULL DEFAULT 'global',
                    content      TEXT    NOT NULL,
                    importance   REAL    NOT NULL DEFAULT 5.0,
                    frequency    INTEGER NOT NULL DEFAULT 1,
                    is_pinned    INTEGER NOT NULL DEFAULT 0,
                    created_at   TEXT    NOT NULL,
                    updated_at   TEXT    NOT NULL
                );

                CREATE TABLE IF NOT EXISTS vision_history (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp   TEXT    NOT NULL,
                    question    TEXT    NOT NULL,
                    active_app  TEXT    NOT NULL,
                    analysis    TEXT    NOT NULL, -- JSON string
                    provider    TEXT    NOT NULL,
                    metrics     TEXT    NOT NULL  -- JSON string
                );

                CREATE TABLE IF NOT EXISTS episodic_memories (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp    TEXT    NOT NULL,
                    summary      TEXT    NOT NULL,
                    people       TEXT    NOT NULL DEFAULT '[]', -- JSON list
                    applications TEXT    NOT NULL DEFAULT '[]', -- JSON list
                    project      TEXT    NOT NULL DEFAULT 'global',
                    websites     TEXT    NOT NULL DEFAULT '[]', -- JSON list
                    topic        TEXT    NOT NULL DEFAULT '',
                    duration     REAL    NOT NULL DEFAULT 0.0,
                    importance   INTEGER NOT NULL DEFAULT 5,
                    emotion      TEXT    NOT NULL DEFAULT 'neutral',
                    follow_up    TEXT    NOT NULL DEFAULT '',
                    embedding    TEXT    NOT NULL DEFAULT '[]'  -- JSON list of floats
                );

                CREATE TABLE IF NOT EXISTS daily_summaries (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    date         TEXT    NOT NULL UNIQUE, -- YYYY-MM-DD
                    summary_text TEXT    NOT NULL,        -- Markdown summary
                    timestamp    TEXT    NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_contacts_name
                    ON contacts(name COLLATE NOCASE);
                CREATE INDEX IF NOT EXISTS idx_shortcuts_name
                    ON shortcuts(name COLLATE NOCASE);
                CREATE INDEX IF NOT EXISTS idx_history_ts
                    ON history(timestamp DESC);
                CREATE INDEX IF NOT EXISTS idx_working_memories_proj
                    ON working_memories(project_name);
                CREATE INDEX IF NOT EXISTS idx_vision_history_ts
                    ON vision_history(timestamp DESC);
                CREATE INDEX IF NOT EXISTS idx_episodic_memories_ts
                    ON episodic_memories(timestamp DESC);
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
    """Append-only log of every command sam processed."""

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
    Unified interface for sam's persistent memory.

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
        try:
            from memory.episodic_memory import get_episodic_memory_manager
            get_episodic_memory_manager().log_command(command, action, result)
        except Exception:
            pass


# ===========================================================================
# MemoryManagerV2 — persistent project aware working memory
# ===========================================================================

class MemoryManagerV2(MemoryManager):
    """
    Persistent memory manager V2 with working memory and project awareness tables.
    """
    
    # --- Projects API ---
    def add_project(self, name: str, objective: str = "") -> bool:
        now = _now()
        try:
            with self._db.conn() as c:
                c.execute(
                    "INSERT INTO projects (name, objective, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(name) DO UPDATE SET objective=excluded.objective, updated_at=excluded.updated_at",
                    (name, objective, now, now)
                )
            logger.info(f"[MemoryV2] Project '{name}' objective saved.")
            return True
        except Exception as e:
            logger.error(f"[MemoryV2] Failed to add project '{name}': {e}")
            return False

    def get_project(self, name: str) -> Optional[dict]:
        try:
            with self._db.conn() as c:
                row = c.execute("SELECT * FROM projects WHERE name = ?", (name,)).fetchone()
            return dict(row) if row else None
        except Exception as e:
            logger.error(f"[MemoryV2] Failed to get project '{name}': {e}")
            return None

    def all_projects(self) -> list[dict]:
        try:
            with self._db.conn() as c:
                rows = c.execute("SELECT * FROM projects ORDER BY name").fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            logger.error(f"[MemoryV2] Failed to fetch all projects: {e}")
            return []

    # --- Project Tasks API ---
    def add_project_task(self, project_name: str, task_text: str) -> bool:
        now = _now()
        try:
            with self._db.conn() as c:
                proj = c.execute("SELECT id FROM projects WHERE name = ?", (project_name,)).fetchone()
                if not proj:
                    c.execute(
                        "INSERT INTO projects (name, created_at, updated_at) VALUES (?, ?, ?)",
                        (project_name, now, now)
                    )
                    proj_id = c.execute("SELECT last_insert_rowid()").fetchone()[0]
                else:
                    proj_id = proj["id"]
                
                c.execute(
                    "INSERT INTO project_tasks (project_id, task_text, status, created_at, updated_at) "
                    "VALUES (?, ?, 'pending', ?, ?)",
                    (proj_id, task_text, now, now)
                )
            logger.info(f"[MemoryV2] Added task '{task_text}' to project '{project_name}'.")
            return True
        except Exception as e:
            logger.error(f"[MemoryV2] Failed to add task to project '{project_name}': {e}")
            return False

    def toggle_project_task(self, task_id: int) -> bool:
        now = _now()
        try:
            with self._db.conn() as c:
                task = c.execute("SELECT status FROM project_tasks WHERE id = ?", (task_id,)).fetchone()
                if not task:
                    logger.warning(f"[MemoryV2] Task {task_id} not found to toggle.")
                    return False
                new_status = "completed" if task["status"] == "pending" else "pending"
                c.execute(
                    "UPDATE project_tasks SET status = ?, updated_at = ? WHERE id = ?",
                    (new_status, now, task_id)
                )
            logger.info(f"[MemoryV2] Toggled task {task_id} status to '{new_status}'.")
            return True
        except Exception as e:
            logger.error(f"[MemoryV2] Failed to toggle task {task_id}: {e}")
            return False

    def delete_project_task(self, task_id: int) -> bool:
        try:
            with self._db.conn() as c:
                c.execute("DELETE FROM project_tasks WHERE id = ?", (task_id,))
            logger.info(f"[MemoryV2] Deleted task {task_id}.")
            return True
        except Exception as e:
            logger.error(f"[MemoryV2] Failed to delete task {task_id}: {e}")
            return False

    def get_project_tasks(self, project_name: str) -> list[dict]:
        try:
            with self._db.conn() as c:
                rows = c.execute(
                    "SELECT t.* FROM project_tasks t "
                    "JOIN projects p ON t.project_id = p.id "
                    "WHERE p.name = ? ORDER BY t.status DESC, t.id ASC",
                    (project_name,)
                ).fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            logger.error(f"[MemoryV2] Failed to fetch tasks for project '{project_name}': {e}")
            return []

    # --- Session Summaries API ---
    def add_session_summary(self, summary_text: str, achievements: list[str], next_suggested_task: str) -> bool:
        try:
            achievements_json = json.dumps(achievements)
            with self._db.conn() as c:
                c.execute(
                    "INSERT INTO session_summaries (summary_text, achievements, next_suggested_task, timestamp) "
                    "VALUES (?, ?, ?, ?)",
                    (summary_text, achievements_json, next_suggested_task, _now())
                )
            logger.info("[MemoryV2] Added new session summary.")
            return True
        except Exception as e:
            logger.error(f"[MemoryV2] Failed to add session summary: {e}")
            return False

    def get_latest_session_summary(self) -> Optional[dict]:
        try:
            with self._db.conn() as c:
                row = c.execute(
                    "SELECT * FROM session_summaries ORDER BY timestamp DESC, id DESC LIMIT 1"
                ).fetchone()
            if row:
                d = dict(row)
                try:
                    d["achievements"] = json.loads(d["achievements"])
                except Exception:
                    d["achievements"] = []
                return d
            return None
        except Exception as e:
            logger.error(f"[MemoryV2] Failed to get latest session summary: {e}")
            return None

    def all_session_summaries(self) -> list[dict]:
        try:
            with self._db.conn() as c:
                rows = c.execute("SELECT * FROM session_summaries ORDER BY timestamp DESC").fetchall()
            res = []
            for r in rows:
                d = dict(r)
                try:
                    d["achievements"] = json.loads(d["achievements"])
                except Exception:
                    d["achievements"] = []
                res.append(d)
            return res
        except Exception as e:
            logger.error(f"[MemoryV2] Failed to fetch all session summaries: {e}")
            return []

    # --- Working Memories API ---
    def add_working_memory(self, content: str, project_name: str = "global", importance: float = 5.0) -> bool:
        now = _now()
        clean_content = content.strip()
        try:
            with self._db.conn() as c:
                existing = c.execute(
                    "SELECT id, frequency, importance FROM working_memories WHERE project_name = ? AND content = ? COLLATE NOCASE",
                    (project_name, clean_content)
                ).fetchone()
                if existing:
                    new_freq = int(existing["frequency"]) + 1
                    new_imp = max(float(existing["importance"]), float(importance))
                    c.execute(
                        "UPDATE working_memories SET frequency = ?, importance = ?, updated_at = ? WHERE id = ?",
                        (new_freq, new_imp, now, existing["id"])
                    )
                else:
                    c.execute(
                        "INSERT INTO working_memories (project_name, content, importance, frequency, is_pinned, created_at, updated_at) "
                        "VALUES (?, ?, ?, 1, 0, ?, ?)",
                        (project_name, clean_content, importance, now, now)
                    )
            logger.info(f"[MemoryV2] Saved working memory: '{clean_content[:30]}...'")
            return True
        except Exception as e:
            logger.error(f"[MemoryV2] Failed to save working memory: {e}")
            return False

    def pin_working_memory(self, memory_id: int, is_pinned: bool) -> bool:
        now = _now()
        val = 1 if is_pinned else 0
        try:
            with self._db.conn() as c:
                c.execute(
                    "UPDATE working_memories SET is_pinned = ?, updated_at = ? WHERE id = ?",
                    (val, now, memory_id)
                )
            logger.info(f"[MemoryV2] Toggled pin on memory {memory_id} to {is_pinned}.")
            return True
        except Exception as e:
            logger.error(f"[MemoryV2] Failed to pin working memory {memory_id}: {e}")
            return False

    def delete_working_memory(self, memory_id: int) -> bool:
        try:
            with self._db.conn() as c:
                c.execute("DELETE FROM working_memories WHERE id = ?", (memory_id,))
            logger.info(f"[MemoryV2] Deleted working memory {memory_id}.")
            return True
        except Exception as e:
            logger.error(f"[MemoryV2] Failed to delete working memory {memory_id}: {e}")
            return False

    def edit_working_memory(self, memory_id: int, new_content: str) -> bool:
        now = _now()
        try:
            with self._db.conn() as c:
                c.execute(
                    "UPDATE working_memories SET content = ?, updated_at = ? WHERE id = ?",
                    (new_content, now, memory_id)
                )
            logger.info(f"[MemoryV2] Updated working memory {memory_id} content.")
            return True
        except Exception as e:
            logger.error(f"[MemoryV2] Failed to edit working memory {memory_id}: {e}")
            return False

    def all_working_memories(self) -> list[dict]:
        try:
            with self._db.conn() as c:
                rows = c.execute("SELECT * FROM working_memories ORDER BY created_at DESC").fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            logger.error(f"[MemoryV2] Failed to fetch all working memories: {e}")
            return []

    def get_ranked_memories(
        self,
        query_text: str = "",
        active_project: str = "global",
        limit: int = 10,
        increment_frequency: bool = False,
    ) -> list[dict]:
        try:
            with self._db.conn() as c:
                rows = c.execute("SELECT * FROM working_memories").fetchall()
            memories = [dict(r) for r in rows]
        except Exception as e:
            logger.error(f"[MemoryV2] Failed to fetch memories for ranking: {e}")
            return []

        if not memories:
            return []
            
        now_ts = time.time()
        query_words = set(query_text.lower().split()) if query_text else set()
        
        ranked = []
        for m in memories:
            # 1. Recency Score
            try:
                dt = datetime.strptime(m["created_at"], "%Y-%m-%d %H:%M:%S")
                created_ts = time.mktime(dt.timetuple())
            except Exception:
                created_ts = now_ts
            time_delta_days = max(0.0, (now_ts - created_ts) / 86400.0)
            s_recency = 1.0 / (1.0 + time_delta_days)
            
            # 2. Importance Score (1.0 to 10.0 scale, normalized to 0.0 - 1.0)
            s_importance = float(m["importance"]) / 10.0
            
            # 3. Project Relevance Score
            s_relevance = 0.0
            if m["project_name"].lower() == active_project.lower():
                s_relevance = 1.0
            elif m["project_name"].lower() == "global":
                s_relevance = 0.5
                
            # Content relevance (keyword match)
            if query_words:
                content_lower = m["content"].lower()
                matches = sum(1 for w in query_words if w in content_lower)
                if matches > 0:
                    s_relevance += min(1.0, float(matches) / len(query_words))
            
            # 4. Frequency Score
            freq = int(m["frequency"])
            s_frequency = float(math.log1p(freq)) / 5.0
            
            # 5. Pinned constant bonus
            pinned_bonus = 10.0 if int(m["is_pinned"]) == 1 else 0.0
            
            # Weighted sum score
            score = (0.3 * s_recency) + (0.25 * s_importance) + (0.35 * s_relevance) + (0.1 * s_frequency) + pinned_bonus
            
            m["rank_score"] = score
            ranked.append(m)
            
        ranked.sort(key=lambda x: x["rank_score"], reverse=True)
        
        # Only increment frequency when explicitly requested (retrieval is zero-side-effect by default)
        top_memories = ranked[:limit]
        if increment_frequency:
            try:
                with self._db.conn() as c:
                    for tm in top_memories:
                        c.execute(
                            "UPDATE working_memories SET frequency = frequency + 1 WHERE id = ?",
                            (tm["id"],)
                        )
            except Exception as e:
                logger.warning(f"[MemoryV2] Failed to increment retrieval frequency: {e}")
            
        return top_memories

    # --- Vision History API ---
    def log_vision_analysis(self, timestamp: str, question: str, active_app: str, analysis: dict, provider: str, metrics: dict) -> bool:
        """Saves a vision screen analysis result and metrics to SQLite vision_history table."""
        try:
            with self._db.conn() as c:
                c.execute(
                    "INSERT INTO vision_history (timestamp, question, active_app, analysis, provider, metrics) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (timestamp, question, active_app, json.dumps(analysis), provider, json.dumps(metrics))
                )
            logger.info(f"[MemoryV2] Vision analysis for app '{active_app}' logged.")
            return True
        except Exception as e:
            logger.error(f"[MemoryV2] Failed to log vision analysis: {e}")
            return False

    def get_latest_vision_analysis(self) -> Optional[dict]:
        """Retrieves the most recent screen analysis log from the vision_history table."""
        try:
            with self._db.conn() as c:
                row = c.execute(
                    "SELECT * FROM vision_history ORDER BY timestamp DESC LIMIT 1"
                ).fetchone()
            if row:
                res = dict(row)
                res["analysis"] = json.loads(res["analysis"])
                res["metrics"] = json.loads(res["metrics"])
                return res
            return None
        except Exception as e:
            logger.error(f"[MemoryV2] Failed to get latest vision analysis: {e}")
            return None


# ===========================================================================
# Module-level singleton
# ===========================================================================

_manager: Optional[MemoryManagerV2] = None


def get_memory() -> MemoryManagerV2:
    """Return the shared MemoryManagerV2 instance."""
    global _manager
    if _manager is None:
        _manager = MemoryManagerV2()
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
