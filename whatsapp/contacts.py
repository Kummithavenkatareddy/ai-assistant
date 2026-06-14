"""
WhatsApp contacts database backed by SQLite.

Schema
------
contacts:
  id           INTEGER  PRIMARY KEY AUTOINCREMENT
  name         TEXT     NOT NULL        -- canonical display name, e.g. "Rahul"
  phone        TEXT     NOT NULL UNIQUE -- E.164 format, e.g. "+919876543210"
  aliases      TEXT     DEFAULT ''      -- comma-separated alternate names

Usage
-----
    from whatsapp.contacts import ContactDB

    db = ContactDB()
    db.add("Rahul", "+919876543210")
    contact = db.find("rahul")   # => Contact(name='Rahul', phone='+919876543210')
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from typing import Optional

from logs.logger import logger

_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "database", "contacts.db",
)


@dataclass
class Contact:
    name: str
    phone: str       # E.164 format: +<country_code><number>
    aliases: list[str]

    def all_names(self) -> list[str]:
        """All names this contact can be found by (lowercase)."""
        return [self.name.lower()] + [a.lower() for a in self.aliases if a]


class ContactDB:
    """Thread-safe SQLite-backed contact store."""

    def __init__(self, db_path: str = _DB_PATH) -> None:
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self._db_path = db_path
        self._init_db()
        logger.info(f"[Contacts] Database ready: {db_path}")

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS contacts (
                    id      INTEGER PRIMARY KEY AUTOINCREMENT,
                    name    TEXT    NOT NULL,
                    phone   TEXT    NOT NULL UNIQUE,
                    aliases TEXT    NOT NULL DEFAULT ''
                )
            """)

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    # ------------------------------------------------------------------
    # Write operations
    # ------------------------------------------------------------------

    def add(self, name: str, phone: str, aliases: list[str] | None = None) -> bool:
        """
        Add or update a contact.

        Args:
            name:    Display name, e.g. "Rahul".
            phone:   E.164 phone number, e.g. "+919876543210".
            aliases: Optional alternative names, e.g. ["Rahul Bhai", "Bhai"].

        Returns:
            True if inserted/updated, False on error.
        """
        aliases_str = ",".join(aliases or [])
        try:
            with self._conn() as conn:
                conn.execute(
                    """
                    INSERT INTO contacts (name, phone, aliases)
                    VALUES (?, ?, ?)
                    ON CONFLICT(phone) DO UPDATE SET
                        name    = excluded.name,
                        aliases = excluded.aliases
                    """,
                    (name, phone, aliases_str),
                )
            logger.info(f"[Contacts] Saved: {name} ({phone})")
            return True
        except Exception as exc:
            logger.error(f"[Contacts] Failed to add {name}: {exc}")
            return False

    def delete(self, phone: str) -> bool:
        """Delete a contact by phone number. Returns True if deleted."""
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM contacts WHERE phone = ?", (phone,))
            deleted = cur.rowcount > 0
        if deleted:
            logger.info(f"[Contacts] Deleted: {phone}")
        return deleted

    # ------------------------------------------------------------------
    # Read operations
    # ------------------------------------------------------------------

    def find(self, query: str) -> Optional[Contact]:
        """
        Find a contact by name or alias (case-insensitive, partial match).

        Precedence: exact match > starts-with match > any substring match.

        Args:
            query: Name to search for (e.g. "rahul", "Rahul Bhai").

        Returns:
            The best-matching Contact, or None if not found.
        """
        q = query.strip().lower()
        all_contacts = self.all()

        # 1. Exact match on any name/alias
        for contact in all_contacts:
            if q in contact.all_names():
                logger.info(f"[Contacts] Exact match: '{query}' => {contact.name}")
                return contact

        # 2. Starts-with match
        for contact in all_contacts:
            if any(n.startswith(q) for n in contact.all_names()):
                logger.info(f"[Contacts] Starts-with match: '{query}' => {contact.name}")
                return contact

        # 3. Substring match
        for contact in all_contacts:
            if any(q in n for n in contact.all_names()):
                logger.info(f"[Contacts] Substring match: '{query}' => {contact.name}")
                return contact

        logger.warning(f"[Contacts] No contact found for: '{query}'")
        return None

    def all(self) -> list[Contact]:
        """Return all stored contacts."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT name, phone, aliases FROM contacts ORDER BY name"
            ).fetchall()
        return [
            Contact(
                name=row["name"],
                phone=row["phone"],
                aliases=[a for a in row["aliases"].split(",") if a],
            )
            for row in rows
        ]

    def count(self) -> int:
        with self._conn() as conn:
            return conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0]


# ---------------------------------------------------------------------------
# Module-level default instance
# ---------------------------------------------------------------------------

_default_db: Optional[ContactDB] = None


def get_db() -> ContactDB:
    """Return the shared ContactDB instance, creating it on first call."""
    global _default_db
    if _default_db is None:
        _default_db = ContactDB()
        _seed_demo_contacts(_default_db)
    return _default_db


def _seed_demo_contacts(db: ContactDB) -> None:
    """Populate a few demo contacts if the database is brand-new."""
    if db.count() > 0:
        return
    demo = [
        ("Rahul",  "+919876543210", ["Rahul Bhai"]),
        ("Mom",    "+919000000001", ["Mummy", "Mother"]),
        ("Dad",    "+919000000002", ["Papa", "Father"]),
        ("Office", "+919000000003", []),
    ]
    for name, phone, aliases in demo:
        db.add(name, phone, aliases)
    logger.info("[Contacts] Demo contacts seeded.")
