"""Phase 9R-C1 storage concurrency, rollback, in-memory reset, and collection isolation tests."""

from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from contracts.task_state import CanonicalTaskState
from persistence.task_state_store import TaskStateStore
from persistence.database import (
    UnsafeDatabasePathError,
    assert_safe_database_path,
    get_production_database_dir,
    open_sqlite_connection,
    reset_in_memory_connections,
    resolve_task_database_path,
)
from security.approval_manager import ApprovalManager
from security.capability import CapabilitySigner


def test_conftest_enforces_isolated_storage_at_collection_and_runtime(tmp_path):
    """Test harness already provides TESTING=1 and non-production storage paths."""
    assert os.environ.get("TESTING") == "1"
    resolved = resolve_task_database_path()
    prod_dir = os.path.normcase(get_production_database_dir())
    assert os.path.normcase(os.path.dirname(resolved)) != prod_dir


def test_file_uri_targeting_production_dir_fails_closed(monkeypatch):
    """file: URIs referencing repo database/ fail closed under TESTING=1, while shared memory URIs remain allowed."""
    monkeypatch.setenv("TESTING", "1")
    prod_mem = Path(get_production_database_dir()) / "memory.db"
    prod_uri = prod_mem.resolve().as_uri()
    with pytest.raises(UnsafeDatabasePathError):
        assert_safe_database_path(prod_uri, logical_name="uri_test")

    assert assert_safe_database_path("file:sam_shared_mem?mode=memory&cache=shared") == "file:sam_shared_mem?mode=memory&cache=shared"


def test_in_memory_connection_concurrency_rollback_and_reset():
    """Shared ':memory:' TaskStateStore is thread-safe, rolls back failed transactions, and clears on reset."""
    reset_in_memory_connections()
    TaskStateStore.set_instance(None)
    store = TaskStateStore(db_path=":memory:")

    # Concurrent multi-thread writes against shared ':memory:' store
    def _create_one(idx: int) -> str:
        tid = f"mem_thr_{idx}"
        store.create_canonical_task_once(
            CanonicalTaskState(task_id=tid, goal=f"Concurrent task {idx}", session_id="mem_s1")
        )
        return tid

    with ThreadPoolExecutor(max_workers=8) as pool:
        tids = list(pool.map(_create_one, range(16)))
    assert len(tids) == 16
    for tid in tids:
        assert store.get_canonical_task(tid) is not None

    # Failed transaction must roll back cleanly without leaking uncommitted row
    with pytest.raises(RuntimeError, match="forced_rollback"):
        with store._conn() as conn:
            conn.execute(
                "INSERT INTO tasks (task_id, workflow_id, action, status, created_at, updated_at) "
                "VALUES (?, 'wf', 'act', 'RUNNING', 1.0, 1.0)",
                ("rolled_back_task",),
            )
            raise RuntimeError("forced_rollback")

    with store._conn() as conn:
        row = conn.execute("SELECT task_id FROM tasks WHERE task_id = ?", ("rolled_back_task",)).fetchone()
        assert row is None

    # Resetting closes and evicts cached ':memory:' DB cleanly (zero state leakage)
    closed = reset_in_memory_connections()
    assert closed >= 1
    fresh_store = TaskStateStore(db_path=":memory:")
    assert fresh_store.get_canonical_task("mem_thr_0") is None


def test_parallel_approval_attempt_claim_atomicity(tmp_path, monkeypatch):
    """Concurrent workers attempting to claim the same approval across threads only allow one winner."""
    db_file = str(tmp_path / "concurrent_claim.db")
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("SAM_DATABASE_PATH", db_file)

    store = TaskStateStore(db_path=db_file)
    signer = CapabilitySigner(process_instance_id="proc-conc-9rc1")
    am = ApprovalManager(db_path=db_file, process_instance_id=signer.process_instance_id)

    store.create_canonical_task_once(
        CanonicalTaskState(task_id="task_race", goal="Race test", session_id="s_race")
    )
    appr_id = am.create_pending_approval(
        task_id="task_race",
        session_id="s_race",
        turn_id="t1",
        agent_identity="ExecutionAgent",
        tool_name="whatsapp.send_message",
        operation="send_message",
        canonical_resource_id="Rahul",
        arguments={"contact_name": "Rahul", "message": "Hi"},
        human_preview_text="Send Hi to Rahul",
    )
    assert am.record_human_decision(approval_id=appr_id, decision="APPROVED", session_id="s_race") is True

    attempt_ids = [
        store.create_execution_attempt(
            task_id="task_race",
            approval_id=None,
            lease_id=f"lease-{i}",
            tool_name="whatsapp.send_message",
            operation="send_message",
            canonical_resource_id="Rahul",
            canonical_arg_digest=am.get_approval(appr_id)["canonical_arg_digest"],
            process_instance_id=signer.process_instance_id,
        )
        for i in range(6)
    ]

    def _try_claim(i: int) -> bool:
        try:
            am.claim_approval_for_attempt(
                attempt_id=attempt_ids[i],
                approval_id=appr_id,
                lease_id=f"lease-{i}",
            )
            return True
        except Exception:
            return False

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(_try_claim, range(6)))

    assert sum(1 for ok in outcomes if ok) == 1


def test_subprocess_isolation_and_fail_closed_when_unset(tmp_path):
    """Spawned child processes preserve isolation when configured and fail closed if unconfigured under TESTING=1."""
    child_data = tmp_path / "child_data"
    env_ok = dict(os.environ)
    env_ok["TESTING"] = "1"
    env_ok["SAM_DATA_DIR"] = str(child_data)
    for k in ("SAM_DATABASE_PATH", "SAM_MEMORY_DATABASE_PATH", "SAM_CONTACTS_DATABASE_PATH", "PYTEST_CURRENT_TEST"):
        env_ok.pop(k, None)

    out = subprocess.check_output(
        [sys.executable, "-c", "from persistence.database import resolve_task_database_path; print(resolve_task_database_path())"],
        env=env_ok,
        text=True,
    ).strip()
    assert Path(out).resolve() == (child_data / "database" / "memory.db").resolve()

    env_fail = dict(env_ok)
    env_fail.pop("SAM_DATA_DIR", None)
    proc = subprocess.run(
        [sys.executable, "-c", "from persistence.database import resolve_task_database_path; resolve_task_database_path()"],
        env=env_fail,
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    assert "UnsafeDatabasePathError" in proc.stderr
