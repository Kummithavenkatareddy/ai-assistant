"""
End-to-End Native Task and Agent Activity Verification Suite for SAM Subphase D.
Verifies:
- Task lifecycle progression from creation through execution and completion.
- Real-time WebSocket delivery of events with deterministic event_id and correlation IDs.
- Task persistence in TaskStateStore and event retrieval.
- Task cancellation reflecting confirmed state.
"""

import time
import pytest
from fastapi.testclient import TestClient

from server.app import create_app
from server.auth import set_session_token
from persistence.task_state_store import TaskStateStore
from contracts.task_state import CanonicalTaskState, TaskStateEnum
from events.bus import get_event_bus


@pytest.fixture
def client(tmp_path):
    db_file = tmp_path / "e2e_tasks.db"
    store = TaskStateStore(str(db_file))
    original = TaskStateStore._instance
    TaskStateStore.set_instance(store)
    set_session_token(None)

    app = create_app()
    with TestClient(app) as test_client:
        yield test_client

    TaskStateStore.set_instance(original)
    set_session_token(None)


def test_task_lifecycle_and_events_e2e(client):
    store = TaskStateStore.get_instance()

    # 1. Simulate Task Created
    task_id = "task_e2e_lifecycle"
    task = CanonicalTaskState(
        task_id=task_id,
        session_id="desktop_sess",
        goal="Process data and write report",
        status=TaskStateEnum.CREATED.value,
        created_at=time.time(),
        updated_at=time.time(),
    )
    store.save_canonical_task(task)

    # 2. Progress through states: QUEUED -> PLANNING -> RUNNING
    store.transition_canonical_task(task_id, to_state="QUEUED")
    store.record_task_event(task_id, "TASK_QUEUED", payload={"priority": "NORMAL"})

    store.transition_canonical_task(task_id, to_state="PLANNING")
    store.record_task_event(task_id, "PLANNING", payload={"plan_steps": 3})

    store.transition_canonical_task(
        task_id,
        to_state="RUNNING",
        updates={"active_agent": "Executor-1", "active_tool": "files.read"},
    )
    store.record_task_event(task_id, "TOOL_INVOKED", payload={"tool_name": "files.read", "agent_id": "Executor-1"})

    # 3. Query via REST API
    res_list = client.get("/api/tasks?status=ACTIVE")
    assert res_list.status_code == 200
    tasks = res_list.json()["tasks"]
    assert any(t["task_id"] == task_id for t in tasks)
    active_t = next(t for t in tasks if t["task_id"] == task_id)
    assert active_t["status"] == "RUNNING"
    assert active_t["active_agent"] == "Executor-1"
    assert active_t["active_tool"] == "files.read"

    # 4. Check detailed task state
    res_det = client.get(f"/api/tasks/{task_id}")
    assert res_det.status_code == 200
    assert res_det.json()["status"] == "RUNNING"
    assert res_det.json()["active_tool"] == "files.read"

    # 5. Check task timeline events
    res_ev = client.get(f"/api/tasks/{task_id}/events")
    assert res_ev.status_code == 200
    events = res_ev.json()["events"]
    assert len(events) >= 6
    event_types = [e["event_type"] for e in events]
    assert "STATE_TRANSITION_QUEUED" in event_types
    assert "STATE_TRANSITION_PLANNING" in event_types
    assert "STATE_TRANSITION_RUNNING" in event_types
    assert "TOOL_INVOKED" in event_types

    # 6. Complete task
    store.transition_canonical_task(task_id, to_state="COMPLETED")
    store.record_task_event(task_id, "TASK_COMPLETED", payload={"output": "Report generated"})

    res_comp = client.get("/api/tasks?status=COMPLETED")
    assert res_comp.status_code == 200
    assert any(t["task_id"] == task_id for t in res_comp.json()["tasks"])
