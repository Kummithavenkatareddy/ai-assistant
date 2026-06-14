"""
Tests for memory/memory_manager.py

Run with:
    .\\assistant\\Scripts\\python.exe -m pytest tests/test_memory_manager.py -v
"""

import json
import os
import tempfile
import pytest

# Use a temporary DB so tests never touch the real memory.db
from memory.memory_manager import MemoryManager


@pytest.fixture
def mem(tmp_path):
    """Return a fresh MemoryManager backed by a temp SQLite file."""
    db_file = str(tmp_path / "test_memory.db")
    return MemoryManager(db_path=db_file)


# ===========================================================================
# Contacts table
# ===========================================================================

class TestContacts:

    def test_add_and_get(self, mem):
        ok = mem.contacts.add("Alice", relation="friend", notes="CS classmate")
        assert ok is True
        c = mem.contacts.get("Alice")
        assert c is not None
        assert c["name"] == "Alice"
        assert c["relation"] == "friend"
        assert c["notes"] == "CS classmate"

    def test_get_case_insensitive(self, mem):
        mem.contacts.add("Bob", relation="teacher")
        assert mem.contacts.get("bob") is not None
        assert mem.contacts.get("BOB") is not None

    def test_get_missing_returns_none(self, mem):
        assert mem.contacts.get("NoSuchPerson") is None

    def test_update_existing(self, mem):
        mem.contacts.add("Carol", relation="colleague")
        ok = mem.contacts.update("Carol", relation="manager")
        assert ok is True
        assert mem.contacts.get("Carol")["relation"] == "manager"

    def test_update_nonexistent_returns_false(self, mem):
        assert mem.contacts.update("Ghost", relation="nobody") is False

    def test_delete(self, mem):
        mem.contacts.add("Dave", relation="neighbour")
        assert mem.contacts.delete("Dave") is True
        assert mem.contacts.get("Dave") is None

    def test_delete_missing_returns_false(self, mem):
        assert mem.contacts.delete("Phantom") is False

    def test_search(self, mem):
        mem.contacts.add("Eve", relation="lab partner")
        mem.contacts.add("Frank", relation="classmate", notes="lab partner in physics")
        results = mem.contacts.search("lab partner")
        names = [r["name"] for r in results]
        assert "Eve" in names
        assert "Frank" in names

    def test_all(self, mem):
        mem.contacts.add("X", relation="x")
        mem.contacts.add("Y", relation="y")
        all_c = mem.contacts.all()
        assert len(all_c) >= 2

    def test_upsert_updates_existing(self, mem):
        mem.contacts.add("Zara", relation="old")
        mem.contacts.add("Zara", relation="new")
        assert mem.contacts.get("Zara")["relation"] == "new"


# ===========================================================================
# Preferences table
# ===========================================================================

class TestPreferences:

    def test_set_and_get(self, mem):
        assert mem.preferences.set("theme", "dark") is True
        assert mem.preferences.get("theme") == "dark"

    def test_get_missing_returns_none(self, mem):
        assert mem.preferences.get("nonexistent_key") is None

    def test_get_case_insensitive(self, mem):
        mem.preferences.set("Language", "English")
        assert mem.preferences.get("language") == "English"

    def test_upsert(self, mem):
        mem.preferences.set("font_size", "12")
        mem.preferences.set("font_size", "16")
        assert mem.preferences.get("font_size") == "16"

    def test_delete(self, mem):
        mem.preferences.set("temp_key", "temp_val")
        assert mem.preferences.delete("temp_key") is True
        assert mem.preferences.get("temp_key") is None

    def test_delete_missing_returns_false(self, mem):
        assert mem.preferences.delete("not_set") is False

    def test_all(self, mem):
        mem.preferences.set("a", "1")
        mem.preferences.set("b", "2")
        all_p = mem.preferences.all()
        keys = [p["key"] for p in all_p]
        assert "a" in keys
        assert "b" in keys


# ===========================================================================
# Shortcuts table
# ===========================================================================

class TestShortcuts:

    def test_add_and_get(self, mem):
        ok = mem.shortcuts.add("DBMS notes", r"C:\Notes\DBMS", "Database notes")
        assert ok is True
        s = mem.shortcuts.get("DBMS notes")
        assert s is not None
        assert s["target"] == r"C:\Notes\DBMS"
        assert s["description"] == "Database notes"

    def test_get_case_insensitive(self, mem):
        mem.shortcuts.add("Test folder", r"C:\Test")
        assert mem.shortcuts.get("test folder") is not None

    def test_get_missing_returns_none(self, mem):
        assert mem.shortcuts.get("no such shortcut") is None

    def test_upsert(self, mem):
        mem.shortcuts.add("project", r"C:\old")
        mem.shortcuts.add("project", r"C:\new")
        assert mem.shortcuts.get("project")["target"] == r"C:\new"

    def test_update(self, mem):
        mem.shortcuts.add("music", r"C:\Music")
        ok = mem.shortcuts.update("music", target=r"D:\Music")
        assert ok is True
        assert mem.shortcuts.get("music")["target"] == r"D:\Music"

    def test_update_nonexistent(self, mem):
        assert mem.shortcuts.update("nothing", target=r"C:\x") is False

    def test_delete(self, mem):
        mem.shortcuts.add("tmp", r"C:\Tmp")
        assert mem.shortcuts.delete("tmp") is True
        assert mem.shortcuts.get("tmp") is None

    def test_delete_missing(self, mem):
        assert mem.shortcuts.delete("gone") is False

    def test_search(self, mem):
        mem.shortcuts.add("Notes", r"C:\Notes\All")
        mem.shortcuts.add("Photos", r"D:\Photos")
        results = mem.shortcuts.search("Notes")
        names = [r["name"] for r in results]
        assert "Notes" in names
        assert "Photos" not in names

    def test_all(self, mem):
        mem.shortcuts.add("A", r"C:\A")
        mem.shortcuts.add("B", r"C:\B")
        assert len(mem.shortcuts.all()) >= 2


# ===========================================================================
# History table
# ===========================================================================

class TestHistory:

    def test_add_and_recent(self, mem):
        ok = mem.history.add("open chrome", "open_app", {"target": "chrome"}, "success")
        assert ok is True
        recent = mem.history.recent(5)
        assert len(recent) >= 1
        assert recent[0]["command"] == "open chrome"
        assert recent[0]["action"] == "open_app"

    def test_params_stored_as_json(self, mem):
        params = {"engine": "google", "query": "DBMS"}
        mem.history.add("search google", "browser_search", params, "success")
        recent = mem.history.recent(1)
        stored = json.loads(recent[0]["params"])
        assert stored == params

    def test_recent_is_ordered_newest_first(self, mem):
        mem.history.add("cmd1", "action1")
        mem.history.add("cmd2", "action2")
        recent = mem.history.recent(2)
        assert recent[0]["command"] == "cmd2"
        assert recent[1]["command"] == "cmd1"

    def test_recent_limit(self, mem):
        for i in range(15):
            mem.history.add(f"cmd{i}", "action")
        assert len(mem.history.recent(5)) == 5
        assert len(mem.history.recent(20)) == 15

    def test_search(self, mem):
        mem.history.add("open spotify", "open_app", {}, "success")
        mem.history.add("search youtube for cats", "browser_search", {}, "success")
        results = mem.history.search("spotify")
        assert any(r["command"] == "open spotify" for r in results)


# ===========================================================================
# MemoryManager high-level API
# ===========================================================================

class TestMemoryManager:

    def test_remember_contact(self, mem):
        ok, msg = mem.remember("contact", "Rahul", "class representative")
        assert ok is True
        assert "Rahul" in msg

    def test_remember_preference(self, mem):
        ok, msg = mem.remember("preference", "wake_time", "7 AM")
        assert ok is True
        assert mem.preferences.get("wake_time") == "7 AM"

    def test_remember_shortcut(self, mem):
        ok, msg = mem.remember("shortcut", "DBMS folder", r"C:\DBMS")
        assert ok is True
        assert mem.shortcuts.get("DBMS folder") is not None

    def test_recall_contact(self, mem):
        mem.contacts.add("Priya", relation="lab partner")
        answer = mem.recall("Priya")
        assert "Priya" in answer
        assert "lab partner" in answer

    def test_recall_shortcut(self, mem):
        mem.shortcuts.add("music folder", r"D:\Music", "All songs")
        answer = mem.recall("music")
        assert "D:\\Music" in answer

    def test_recall_preference(self, mem):
        mem.preferences.set("default browser", "chrome")
        answer = mem.recall("default browser")
        assert "chrome" in answer

    def test_recall_nothing_found(self, mem):
        answer = mem.recall("xyzzy_not_real")
        assert "don't have" in answer.lower() or "no memory" in answer.lower() or "xyzzy" in answer

    def test_forget_contact(self, mem):
        mem.contacts.add("Temp", relation="temp")
        ok, msg = mem.forget("contact", "Temp")
        assert ok is True
        assert mem.contacts.get("Temp") is None

    def test_forget_preference(self, mem):
        mem.preferences.set("del_me", "yes")
        ok, _ = mem.forget("preference", "del_me")
        assert ok is True
        assert mem.preferences.get("del_me") is None

    def test_forget_shortcut(self, mem):
        mem.shortcuts.add("rm_me", r"C:\rm")
        ok, _ = mem.forget("shortcut", "rm_me")
        assert ok is True
        assert mem.shortcuts.get("rm_me") is None

    def test_forget_nonexistent(self, mem):
        ok, msg = mem.forget("contact", "NobodyHere")
        assert ok is False

    def test_log_creates_history_entry(self, mem):
        mem.log("test command", "test_action", {"x": 1}, "success")
        recent = mem.history.recent(1)
        assert recent[0]["command"] == "test command"
        assert recent[0]["result"] == "success"
