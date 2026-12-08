"""
Automated Verification Suite for SAM Production Packaging & Sidecar Deployment.
Validates:
- Scoped directory segregation (%LOCALAPPDATA% / SAM_DATA_DIR)
- Authoritative database and log path resolution
- Safe file writer trash redirection
- Config manager template seeding and persistence
- Self-protection of production data directories
- Data preservation across restarts
"""

import os
import shutil
import tempfile
import pytest
from pathlib import Path

from persistence.task_state_store import (
    TaskStateStore,
    get_canonical_database_path,
)
from contracts.task_state import CanonicalTaskState
from logs.logger import get_canonical_log_dir
from security.filesystem_policy import ScopedFileSystemPolicy
from capabilities.filesystem.safe_writer import SafeFileWriter
from services.config_manager import ConfigManager


@pytest.fixture
def clean_data_env(tmp_path, monkeypatch):
    """Provides an isolated AppData directory environment simulating production."""
    custom_data_dir = tmp_path / "SAM_AppData"
    custom_data_dir.mkdir(parents=True, exist_ok=True)
    
    monkeypatch.setenv("SAM_DATA_DIR", str(custom_data_dir))
    monkeypatch.delenv("SAM_DATABASE_PATH", raising=False)
    monkeypatch.delenv("SAM_LOG_DIR", raising=False)
    monkeypatch.delenv("SAM_CONFIG_DIR", raising=False)
    monkeypatch.delenv("SAM_TRASH_DIR", raising=False)

    yield custom_data_dir


def test_production_database_path_resolution(clean_data_env):
    """Verifies that database resolves to SAM_DATA_DIR/database/memory.db."""
    expected_db = clean_data_env / "database" / "memory.db"
    resolved_db = Path(get_canonical_database_path())
    assert resolved_db == expected_db.resolve()

    # Initialize store and verify SQLite tables created in custom directory
    store = TaskStateStore(db_path=str(resolved_db))
    assert Path(store.db_path).exists()
    assert expected_db.exists()

    # Record a task and verify persistence
    task_id = "test-prod-task-001"
    store.save_canonical_task(
        CanonicalTaskState(
            task_id=task_id,
            session_id="session-prod-1",
            goal="Run production validation",
        )
    )
    task = store.get_canonical_task(task_id)
    assert task is not None
    assert task.task_id == task_id


def test_production_data_preservation_across_restarts(clean_data_env):
    """Verifies user data is durable across store instantiations / restarts."""
    expected_db = str(clean_data_env / "database" / "memory.db")
    store1 = TaskStateStore(db_path=expected_db)
    store1.save_canonical_task(
        CanonicalTaskState(
            task_id="preserved-task-99",
            session_id="session-durable",
            goal="Critical preserved data",
        )
    )

    # Re-initialize store from scratch (simulating desktop restart)
    store2 = TaskStateStore(db_path=expected_db)
    recovered = store2.get_canonical_task("preserved-task-99")
    assert recovered is not None
    assert recovered.goal == "Critical preserved data"


def test_production_log_dir_resolution(clean_data_env):
    """Verifies that logs resolve to SAM_DATA_DIR/logs."""
    expected_logs = clean_data_env / "logs"
    resolved_logs = Path(get_canonical_log_dir())
    assert resolved_logs == expected_logs.resolve()


def test_safe_writer_trash_redirection(clean_data_env):
    """Verifies SafeFileWriter redirects trash to SAM_DATA_DIR/.sam_trash."""
    expected_trash = clean_data_env / ".sam_trash"
    writer = SafeFileWriter()
    assert writer.trash_dir == expected_trash.resolve()


def test_config_manager_seeding(clean_data_env):
    """Verifies ConfigManager seeds default configs into SAM_DATA_DIR/config."""
    cfg = ConfigManager()
    expected_config_dir = clean_data_env / "config"
    assert Path(cfg.config_dir) == expected_config_dir.resolve()
    assert (expected_config_dir / "settings.json").exists()


def test_production_data_dir_self_protection(clean_data_env):
    """Verifies ScopedFileSystemPolicy automatically protects SAM_DATA_DIR."""
    policy = ScopedFileSystemPolicy()
    assert clean_data_env.resolve() in policy.internal_protected_paths
    assert (clean_data_env / "database").resolve() in policy.internal_protected_paths

    # Attempting to check protection on a database file inside SAM_DATA_DIR
    target_db = clean_data_env / "database" / "memory.db"
    is_prot, reason = policy.is_protected_target(target_db)
    assert is_prot is True


def test_approval_manager_respects_data_dir(clean_data_env):
    """Verifies ApprovalManager automatically binds to SAM_DATA_DIR/database/memory.db."""
    from security.approval_manager import get_approval_manager, reset_approval_manager
    reset_approval_manager()
    try:
        mgr = get_approval_manager()
        expected_db = (clean_data_env / "database" / "memory.db").resolve()
        assert Path(mgr.db_path).resolve() == expected_db
    finally:
        reset_approval_manager()


def test_port_availability_detection():
    """Verifies loopback port availability detection and ephemeral port binding logic."""
    import socket
    # Bind an ephemeral port to make it occupied
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    occupied_port = sock.getsockname()[1]

    # Verify socket is in use
    test_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    test_sock.settimeout(0.2)
    with pytest.raises(OSError):
        test_sock.bind(("127.0.0.1", occupied_port))
    test_sock.close()

    # Release socket
    sock.close()

    # Now verify port can be rebound after release
    rebind_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    rebind_sock.bind(("127.0.0.1", occupied_port))
    rebind_sock.close()

