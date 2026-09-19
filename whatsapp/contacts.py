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
from typing import Optional, NamedTuple, List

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


class ContactResolutionResult(NamedTuple):
    status: str
    contact: Optional[Contact]
    matches: List[Contact]

    @property
    def candidates(self) -> List[Contact]:
        return self.matches


class ContactDB:
    """Thread-safe SQLite-backed contact store."""

    def __init__(self, db_path: str = _DB_PATH) -> None:
        dir_name = os.path.dirname(db_path)
        if dir_name:
            os.makedirs(dir_name, exist_ok=True)
        self._db_path = db_path
        self._init_db()
        _seed_demo_contacts(self)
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
        if self._db_path == ":memory:":
            if not hasattr(self, "_mem_conn") or self._mem_conn is None:
                self._mem_conn = sqlite3.connect(":memory:", check_same_thread=False)
                self._mem_conn.row_factory = sqlite3.Row
            return self._mem_conn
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

    def find_candidates(self, query: str) -> list[Contact]:
        """
        Find candidate contacts matching query (case-insensitive, whitespace-normalized).
        Returns all contacts that match:
        - Exact match on name or alias
        - Starts-with match on name or alias
        - Substring match on name or alias
        """
        import re
        q = re.sub(r"\s+", " ", query.strip()).lower()
        if not q:
            return []
        all_contacts = self.all()

        # 1. Exact match on any name/alias
        exact = [c for c in all_contacts if q in c.all_names()]
        if len(exact) == 1:
            return exact
        elif len(exact) > 1:
            return exact

        # 2. Starts-with match (e.g. query "Rahul" matching "Rahul Kumar" and "Rahul K")
        starts = [c for c in all_contacts if any(n.startswith(q) for n in c.all_names())]
        if starts:
            return starts

        # 3. Substring match
        subs = [c for c in all_contacts if any(q in n for n in c.all_names())]
        return subs

    def resolve_contact(self, query: str) -> tuple[str, Optional[Contact], list[Contact]]:
        """
        Resolves a contact query deterministically.
        Returns:
            (status, resolved_contact, candidate_list)
        Status values:
            - "RESOLVED": Exactly one contact resolved
            - "AMBIGUOUS_CONTACT": Multiple candidate contacts found
            - "UNKNOWN_CONTACT": No candidate contacts found
        """
        import re
        q = re.sub(r"\s+", " ", query.strip())
        if not q:
            return ContactResolutionResult("UNKNOWN_CONTACT", None, [])

        # If query is already an explicit phone number (starts with '+' or 10-15 digits)
        is_phone = (q.startswith("+") and q[1:].isdigit()) or (q.isdigit() and len(q) >= 10)
        if is_phone:
            formatted_phone = q if q.startswith("+") else ("+" + q if len(q) > 10 else "+91" + q)
            all_contacts = self.all()
            for c in all_contacts:
                if c.phone == q or c.phone == formatted_phone or "".join(filter(str.isdigit, c.phone)) == "".join(filter(str.isdigit, q)):
                    return ContactResolutionResult("RESOLVED", c, [c])
            synthetic = Contact(name=q, phone=formatted_phone, aliases=[])
            return ContactResolutionResult("RESOLVED", synthetic, [synthetic])

        candidates = self.find_candidates(q)
        if len(candidates) == 1:
            logger.info(f"[Contacts] Deterministically resolved '{query}' => {candidates[0].name} ({candidates[0].phone})")
            return ContactResolutionResult("RESOLVED", candidates[0], candidates)
        elif len(candidates) > 1:
            logger.warning(f"[Contacts] Ambiguous contact query '{query}' matched {len(candidates)} candidates: {[c.name for c in candidates]}")
            return ContactResolutionResult("AMBIGUOUS_CONTACT", None, candidates)
        else:
            logger.warning(f"[Contacts] Unknown contact query '{query}' matched 0 contacts.")
            return ContactResolutionResult("UNKNOWN_CONTACT", None, [])

    def find(self, query: str) -> Optional[Contact]:
        """
        Find a contact by name or alias (case-insensitive).
        Returns Contact if uniquely resolved, or None if ambiguous / not found.
        """
        status, contact, _ = self.resolve_contact(query)
        return contact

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
    """Populate demo contacts if the database is brand-new or missing defaults."""
    demo = [
        ("Rahul",    "+919876543210", ["Rahul Bhai"]),
        ("Mom",      "+911234500001", ["Mummy", "Mother"]),
        ("Dad",      "+911234500002", ["Papa", "Father"]),
        ("Office",   "+911234500003", []),
        ("Rishi",    "+911234500010", ["rishi"]),
    ]
    for name, phone, aliases in demo:
        # If not present by name or phone, add
        existing = [c for c in db.all() if c.name.lower() == name.lower() or c.phone == phone]
        if not existing:
            db.add(name, phone, aliases)
    logger.info("[Contacts] Demo contacts seeded/verified.")
