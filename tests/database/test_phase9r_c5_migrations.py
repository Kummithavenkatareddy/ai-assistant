"""Phase 9R-C5 Wave 4/5 tests: canonical TaskStateStore ownership and schema migration runner."""

from __future__ import annotations

import importlib
import sqlite3
import threading

import pytest

from capabilities.whatsapp.contacts_db import ContactDB
from persistence.migrations import (
    MigrationSpec,
    SchemaMigrationError,
    get_applied_migrations,
    get_table_columns,
    run_migrations,
)
from persistence.task_state_store import TaskStateStore
from security.approval_manager import ApprovalManager


def test_task_state_store_canonical_ownership_and_shim_retired():
    assert TaskStateStore.__module__ == "persistence.task_state_store"
    retired = "core." + "task_state_store"
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module(retired)


def test_task_approval_historical_schema_upgrades_via_canonical_migrations(tmp_path):
    db_file = str(tmp_path / "historical_pre_phase9d.db")
    conn = sqlite3.connect(db_file)
    try:
        # Synthetic pre-Phase9D database lacking newer columns on browser_task_contexts, canonical_tasks, trusted_approvals
        conn.executescript(
            """
            CREATE TABLE browser_task_contexts (
                task_id TEXT PRIMARY KEY,
                goal_id TEXT NOT NULL DEFAULT '',
                browser_session_id TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE TABLE canonical_tasks (
                task_id TEXT PRIMARY KEY,
                goal TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE TABLE trusted_approvals (
                approval_id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                agent_identity TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                canonical_resource_id TEXT NOT NULL,
                canonical_arg_digest TEXT NOT NULL,
                canonical_args_json TEXT NOT NULL,
                human_preview_text TEXT NOT NULL,
                risk_level TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'PENDING',
                process_instance_id TEXT NOT NULL,
                created_at_utc REAL NOT NULL,
                expires_at_utc REAL NOT NULL
            );
            INSERT INTO trusted_approvals (
                approval_id, task_id, session_id, agent_identity, tool_name,
                canonical_resource_id, canonical_arg_digest, canonical_args_json,
                human_preview_text, risk_level, status, process_instance_id,
                created_at_utc, expires_at_utc
            ) VALUES (
                'appr_legacy_1', 't_leg', 's_leg', 'Exec', 'weather.query',
                'default', 'abc', '{}', 'preview', 'SAFE', 'PENDING', 'p0', 1.0, 2.0
            );
            """
        )
        conn.commit()
    finally:
        conn.close()

    store = TaskStateStore(db_path=db_file)
    assert store is not None
    am = ApprovalManager(db_path=db_file, process_instance_id="p_new")
    rec = am.get_approval("appr_legacy_1")
    assert rec is not None
    assert rec["task_id"] == "t_leg"

    with sqlite3.connect(db_file) as check_conn:
        applied = {m["migration_id"] for m in get_applied_migrations(check_conn)}
        assert {
            "001_task_approval_base_tables",
            "002_browser_task_context_columns",
            "003_canonical_task_versioning_columns",
            "004_phase9d_approval_binding_columns",
        }.issubset(applied)
        assert "parent_task_id" in get_table_columns(check_conn, "trusted_approvals")
        assert "context_version" in get_table_columns(check_conn, "canonical_tasks")
        assert "observation_fingerprint" in get_table_columns(check_conn, "browser_task_contexts")


def test_contacts_historical_schema_upgrades_and_demotes_demo(tmp_path):
    db_file = str(tmp_path / "contacts_legacy.db")
    conn = sqlite3.connect(db_file)
    try:
        conn.executescript(
            """
            CREATE TABLE contacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                phone TEXT NOT NULL UNIQUE,
                aliases TEXT NOT NULL DEFAULT ''
            );
            INSERT INTO contacts (name, phone, aliases) VALUES ('LegacyAlice', '+15550101', '');
            """
        )
        conn.commit()
    finally:
        conn.close()

    cdb = ContactDB(db_path=db_file)
    found = cdb.find_candidates("LegacyAlice")
    assert len(found) == 1
    assert found[0].phone == "+15550101"

    with sqlite3.connect(db_file) as check_conn:
        cols = get_table_columns(check_conn, "contacts")
        assert {"phone_verified", "source"}.issubset(cols)
        applied = {m["migration_id"] for m in get_applied_migrations(check_conn)}
        assert {"005_contacts_base_table", "006_contacts_provenance_upgrade"}.issubset(applied)


def test_failed_migration_rolls_back_atomically(tmp_path):
    db_file = str(tmp_path / "rollback.db")
    conn = sqlite3.connect(db_file)
    try:
        def _bad_mig(c: sqlite3.Connection) -> None:
            c.execute("CREATE TABLE temp_partial (x INT)")
            raise RuntimeError("boom inside migration")

        with pytest.raises(SchemaMigrationError, match="boom inside migration"):
            run_migrations(
                conn,
                [MigrationSpec("bad_001", "test", "fail mid-way", _bad_mig)],
            )
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='temp_partial'"
        ).fetchone()
        assert row is None
        assert get_applied_migrations(conn) == []
    finally:
        conn.close()


def test_concurrent_migrations_serialize_cleanly(tmp_path):
    db_file = str(tmp_path / "concurrent_mig.db")
    errors: list[BaseException] = []
    lock = threading.RLock()

    def _worker():
        try:
            _ = TaskStateStore(db_path=db_file)
        except BaseException as exc:
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    assert not errors
