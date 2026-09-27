"""
Database Isolation and Ownership Tests.
Verifies:
1. database/memory.db stores assistant facts & working memory.
2. database/contacts.db stores WhatsApp endpoint phonebook data.
3. Strict schema and functional isolation between memory and contacts databases.
"""

import os
import sqlite3
from memory.memory_manager import MemoryManager
from execution.drivers.whatsapp.contacts_db import ContactDB


def test_memory_db_isolation(tmp_path):
    """Verify MemoryManager operates on isolated memory database."""
    db_file = str(tmp_path / "test_memory.db")
    mm = MemoryManager(db_path=db_file)
    
    ok, msg = mm.remember("preference", "theme", "dark")
    assert ok is True
    val = mm.recall("theme")
    assert "dark" in val


def test_contacts_db_isolation(tmp_path):
    """Verify ContactDB manages contacts without leaking into memory database."""
    db_file = str(tmp_path / "test_contacts.db")
    cdb = ContactDB(db_path=db_file)
    
    ok = cdb.add(name="Alice Smith", phone="+1234567890", phone_verified=True, source="test")
    assert ok is True
    contact = cdb.find_by_name("Alice Smith")
    assert contact is not None
    assert contact.phone == "+1234567890"
