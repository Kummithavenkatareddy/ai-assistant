from unittest.mock import Mock

import pytest

from contracts.task_state import CanonicalTaskState
from contracts.agents.orchestration import OrchestrationRequest
from orchestration.orchestrator import Orchestrator
from persistence.task_state_store import TaskStateStore


@pytest.mark.parametrize("status,target", [
    ("CREATED", "WAITING_FOR_USER"), ("QUEUED", "WAITING_FOR_USER"),
    ("PLANNING", "WAITING_FOR_USER"), ("RUNNING", "OUTCOME_UNKNOWN"),
    ("VERIFYING", "OUTCOME_UNKNOWN"), ("RECOVERING", "OUTCOME_UNKNOWN"),
    ("WAITING_FOR_RESOURCE", "PAUSED"),
])
@pytest.mark.parametrize("admission", [None, {}, {"task_id": "bad", "goal": ""},
    {"task_id": "another-task", "goal": "Open Calculator"},
    {"task_id": "bad", "goal": "   "}])
def test_invalid_admission_is_preserved_without_dispatch(tmp_path, status, target, admission):
    store = TaskStateStore(str(tmp_path / "recovery.db"))
    store.save_canonical_task(CanonicalTaskState(task_id="bad", goal="", status=status))
    if admission is not None:
        store.persist_lifecycle_event("bad", "REQUEST_ACCEPTED", admission)
    scheduler = Mock()
    orch = Orchestrator(task_store=store, scheduler=scheduler)
    orch._plan_and_schedule = Mock(side_effect=AssertionError("Invalid task dispatched"))
    result = orch.recover_durable_queue()
    assert result["tasks"] == [{"task_id": "bad", "action": "REVIEW_REQUIRED"}]
    saved = store.get_canonical_task("bad")
    assert saved.status == target and saved.goal == "" and not saved.resumable
    assert orch.recover_durable_queue()["recovered_count"] == 0
    assert len([e for e in store.get_task_events("bad") if e["event_type"] == "RECOVERY_BLOCKED"]) == 1
    orch._plan_and_schedule.assert_not_called()
    scheduler.submit_graph.assert_not_called()


@pytest.mark.parametrize("status", ["WAITING_FOR_USER", "PAUSED", "OUTCOME_UNKNOWN"])
def test_parked_empty_goal_never_requires_request_validation(tmp_path, status):
    store = TaskStateStore(str(tmp_path / "recovery.db"))
    store.save_canonical_task(CanonicalTaskState(task_id="parked", status=status, goal=""))
    orch = Orchestrator(task_store=store, scheduler=Mock())
    assert orch.recover_durable_queue()["recovered_count"] == 0
    assert store.get_canonical_task("parked").status == status


def test_invalid_record_does_not_block_valid_durable_request(tmp_path):
    store = TaskStateStore(str(tmp_path / "recovery.db"))
    store.save_canonical_task(CanonicalTaskState(task_id="bad", status="QUEUED", goal=""))
    request = OrchestrationRequest(task_id="valid", goal="Open Calculator", session_id="s")
    store.save_canonical_task(CanonicalTaskState(task_id="valid", session_id="s", status="QUEUED", goal=request.goal))
    store.persist_lifecycle_event("valid", "REQUEST_ACCEPTED", request.to_dict())
    orch = Orchestrator(task_store=store, scheduler=Mock())
    orch._plan_and_schedule = Mock()
    result = orch.recover_durable_queue()
    assert result["recovered_count"] == 2
    orch._plan_and_schedule.assert_called_once_with(request)
