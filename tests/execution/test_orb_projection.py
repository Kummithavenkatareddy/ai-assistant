from contracts.task_state import CanonicalTaskState, TaskStateEnum
from server.task_presentation import task_summary


def test_all_canonical_states_have_safe_projection():
    for status in TaskStateEnum:
        task = CanonicalTaskState(status=status, variables={"secret": "hidden"},
                                  recovery_state={"reasoning": "private"})
        data = task_summary(task).model_dump()
        assert data["status"] == status.value
        assert "secret" not in str(data) and "private" not in str(data)
        assert data["step_index"] is None


def test_completion_requires_verified_aggregate():
    task = CanonicalTaskState(status="COMPLETED")
    assert task_summary(task).verification_state == "unknown"
    task.recovery_state = {"final_result": {"outcome": "COMPLETED", "completed_steps": ["step"], "failed_steps": []}}
    assert task_summary(task).verification_state == "verified"
    task.status = "OUTCOME_UNKNOWN"
    assert task_summary(task).verification_state == "unknown"


def test_search_and_coordination_are_structured_operations():
    task = CanonicalTaskState(status="RUNNING", active_tool="web_search")
    assert task_summary(task).activity_phase == "searching"
    task.active_tool = "unrecognized_secret_tool"
    assert task_summary(task).activity_summary is None
    task.active_agent = "orchestrator"
    assert task_summary(task).activity_phase == "coordinating"


def test_persisted_step_activity_progress_and_concurrency(tmp_path):
    from persistence.task_state_store import TaskStateStore
    store = TaskStateStore(str(tmp_path / "orb.db"))
    task = CanonicalTaskState(task_id="parent", status="RUNNING")
    store.save_canonical_task(task)
    plan = {"plan_data": {"tasks": [{"step_id": "first"}, {"step_id": "second"}]}}
    store.set_step_activity("parent", "second", "executing", "browser.search")
    current = store.get_canonical_task("parent")
    p = task_summary(current, plan)
    assert (p.step_index, p.step_count, p.activity_phase) == (2, 2, "searching")
    assert current.status == "RUNNING"
    store.set_step_activity("parent", "second", "verifying", "browser.search")
    p = task_summary(store.get_canonical_task("parent"), plan)
    assert p.activity_phase == "verifying" and p.active_agent == "verifier"
    store.set_step_activity("parent", "first", "executing", "desktop.open_app")
    p = task_summary(store.get_canonical_task("parent"), plan)
    assert p.activity_phase == "coordinating" and p.step_index is None
    store.set_step_activity("parent", "first", None)
    store.set_step_activity("parent", "second", None)
    assert store.get_canonical_task("parent").variables["operational_steps"] == {}
