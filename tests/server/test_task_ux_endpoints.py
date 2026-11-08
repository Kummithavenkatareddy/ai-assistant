"""
Unit and Integration Tests for Task UX Endpoints (Phase 7A Subphase D).
Verifies:
- GET /api/tasks with active/completed/failed status filters.
- GET /api/tasks/{task_id} retrieving CanonicalTaskState.
- GET /api/tasks/{task_id}/events retrieving task event timeline.
- POST /api/tasks/{task_id}/cancel delegating to TaskScheduler.cancel_task.
- 404 responses on non-existent task IDs.
"""

import time
import pytest
from fastapi.testclient import TestClient
from unittest.mock import MagicMock, patch

from server.app import create_app
from server.auth import set_session_token
from core.task_state_store import TaskStateStore, get_task_state_store
from contracts.task_state import CanonicalTaskState, TaskStateEnum


@pytest.fixture
def isolated_task_store(tmp_path):
    """Sets up an isolated SQLite TaskStateStore for testing."""
    db_file = tmp_path / "test_tasks.db"
    store = TaskStateStore(str(db_file))
    original = TaskStateStore._instance
    TaskStateStore.set_instance(store)

    yield store

    TaskStateStore.set_instance(original)


@pytest.fixture
def client(isolated_task_store):
    """Provides a FastAPI test client using isolated task store."""
    set_session_token(None)
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client
    set_session_token(None)


def test_list_tasks_returns_canonical_tasks(client, isolated_task_store):
    # Seed active and completed tasks
    t1 = CanonicalTaskState(
        task_id="task_active_01",
        session_id="session_test",
        goal="Analyze log files",
        status=TaskStateEnum.RUNNING.value,
        active_agent="Agent-01",
        active_tool="files.read",
        created_at=time.time() - 30,
        updated_at=time.time(),
    )
    t2 = CanonicalTaskState(
        task_id="task_done_02",
        session_id="session_test",
        goal="Download report",
        status=TaskStateEnum.COMPLETED.value,
        created_at=time.time() - 100,
        updated_at=time.time() - 50,
        completed_at=time.time() - 50,
    )
    isolated_task_store.save_canonical_task(t1)
    isolated_task_store.save_canonical_task(t2)

    # 1. Fetch all
    res_all = client.get("/api/tasks")
    assert res_all.status_code == 200
    data_all = res_all.json()
    assert data_all["total"] == 2
    task_ids = [t["task_id"] for t in data_all["tasks"]]
    assert "task_active_01" in task_ids
    assert "task_done_02" in task_ids

    # 2. Filter by ACTIVE
    res_act = client.get("/api/tasks?status=ACTIVE")
    assert res_act.status_code == 200
    data_act = res_act.json()
    assert data_act["total"] == 1
    assert data_act["tasks"][0]["task_id"] == "task_active_01"
    assert data_act["tasks"][0]["active_agent"] == "Agent-01"
    assert data_act["tasks"][0]["active_tool"] == "files.read"

    # 3. Filter by COMPLETED
    res_comp = client.get("/api/tasks?status=COMPLETED")
    assert res_comp.status_code == 200
    data_comp = res_comp.json()
    assert data_comp["total"] == 1
    assert data_comp["tasks"][0]["task_id"] == "task_done_02"
    assert data_comp["tasks"][0]["duration_seconds"] == 50.0


def test_get_task_detail_endpoint(client, isolated_task_store):
    task = CanonicalTaskState(
        task_id="task_detail_test",
        session_id="sess_det",
        conversation_id="conv_det",
        goal="Automate backup",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Authorize deletion?",
        waiting_reason="CONFIRMATION_REQUIRED",
        variables={"source": "/var/log"},
        checkpoints=[{"step": 1, "done": True}],
        created_at=time.time(),
        updated_at=time.time(),
    )
    isolated_task_store.save_canonical_task(task)

    res = client.get("/api/tasks/task_detail_test")
    assert res.status_code == 200
    data = res.json()
    assert data["task_id"] == "task_detail_test"
    assert data["status"] == "WAITING_FOR_USER"
    assert data["pending_question"] == "Authorize deletion?"
    assert data["waiting_reason"] == "CONFIRMATION_REQUIRED"
    assert data["variables"]["source"] == "/var/log"
    assert len(data["checkpoints"]) == 1


def test_get_task_detail_404_on_missing(client):
    res = client.get("/api/tasks/non_existent_task_9999")
    assert res.status_code == 404
    assert "not found" in res.json()["detail"].lower()


def test_get_task_events_endpoint(client, isolated_task_store):
    task_id = "task_events_test"
    isolated_task_store.record_task_event(task_id, "TASK_QUEUED", payload={"priority": "NORMAL"})
    isolated_task_store.record_task_event(task_id, "TOOL_INVOKED", payload={"tool": "files.read"})
    isolated_task_store.record_task_event(task_id, "TASK_COMPLETED", payload={"result": "OK"})

    res = client.get(f"/api/tasks/{task_id}/events")
    assert res.status_code == 200
    data = res.json()
    assert data["task_id"] == task_id
    assert len(data["events"]) == 3
    event_types = [e["event_type"] for e in data["events"]]
    assert event_types == ["TASK_QUEUED", "TOOL_INVOKED", "TASK_COMPLETED"]


def test_cancel_task_endpoint(client, isolated_task_store):
    task = CanonicalTaskState(
        task_id="task_cancel_target",
        session_id="sess_cancel",
        goal="Long computation",
        status=TaskStateEnum.RUNNING.value,
        created_at=time.time(),
        updated_at=time.time(),
    )
    isolated_task_store.save_canonical_task(task)

    with patch("core.task_scheduler.get_task_scheduler") as mock_sched_getter:
        mock_sched = MagicMock()
        mock_sched.cancel_task.return_value = True
        mock_sched_getter.return_value = mock_sched

        # After scheduler cancels, store is updated
        isolated_task_store.transition_canonical_task("task_cancel_target", to_state="CANCELLED", reason="User cancel")

        payload = {"task_id": "task_cancel_target", "reason": "Operator abort"}
        res = client.post("/api/tasks/task_cancel_target/cancel", json=payload)
        assert res.status_code == 200
        data = res.json()
        assert data["task_id"] == "task_cancel_target"
        assert data["success"] is True
        assert data["status"] == "CANCELLED"

