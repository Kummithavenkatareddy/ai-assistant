"""Exercise real API startup in a separate interpreter and an empty data directory."""
import os
from pathlib import Path
import subprocess
import sys
import pytest


@pytest.mark.parametrize("legacy_rows", [False, True])
def test_fresh_database_api_becomes_ready(tmp_path, legacy_rows):
    environment = {**os.environ, "SAM_DATA_DIR": str(tmp_path),
                   "SAM_DATABASE_PATH": str(tmp_path / "memory.db"),
                   "SAM_LOG_DIR": str(tmp_path / "logs")}
    script = '''
import win32api, win32gui, grpc, greenlet
from server.lifecycle import start_server_in_thread, stop_server
from persistence.task_state_store import get_task_state_store
from contracts.task_state import CanonicalTaskState
import os
if os.environ.get("SAM_TEST_LEGACY_ROWS") == "1":
    store = get_task_state_store()
    for status in ("CREATED", "QUEUED", "RUNNING", "WAITING_FOR_USER"):
        store.save_canonical_task(CanonicalTaskState(task_id=status, status=status, goal=""))
import httpx
server = start_server_in_thread(port=0, startup_timeout=30)
try:
    port = server.servers[0].sockets[0].getsockname()[1]
    response = httpx.get(f"http://127.0.0.1:{port}/health", timeout=5)
    response.raise_for_status()
    assert response.json()["execution_ready"] is True
    if os.environ.get("SAM_TEST_LEGACY_ROWS") == "1":
        assert store.get_canonical_task("QUEUED").status == "WAITING_FOR_USER"
        assert store.get_canonical_task("RUNNING").status == "OUTCOME_UNKNOWN"
    print("STARTUP_SMOKE_OK")
finally:
    stop_server()
'''
    environment["SAM_TEST_LEGACY_ROWS"] = "1" if legacy_rows else "0"
    result = subprocess.run([sys.executable, "-c", script], env=environment,
                            cwd=Path(__file__).resolve().parents[2],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "STARTUP_SMOKE_OK" in result.stdout
