"""
WhatsApp contacts database backed by SQLite.
Consolidated into execution/drivers/whatsapp/contacts_db.py during Phase E4.

Schema
------
contacts:
  id              INTEGER  PRIMARY KEY AUTOINCREMENT
  name            TEXT     NOT NULL        -- canonical display name, e.g. "Rahul"
  phone           TEXT     NOT NULL UNIQUE -- E.164 format, e.g. "+919876543210"
  aliases         TEXT     DEFAULT ''      -- comma-separated alternate names
  phone_verified  INTEGER  NOT NULL DEFAULT 0
  source          TEXT     NOT NULL DEFAULT 'local_cache'

Usage
-----
    from capabilities.whatsapp.contacts_db import ContactDB

    db = ContactDB()
    db.add("Rahul", "+919876543210")
    contact = db.find("rahul")
"""

from __future__ import annotations

import os
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Optional, NamedTuple, List

from logs.logger import logger


def mask_phone(phone: Optional[str]) -> str:
    """Masks phone numbers for privacy in logs: e.g. +91******1234."""
    if not phone:
        return "<none>"
    digits = re.sub(r'\D', '', str(phone))
    if len(digits) <= 4:
        return "****"
    prefix = phone[:3] if str(phone).startswith("+") else ""
    last4 = digits[-4:]
    return f"{prefix}******{last4}"


@dataclass
class Contact:
    name: str
    phone: str       # E.164 format: +<country_code><number>
    aliases: list[str] = field(default_factory=list)
    phone_verified: bool = False
    source: str = "local_cache"  # "whatsapp_verified", "user_provided", "local_cache", "demo", "imported", "unknown"
    id: Optional[int] = None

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
    """Thread-safe SQLite-backed contact store with identity provenance."""

    def __init__(self, db_path: Optional[str] = None, seed_demo: bool = False) -> None:
        from persistence.database import resolve_contacts_database_path, ensure_parent_dir
        resolved_path = resolve_contacts_database_path(db_path)
        ensure_parent_dir(resolved_path)
        self._db_path = resolved_path
        self._init_db()
        if seed_demo:
            _seed_demo_contacts(self)
        logger.info(f"[Contacts] Database ready: {self._db_path}")

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------

    def _init_db(self) -> None:
        from persistence.database import get_sqlite_lock
        from persistence.migrations import ensure_contacts_schema

        with self._conn() as conn:
            ensure_contacts_schema(
                conn,
                lock=get_sqlite_lock(self._db_path, owner_key="contacts"),
            )

    @contextmanager
    def _conn(self):
        if self._db_path == ":memory:":
            if not hasattr(self, "_mem_conn") or self._mem_conn is None:
                self._mem_conn = sqlite3.connect(":memory:", check_same_thread=False, timeout=30.0)
                self._mem_conn.row_factory = sqlite3.Row
            try:
                yield self._mem_conn
                self._mem_conn.commit()
            except Exception:
                self._mem_conn.rollback()
                raise
            return

        from persistence.database import get_sqlite_lock, open_sqlite_connection

        owner_key = f"contacts:{self._db_path}"
        with get_sqlite_lock(self._db_path, owner_key=owner_key):
            conn, should_close = open_sqlite_connection(
                self._db_path,
                timeout=30.0,
                foreign_keys=False,
                wal_mode=True,
                owner_key=owner_key,
            )
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                if should_close:
                    conn.close()

    # ------------------------------------------------------------------
    # Write operations
    # ------------------------------------------------------------------

    def add(
        self,
        name: str | Contact,
        phone: str | None = None,
        aliases: list[str] | None = None,
        phone_verified: bool = False,
        source: str = "local_cache"
    ) -> bool:
        """
        Add or update a contact with provenance tracking.
        """
        if isinstance(name, Contact):
            c = name
            name = c.name
            phone = c.phone
            aliases = getattr(c, "aliases", [])
            phone_verified = getattr(c, "phone_verified", False)
            source = getattr(c, "source", "local_cache")
        aliases_str = ",".join(aliases or [])
        try:
            with self._conn() as conn:
                conn.execute(
                    """
                    INSERT INTO contacts (name, phone, aliases, phone_verified, source)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(phone) DO UPDATE SET
                        name           = excluded.name,
                        aliases        = excluded.aliases,
                        phone_verified = excluded.phone_verified,
                        source         = excluded.source
                    """,
                    (name, phone, aliases_str, 1 if phone_verified else 0, source),
                )
            logger.info(f"[Contacts] Saved: {name} ({mask_phone(phone)}) verified={phone_verified} source={source}")
            if self._db_path != ":memory:":
                try:
                    from capabilities.whatsapp.contact_index import get_contact_index
                    get_contact_index().add(name, phone, aliases, phone_verified=phone_verified, source=source)
                except Exception:
                    pass
            return True
        except Exception as exc:
            logger.error(f"[Contacts] Failed to add {name}: {exc}")
            return False

    def update_verification(self, phone: str, phone_verified: bool, source: str) -> bool:
        """Updates verification status and source for a phone number."""
        try:
            with self._conn() as conn:
                cur = conn.execute(
                    "UPDATE contacts SET phone_verified = ?, source = ? WHERE phone = ?",
                    (1 if phone_verified else 0, source, phone)
                )
                return cur.rowcount > 0
        except Exception as exc:
            logger.error(f"[Contacts] Failed to update verification for {mask_phone(phone)}: {exc}")
            return False

    def delete(self, phone: str) -> bool:
        """Delete a contact by phone number. Returns True if deleted."""
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM contacts WHERE phone = ?", (phone,))
            deleted = cur.rowcount > 0
        if deleted:
            logger.info(f"[Contacts] Deleted: {mask_phone(phone)}")
            if self._db_path != ":memory:":
                try:
                    from capabilities.whatsapp.contact_index import get_contact_index
                    get_contact_index().remove(phone)
                except Exception:
                    pass
        return deleted

    # ------------------------------------------------------------------
    # Read operations
    # ------------------------------------------------------------------

    def find_candidates(self, query: str) -> list[Contact]:
        """
        Find candidate contacts matching query (case-insensitive, whitespace-normalized).
        """
        import re
        q = re.sub(r"\s+", " ", query.strip()).lower()
        if not q:
            return []
        all_contacts = self.all()

        # 1. Exact match on any name/alias
        exact = [c for c in all_contacts if q in c.all_names()]
        if exact:
            return exact

        # 2. Starts-with match
        starts = [c for c in all_contacts if any(n.startswith(q) for n in c.all_names())]
        if starts:
            return starts

        # 3. Substring match
        subs = [c for c in all_contacts if any(q in n for n in c.all_names())]
        return subs

    def find_by_name(self, name: str) -> Optional[Contact]:
        """
        Find contact by exact or normalized display name.
        If multiple contacts share the same name with different numbers, returns None (ambiguous).
        """
        if not name:
            return None
        from capabilities.whatsapp.contact_resolver import normalize_name
        norm_target = normalize_name(name)
        all_c = self.all()
        matches = [c for c in all_c if normalize_name(c.name) == norm_target]
        if len(matches) == 1:
            return matches[0]
        return None

    def resolve_contact(self, query: str) -> tuple[str, Optional[Contact], list[Contact]]:
        """
        Resolves a contact query deterministically via staged ContactIndex.
        Same-name protection: if multiple contacts share the name, returns AMBIGUOUS_CONTACT.
        """
        if not query or not query.strip():
            return ContactResolutionResult("UNKNOWN_CONTACT", None, [])

        # Check local same-name ambiguity first
        from capabilities.whatsapp.contact_resolver import normalize_name
        norm_q = normalize_name(query)
        all_contacts = self.all()
        same_name_matches = [c for c in all_contacts if normalize_name(c.name) == norm_q]
        if len(same_name_matches) > 1:
            logger.warning(f"[Contacts] Same-name ambiguity: multiple contacts found with name '{query}': {[c.phone for c in same_name_matches]}")
            return ContactResolutionResult("AMBIGUOUS_CONTACT", None, same_name_matches)

        from persistence.database import resolve_contacts_database_path
        if os.path.abspath(self._db_path) == os.path.abspath(resolve_contacts_database_path()):
            try:
                from capabilities.whatsapp.contact_index import get_contact_index
                idx = get_contact_index()
                status, resolved_c, matches = idx.resolve(query)
                if status == "RESOLVED" and resolved_c:
                    c = Contact(
                        name=resolved_c.display_name,
                        phone=resolved_c.phone or "",
                        aliases=resolved_c.aliases,
                        phone_verified=getattr(resolved_c, "phone_verified", False),
                        source=getattr(resolved_c, "source", "local_cache")
                    )
                    logger.info(f"[Contacts] Deterministically resolved '{query}' => {c.name} ({mask_phone(c.phone)})")
                    return ContactResolutionResult("RESOLVED", c, [c])
                elif status == "AMBIGUOUS_CONTACT":
                    match_contacts = [
                        Contact(
                            name=m.display_name,
                            phone=m.phone or "",
                            aliases=m.aliases,
                            phone_verified=getattr(m, "phone_verified", False),
                            source=getattr(m, "source", "local_cache")
                        )
                        for m in matches
                    ]
                    logger.warning(f"[Contacts] Ambiguous contact query '{query}' matched {len(matches)} candidates: {[c.name for c in match_contacts]}")
                    return ContactResolutionResult("AMBIGUOUS_CONTACT", None, match_contacts)
                else:
                    logger.warning(f"[Contacts] Unknown contact query '{query}' matched 0 contacts.")
                    return ContactResolutionResult("UNKNOWN_CONTACT", None, [])
            except Exception as exc:
                logger.warning(f"[Contacts] ContactIndex resolution failed, falling back: {exc}")

        # Fallback to local table scan
        candidates = self.find_candidates(query)
        if len(candidates) == 1:
            return ContactResolutionResult("RESOLVED", candidates[0], candidates)
        elif len(candidates) > 1:
            return ContactResolutionResult("AMBIGUOUS_CONTACT", None, candidates)
        else:
            return ContactResolutionResult("UNKNOWN_CONTACT", None, [])

    def find(self, query: str) -> Optional[Contact]:
        """
        Find a contact by name or alias (case-insensitive).
        Returns Contact if uniquely resolved, or None if ambiguous / not found.
        """
        status, contact, _ = self.resolve_contact(query)
        return contact

    def all(self) -> list[Contact]:
        """Return all stored contacts with provenance."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT id, name, phone, aliases, phone_verified, source FROM contacts ORDER BY name"
            ).fetchall()
        return [
            Contact(
                name=row["name"],
                phone=row["phone"],
                aliases=[a for a in row["aliases"].split(",") if a],
                phone_verified=bool(row["phone_verified"]),
                source=row["source"] or "local_cache",
                id=row["id"]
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


def get_db(seed_demo: bool = False) -> ContactDB:
    """Return the shared ContactDB instance, rebinding cleanly if the resolved DB path changed."""
    global _default_db
    from persistence.database import resolve_contacts_database_path
    target_path = resolve_contacts_database_path()
    if _default_db is None or _default_db._db_path != target_path:
        _default_db = ContactDB(db_path=target_path, seed_demo=seed_demo)
    return _default_db


def reset_db() -> None:
    """Reset the shared ContactDB singleton (for isolated test environments)."""
    global _default_db
    _default_db = None


def seed_demo_contacts(db: ContactDB) -> None:
    """
    Populate demo contacts. All demo contacts are explicitly marked phone_verified=False, source='demo'.
    Demo contacts MUST NEVER be used for production sending.
    """
    demo = [
        ("Rahul",        "+919876543210", ["Rahul Bhai"]),
        ("Mom",          "+911234500001", ["Mummy", "Mother"]),
        ("Dad",          "+911234500002", ["Papa", "Father"]),
        ("Office",       "+911234500003", []),
        ("Rishi",        "+911234500010", ["rishi"]),
        ("Harshith",     "+919876543211", ["harshith"]),
        ("Suhas",        "+919876543212", ["suhas"]),
        ("Lingesaaa 🏋️", "+919876543219", ["Lingesa", "Lingesh"]),
    ]
    for name, phone, aliases in demo:
        existing = [c for c in db.all() if c.name.lower() == name.lower() or c.phone == phone]
        if not existing:
            db.add(name, phone, aliases, phone_verified=False, source="demo")
        else:
            db.update_verification(phone, phone_verified=False, source="demo")
    logger.info("[Contacts] Demo contacts seeded/verified with phone_verified=False, source='demo'.")


_seed_demo_contacts = seed_demo_contacts

ContactsDatabase = ContactDB
ContactDB.add_contact = ContactDB.add
ContactDB.seed_demo_contacts = staticmethod(seed_demo_contacts)

__all__ = [
    "mask_phone",
    "Contact",
    "ContactResolutionResult",
    "ContactDB",
    "ContactsDatabase",
    "get_db",
    "seed_demo_contacts",
]


try:
    from capabilities.whatsapp.contact_index import register_contacts_db_loader as _reg_db_loader
    _reg_db_loader(get_db)
except Exception:
    pass
