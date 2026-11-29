"""Canonical Worker Pool, Bounded LLM Concurrency, and Agents Panel Projection Tests.

Replaces retired legacy ``core.agent_pool`` unit tests by verifying the same
behavioral invariants on authoritative ``DeterministicScheduler``,
``BoundedAgentCallRunner``, ``project_agents_panel_state``, and ``TaskStateStore``.
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agents._concurrency import AgentCapacityExceededError, BoundedAgentCallRunner
from contracts.task_state import CanonicalTaskState, TaskStateEnum
from events.projections.agents import project_agents_panel_state
from orchestration.scheduling.scheduler import DeterministicScheduler
from persistence.task_state_store import TaskStateStore


def test_01_scheduler_and_projection_start_idle(tmp_path):
    """Scheduler starts with bounded idle worker slots and zero active tasks."""
    store = TaskStateStore(db_path=str(tmp_path / "workers_idle.db"))
    sched = DeterministicScheduler(max_workers=3, task_store=store)
    try:
        panel = project_agents_panel_state(sched, store, default_max_workers=3)
        assert len(panel["actual_agent_pool"]) == 3
        assert all(w["state"] == "IDLE" for w in panel["actual_agent_pool"])
        assert all(w["task_id"] is None for w in panel["actual_agent_pool"])
        assert sched.get_active_tasks() == []
    finally:
        sched.shutdown(wait=False)


def test_02_active_worker_assignment_and_saturation_projection(tmp_path):
    """Active scheduler workers reflect explicit task ownership and clear after completion."""
    store = TaskStateStore(db_path=str(tmp_path / "workers_active.db"))
    fake_sched = MagicMock()
    fake_sched.max_workers = 3
    fake_sched.get_active_tasks.return_value = []
    fake_sched.get_worker_statuses.return_value = [
        SimpleNamespace(
            worker_id="SchedulerWorker-0",
            is_busy=True,
            current_task_id="task_1",
            current_tool_name="spotify.open",
            started_at=100.0,
        ),
        SimpleNamespace(
            worker_id="SchedulerWorker-1",
            is_busy=True,
            current_task_id="task_2",
            current_tool_name="browser.open",
            started_at=101.0,
        ),
        SimpleNamespace(
            worker_id="SchedulerWorker-2",
            is_busy=False,
            current_task_id=None,
            current_tool_name=None,
            started_at=None,
        ),
    ]

    panel = project_agents_panel_state(fake_sched, store)
    by_id = {w["agent_id"]: w for w in panel["actual_agent_pool"]}
    assert by_id["SchedulerWorker-0"]["state"] == "RUNNING"
    assert by_id["SchedulerWorker-0"]["task_id"] == "task_1"
    assert by_id["SchedulerWorker-1"]["state"] == "RUNNING"
    assert by_id["SchedulerWorker-1"]["task_id"] == "task_2"
    assert by_id["SchedulerWorker-2"]["state"] == "IDLE"
    assert by_id["SchedulerWorker-2"]["task_id"] is None

    # After completion, zero stale active workers remain
    fake_sched.get_worker_statuses.return_value = [
        SimpleNamespace(
            worker_id=f"SchedulerWorker-{idx}",
            is_busy=False,
            current_task_id=None,
            current_tool_name=None,
            started_at=None,
        )
        for idx in range(3)
    ]
    panel_after = project_agents_panel_state(fake_sched, store)
    assert all(w["state"] == "IDLE" for w in panel_after["actual_agent_pool"])
    assert all(w["task_id"] is None for w in panel_after["actual_agent_pool"])


def test_03_bounded_agent_call_runner_enforces_concurrency_limit():
    """BoundedAgentCallRunner enforces bounded in-flight LLM call capacity."""
    runner = BoundedAgentCallRunner(max_workers=2, max_in_flight=2)
    entered = threading.Event()
    release = threading.Event()
    results = []

    def blocked_call(tag: str) -> str:
        if tag == "first":
            entered.set()
        release.wait(timeout=2.0)
        return tag

    try:
        t1 = threading.Thread(target=lambda: results.append(runner.run_sync(lambda: blocked_call("first"), timeout_s=2.0)))
        t2 = threading.Thread(target=lambda: results.append(runner.run_sync(lambda: blocked_call("second"), timeout_s=2.0)))
        t1.start()
        t2.start()
        assert entered.wait(timeout=1.0)
        time.sleep(0.05)

        with pytest.raises(AgentCapacityExceededError):
            runner.run_sync(lambda: "third", timeout_s=0.1)

        release.set()
        t1.join(timeout=2.0)
        t2.join(timeout=2.0)
        assert sorted(results) == ["first", "second"]
    finally:
        release.set()
        runner.shutdown(wait=True)


def test_04_cancelled_task_clears_active_projection(tmp_path):
    """Terminated/cancelled canonical tasks never remain active in panel projections."""
    store = TaskStateStore(db_path=str(tmp_path / "workers_cancel.db"))
    task = CanonicalTaskState(
        task_id="t_dead",
        session_id="sess_w",
        goal="test task",
        status=TaskStateEnum.RUNNING.value,
    )
    store.save_canonical_task(task)
    sched = DeterministicScheduler(max_workers=2, task_store=store)
    try:
        ok, _, _ = store.transition_canonical_task("t_dead", TaskStateEnum.CANCELLED.value, reason="Worker terminated")
        assert ok is True
        panel = project_agents_panel_state(sched, store)
        queued_ids = [item["task_id"] for item in panel["queued_tasks"]]
        assert "t_dead" not in queued_ids
    finally:
        sched.shutdown(wait=False)


def test_05_real_scheduler_worker_saturation_and_drain(tmp_path):
    """Real DeterministicScheduler caps concurrent running workers at max_workers and drains to IDLE."""
    from contracts.action_result import ActionResult
    from contracts.schemas import PermissionLevel, ToolParameter, ToolSchema
    from execution.tools.base import BaseTool
    from execution.tools.calling_layer import ToolCallingLayer
    from execution.tools.registry import ToolRegistry
    from orchestration.task_graph.task import Task
    from orchestration.task_graph.task_graph import TaskGraph

    entered_lock = threading.Lock()
    entered_tasks: list[str] = []
    three_entered = threading.Event()
    release_gate = threading.Event()

    class _BarrierTool(BaseTool):
        required_resources = []

        def __init__(self) -> None:
            super().__init__(
                name="test.barrier",
                description="Blocks until test gate releases",
                input_schema=ToolSchema(
                    name="test.barrier",
                    description="Blocks until test gate releases",
                    parameters={
                        "tag": ToolParameter(name="tag", type_name="string", description="task tag", required=False)
                    },
                ),
                permission_level=PermissionLevel.READ_ONLY,
            )

        def _do_execute(self, params, execution_context=None):
            tid = str((params or {}).get("tag", ""))
            with entered_lock:
                entered_tasks.append(tid)
                if len(entered_tasks) >= 3:
                    three_entered.set()
            release_gate.wait(timeout=5.0)
            return ActionResult.execution_success(action="test.barrier", data={"tag": tid})

    reg = ToolRegistry()
    reg.register(_BarrierTool())
    store = TaskStateStore(db_path=str(tmp_path / "workers_real_sat.db"))
    sched = DeterministicScheduler(
        tool_calling_layer=ToolCallingLayer(reg, task_store=store),
        max_workers=3,
        task_store=store,
    )
    try:
        parent_id = "parent_sat_4"
        store.save_canonical_task(
            CanonicalTaskState(
                task_id=parent_id,
                session_id="sess_sat",
                goal="Run 4 parallel steps",
                status=TaskStateEnum.RUNNING.value,
            )
        )
        graph = TaskGraph(graph_id="plan_sat_4", session_id="sess_sat")
        for idx in range(4):
            sid = f"step_{idx}"
            tid = f"sat_task_{idx}"
            graph.add_task(
                Task(
                    task_id=tid,
                    parent_task_id=parent_id,
                    session_id="sess_sat",
                    step_id=sid,
                    goal=f"Run step {idx}",
                    tool_name="test.barrier",
                    tool_arguments={"tag": tid},
                    required_tools=["test.barrier"],
                    input_context={
                        "parent_task_id": parent_id,
                        "plan_id": "plan_sat_4",
                        "plan_version": "1",
                        "step_id": sid,
                        "correlation_id": parent_id,
                    },
                )
            )
        sub = sched.submit_graph(graph)
        assert sub.accepted is True
        assert three_entered.wait(timeout=4.0), f"Expected 3 saturated workers, entered={entered_tasks}"
        time.sleep(0.05)

        panel_busy = project_agents_panel_state(sched, store)
        busy_workers = [w for w in panel_busy["actual_agent_pool"] if w["state"] == "RUNNING"]
        assert len(busy_workers) == 3
        assert len(entered_tasks) == 3

        release_gate.set()
        done_ev = sched._graph_events["plan_sat_4"]
        assert done_ev.wait(timeout=5.0) is True

        # Wait briefly for worker finally blocks to mark statuses non-busy
        deadline = time.time() + 2.0
        while time.time() < deadline:
            if all(not ws.is_busy for ws in sched.get_worker_statuses()):
                break
            time.sleep(0.02)
        panel_done = project_agents_panel_state(sched, store)
        assert all(w["state"] == "IDLE" and w["task_id"] is None for w in panel_done["actual_agent_pool"])
    finally:
        release_gate.set()
        sched.shutdown(wait=True)
