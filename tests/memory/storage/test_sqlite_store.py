"""
Tests for Authoritative SQLite Persistent Memory Store (R3).
"""

import pytest
import time
from memory.models import MemoryItem, MemoryType, MemoryStatus, SensitivityLevel
from memory.storage.sqlite_store import AuthoritativeMemoryStore


@pytest.fixture
def temp_store(tmp_path):
    db_path = str(tmp_path / "test_memory.db")
    store = AuthoritativeMemoryStore(db_path=db_path)
    return store


def test_sqlite_store_insert_and_get(temp_store):
    item = MemoryItem(
        memory_type=MemoryType.PREFERENCE,
        key="ui.theme",
        value="dark",
        content="User prefers dark theme",
        user_id="user_1",
        importance=8.0,
    )
    inserted = temp_store.insert(item)
    assert inserted.memory_id == item.memory_id

    fetched = temp_store.get(item.memory_id)
    assert fetched is not None
    assert fetched.memory_id == item.memory_id
    assert fetched.key == "ui.theme"
    assert fetched.value == "dark"
    assert fetched.status == MemoryStatus.ACTIVE
    assert fetched.importance == 8.0


def test_sqlite_store_get_by_key(temp_store):
    item = MemoryItem(
        memory_type=MemoryType.PREFERENCE,
        key="editor.font",
        value="Fira Code",
        content="User likes Fira Code font",
        user_id="user_1",
    )
    temp_store.insert(item)

    retrieved = temp_store.get_by_key("editor.font", user_id="user_1")
    assert retrieved is not None
    assert retrieved.value == "Fira Code"

    # Different user should not see it
    assert temp_store.get_by_key("editor.font", user_id="other_user") is None


def test_sqlite_store_update_and_versioning(temp_store):
    item = MemoryItem(
        memory_type=MemoryType.FACT,
        key="user.city",
        value="Hyderabad",
        content="User lives in Hyderabad",
    )
    temp_store.insert(item)
    assert item.version == 1

    item.value = "Bangalore"
    item.content = "User lives in Bangalore"
    updated = temp_store.update(item)
    assert updated.version == 2

    fetched = temp_store.get(item.memory_id)
    assert fetched.version == 2
    assert fetched.value == "Bangalore"


def test_sqlite_store_mark_superseded(temp_store):
    old_item = MemoryItem(
        memory_type=MemoryType.PREFERENCE,
        key="beverage",
        value="coffee",
        content="User prefers coffee",
    )
    temp_store.insert(old_item)

    new_item = MemoryItem(
        memory_type=MemoryType.PREFERENCE,
        key="beverage",
        value="tea",
        content="User prefers tea",
    )
    temp_store.insert(new_item)

    temp_store.mark_superseded(old_item.memory_id, new_item.memory_id)

    fetched_old = temp_store.get(old_item.memory_id)
    assert fetched_old.status == MemoryStatus.SUPERSEDED
    assert fetched_old.superseded_by == new_item.memory_id


def test_sqlite_store_soft_delete(temp_store):
    item = MemoryItem(
        memory_type=MemoryType.FACT,
        key="temp.fact",
        value="something",
    )
    temp_store.insert(item)

    temp_store.delete(item.memory_id, hard=False)

    fetched = temp_store.get(item.memory_id)
    assert fetched.status == MemoryStatus.DELETED

    # Should not appear in active list
    active = temp_store.list_active()
    assert all(it.memory_id != item.memory_id for it in active)


def test_sqlite_store_structured_search(temp_store):
    temp_store.insert(MemoryItem(
        memory_type=MemoryType.PROJECT_FACT,
        key="project.name",
        value="Buddy Assistant",
        content="Primary project is Buddy Assistant",
    ))
    temp_store.insert(MemoryItem(
        memory_type=MemoryType.PREFERENCE,
        key="ui.theme",
        value="dark",
        content="Dark theme preferred",
    ))

    results = temp_store.search_structured("Buddy")
    assert len(results) == 1
    assert results[0].key == "project.name"
