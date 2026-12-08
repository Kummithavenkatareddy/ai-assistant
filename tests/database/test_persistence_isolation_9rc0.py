"""Phase 9R-C0 mandatory hermetic database isolation & persistence safety tests."""

from __future__ import annotations

import importlib
import os
import sqlite3
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from persistence.task_state_store import TaskStateStore, get_canonical_database_path
from contracts.task_state import CanonicalTaskState
from capabilities.whatsapp.contacts_db import ContactDB, get_db, reset_db
from memory.layered_memory_manager import LayeredMemoryManager
from memory.memory_manager import MemoryManager, MemoryManagerV2, get_memory, reset_memory
from memory.retrieval.vector_store import MemoryVectorStore
from memory.storage.sqlite_store import AuthoritativeMemoryStore
from persistence.database import (
    UnsafeDatabasePathError,
    get_production_database_dir,
    normalize_db_path,
    resolve_contacts_database_path,
    resolve_memory_database_path,
    resolve_task_database_path,
    resolve_vector_store_directory,
)
from security.approval_manager import ApprovalManager, get_approval_manager, reset_approval_manager
from security.capability import get_capability_signer, reset_capability_signer


def _is_forbidden_prod_path(target: str) -> bool:
    if not target or str(target) == ":memory:" or str(target).startswith("file:"):
        return False
    prod_dir = os.path.normcase(get_production_database_dir())
    norm_t = os.path.normcase(normalize_db_path(str(target)))
    try:
        return os.path.commonpath([norm_t, prod_dir]) == prod_dir
    except ValueError:
        return False


def _reset_all_store_singletons() -> None:
    TaskStateStore.set_instance(None)
    reset_approval_manager(None)
    reset_capability_signer(None)
    reset_memory()
    AuthoritativeMemoryStore.reset_instance()
    LayeredMemoryManager.reset_instance()
    MemoryVectorStore.reset_instance()
    reset_db()


def test_storage_precedence_and_logical_separation(tmp_path, monkeypatch):
    """Explicit overrides, store-specific env vars, SAM_DATABASE_PATH, and SAM_DATA_DIR obey exact precedence."""
    _reset_all_store_singletons()
    data_dir = tmp_path / "data_root"
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("SAM_DATA_DIR", str(data_dir))
    monkeypatch.delenv("SAM_DATABASE_PATH", raising=False)
    monkeypatch.delenv("SAM_MEMORY_DATABASE_PATH", raising=False)
    monkeypatch.delenv("SAM_CONTACTS_DATABASE_PATH", raising=False)

    assert Path(resolve_task_database_path()) == (data_dir / "database" / "memory.db").resolve()
    assert Path(resolve_memory_database_path()) == (data_dir / "database" / "memory.db").resolve()
    assert Path(resolve_contacts_database_path()) == (data_dir / "database" / "contacts.db").resolve()
    assert Path(resolve_vector_store_directory()) == (data_dir / "database" / "chroma").resolve()

    # SAM_DATABASE_PATH overrides SAM_DATA_DIR for task & memory; sibling contacts.db applies when SAM_DATA_DIR unset
    task_db = tmp_path / "custom" / "tasks_shared.db"
    monkeypatch.setenv("SAM_DATABASE_PATH", str(task_db))
    assert Path(resolve_task_database_path()) == task_db.resolve()
    assert Path(resolve_memory_database_path()) == task_db.resolve()
    assert Path(resolve_contacts_database_path()) == (data_dir / "database" / "contacts.db").resolve()
    monkeypatch.delenv("SAM_DATA_DIR", raising=False)
    assert Path(resolve_contacts_database_path()) == (tmp_path / "custom" / "contacts.db").resolve()
    monkeypatch.setenv("SAM_DATA_DIR", str(data_dir))

    # Store-specific overrides beat SAM_DATABASE_PATH without collapsing logical stores
    mem_db = tmp_path / "dedicated" / "mem.db"
    contacts_db = tmp_path / "dedicated" / "wa_contacts.db"
    monkeypatch.setenv("SAM_MEMORY_DATABASE_PATH", str(mem_db))
    monkeypatch.setenv("SAM_CONTACTS_DATABASE_PATH", str(contacts_db))
    assert Path(resolve_task_database_path()) == task_db.resolve()
    assert Path(resolve_memory_database_path()) == mem_db.resolve()
    assert Path(resolve_contacts_database_path()) == contacts_db.resolve()

    # Constructor explicit path beats everything
    explicit = str(tmp_path / "explicit.db")
    assert Path(resolve_task_database_path(explicit)) == Path(explicit).resolve()
    assert Path(resolve_memory_database_path(explicit)) == Path(explicit).resolve()
    assert Path(resolve_contacts_database_path(explicit)) == Path(explicit).resolve()


def test_missing_and_production_paths_fail_closed_under_testing(monkeypatch):
    """Under TESTING=1, missing isolation config OR explicit repo database/ paths fail closed."""
    _reset_all_store_singletons()
    monkeypatch.setenv("TESTING", "1")
    for k in ("SAM_DATABASE_PATH", "SAM_MEMORY_DATABASE_PATH", "SAM_CONTACTS_DATABASE_PATH", "SAM_DATA_DIR", "SAM_VECTOR_DIR"):
        monkeypatch.delenv(k, raising=False)

    with pytest.raises(UnsafeDatabasePathError):
        resolve_task_database_path()
    with pytest.raises(UnsafeDatabasePathError):
        resolve_memory_database_path()
    with pytest.raises(UnsafeDatabasePathError):
        resolve_contacts_database_path()
    with pytest.raises(UnsafeDatabasePathError):
        resolve_vector_store_directory()
    with pytest.raises(UnsafeDatabasePathError):
        TaskStateStore()
    with pytest.raises(UnsafeDatabasePathError):
        MemoryManager()
    with pytest.raises(UnsafeDatabasePathError):
        AuthoritativeMemoryStore()
    with pytest.raises(UnsafeDatabasePathError):
        ContactDB()

    # Explicit production path must also be rejected while TESTING=1
    prod_mem = os.path.join(get_production_database_dir(), "memory.db")
    prod_contacts = os.path.join(get_production_database_dir(), "contacts.db")
    with pytest.raises(UnsafeDatabasePathError):
        TaskStateStore(db_path=prod_mem)
    with pytest.raises(UnsafeDatabasePathError):
        MemoryManager(db_path=prod_mem)
    with pytest.raises(UnsafeDatabasePathError):
        ContactDB(db_path=prod_contacts)


def test_dynamic_imports_and_all_stores_never_touch_production_db(tmp_path, monkeypatch):
    """Instrumented sqlite3.connect guard proves zero production DB connections across all stores."""
    _reset_all_store_singletons()
    iso_data = tmp_path / "hermetic_data"
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("SAM_DATA_DIR", str(iso_data))
    monkeypatch.setenv("SAM_DATABASE_PATH", str(iso_data / "database" / "sam_core.db"))
    monkeypatch.setenv("SAM_MEMORY_DATABASE_PATH", str(iso_data / "database" / "memory.db"))
    monkeypatch.setenv("SAM_CONTACTS_DATABASE_PATH", str(iso_data / "database" / "contacts.db"))

    recorded_connects: list[str] = []
    real_connect = sqlite3.connect

    def guarded_connect(database, *args, **kwargs):
        db_str = str(database)
        recorded_connects.append(db_str)
        if _is_forbidden_prod_path(db_str):
            raise AssertionError(f"FORBIDDEN production sqlite3.connect attempted: {db_str}")
        return real_connect(database, *args, **kwargs)

    with patch("sqlite3.connect", side_effect=guarded_connect):
        # Dynamically reload memory & contacts modules inside guarded scope
        import memory.memory_manager as mm_mod
        import memory.storage.sqlite_store as ss_mod
        import capabilities.whatsapp.contacts_db as cdb_mod
        importlib.reload(mm_mod)
        importlib.reload(ss_mod)
        importlib.reload(cdb_mod)

        ts = TaskStateStore.get_instance()
        am = get_approval_manager()
        assert normalize_db_path(ts.db_path) == normalize_db_path(am.db_path)
        assert Path(get_canonical_database_path()) == (iso_data / "database" / "sam_core.db").resolve()

        mm = mm_mod.get_memory()
        ok, _ = mm.remember("preference", "editor", "neovim")
        assert ok is True
        assert "neovim" in mm.recall("editor")

        auth_mem = ss_mod.AuthoritativeMemoryStore.get_instance()
        assert Path(auth_mem.db_path) == (iso_data / "database" / "memory.db").resolve()

        # LayeredMemoryManager has a distinct episodic_memories schema from legacy MemoryManager;
        # test its isolated resolution with dedicated isolated DB path while keeping production forbidden.
        monkeypatch.setenv("SAM_MEMORY_DATABASE_PATH", str(iso_data / "database" / "layered_memory.db"))
        layered = LayeredMemoryManager.get_instance()
        assert Path(layered.db_path) == (iso_data / "database" / "layered_memory.db").resolve()

        cdb = cdb_mod.get_db()
        assert Path(cdb._db_path) == (iso_data / "database" / "contacts.db").resolve()
        assert cdb.add("Test User", "+919900112233", phone_verified=True, source="test") is True

        # Vector store remains under isolated dir
        vs = MemoryVectorStore.get_instance()
        assert str(iso_data.resolve()) in str(Path(vs.persist_directory).resolve())

    assert len(recorded_connects) > 0
    assert all(not _is_forbidden_prod_path(p) for p in recorded_connects)


def test_in_memory_sqlite_lifetime_across_stores():
    """':memory:' databases remain usable across queries without losing bootstrapped tables."""
    _reset_all_store_singletons()
    mm = MemoryManager(":memory:")
    ok, _ = mm.remember("preference", "theme", "light")
    assert ok is True
    assert "light" in mm.recall("theme")

    cdb = ContactDB(":memory:")
    assert cdb.add("Inline User", "+919800000001", phone_verified=True, source="test") is True
    assert cdb.find_by_name("Inline User") is not None


def test_fresh_fastapi_startup_and_approval_atomicity_hermetic(tmp_path, monkeypatch):
    """Fresh FastAPI lifespan startup, durable recovery, and atomic approval claim never open production DB."""
    _reset_all_store_singletons()
    sam_dir = tmp_path / "server_iso"
    db_file = sam_dir / "database" / "server.db"
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("SAM_DATA_DIR", str(sam_dir))
    monkeypatch.setenv("SAM_DATABASE_PATH", str(db_file))
    monkeypatch.setenv("SAM_LOG_DIR", str(sam_dir / "logs"))
    monkeypatch.setenv("SAM_AUTH_TOKEN", "test-token-9rc0")

    # Seed pre-restart interrupted task to confirm recovery behavior
    store = TaskStateStore(db_path=str(db_file))
    TaskStateStore.set_instance(store)
    store.create_canonical_task_once(
        CanonicalTaskState(task_id="task_rec_9rc0", goal="Recover check", session_id="s1")
    )
    store.transition_canonical_task("task_rec_9rc0", "PLANNING", reason="seed")
    store.transition_canonical_task("task_rec_9rc0", "RUNNING", reason="seed")

    signer = get_capability_signer()
    am = ApprovalManager(db_path=str(db_file), process_instance_id=signer.process_instance_id)
    reset_approval_manager(am)

    # Atomic approval claim check on same shared DB
    store.create_canonical_task_once(
        CanonicalTaskState(task_id="task_atom_9rc0", goal="Atomicity", session_id="s1")
    )
    appr_id = am.create_pending_approval(
        task_id="task_atom_9rc0",
        session_id="s1",
        turn_id="t1",
        agent_identity="ExecutionAgent",
        tool_name="whatsapp.send_message",
        operation="send_message",
        canonical_resource_id="Rahul",
        arguments={"contact_name": "Rahul", "message": "Hello"},
        human_preview_text="Send Hello to Rahul",
    )
    assert am.record_human_decision(approval_id=appr_id, decision="APPROVED", session_id="s1") is True
    dec = am.get_approval(appr_id)
    assert dec["status"] == "APPROVED"

    lease_id = "lease-atom-1"
    att_id = store.create_execution_attempt(
        task_id="task_atom_9rc0",
        approval_id=None,
        lease_id=lease_id,
        tool_name="whatsapp.send_message",
        operation="send_message",
        canonical_resource_id="Rahul",
        canonical_arg_digest=dec["canonical_arg_digest"],
        process_instance_id=signer.process_instance_id,
    )
    am.claim_approval_for_attempt(
        attempt_id=att_id,
        approval_id=appr_id,
        lease_id=lease_id,
    )
    assert am.get_approval(appr_id)["status"] == "CLAIMED"

    recorded_connects: list[str] = []
    real_connect = sqlite3.connect

    def guarded_connect(database, *args, **kwargs):
        db_str = str(database)
        recorded_connects.append(db_str)
        if _is_forbidden_prod_path(db_str):
            raise AssertionError(f"FORBIDDEN production sqlite3.connect in lifespan: {db_str}")
        return real_connect(database, *args, **kwargs)

    from fastapi.testclient import TestClient
    from server.app import create_app

    with patch("sqlite3.connect", side_effect=guarded_connect):
        app = create_app()
        with TestClient(app) as client:
            resp = client.get("/health")
            assert resp.status_code == 200
            assert resp.json().get("execution_ready") is True

    recovered = store.get_canonical_task("task_rec_9rc0")
    assert recovered.status == "OUTCOME_UNKNOWN"
    assert all(not _is_forbidden_prod_path(p) for p in recorded_connects)
    _reset_all_store_singletons()
