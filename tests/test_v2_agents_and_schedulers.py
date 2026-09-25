"""
Unit tests for Sam V2 Agent, Scheduler, and Model Resource Manager Interfaces.
"""

from typing import Dict, Any, Optional, List
import pytest

from core.session.identifiers import (
    generate_session_id,
    generate_turn_id,
    generate_task_id,
    generate_correlation_id,
    generate_idempotency_key,
)
from core.session.context import SessionContext, TurnContext, TaskContext
from core.task_graph.task import Task
from core.task_graph.task_graph import TaskGraph
from core.results.action_result import ActionResult
from core.system_events.event import SystemEvent
from core.cancellation.token import CancellationToken
from core.scheduler.interfaces import IScheduler
from core.scheduler.models import ScheduleRequest, ScheduleResult, WorkerStatus
from models.resource_manager.requests import (
    ModelKind,
    ModelPriority,
    ModelRequest,
    ModelLease,
)
from models.resource_manager.interfaces import IModelResourceManager
from agents.interfaces.coordinator import ICoordinator
from agents.interfaces.planner import IPlanner
from agents.interfaces.executor import IExecutionAgent
from agents.interfaces.verifier import IVerifier


def test_session_and_turn_identifiers():
    sid = generate_session_id()
    tid = generate_turn_id()
    task_id = generate_task_id()
    corr_id = generate_correlation_id()
    idem_key = generate_idempotency_key("whatsapp.send", {"text": "hello"})

    assert sid.startswith("sess_")
    assert tid.startswith("turn_")
    assert task_id.startswith("task_")
    assert corr_id.startswith("corr_")
    assert idem_key.startswith("idem_")

    # Idempotency key stability
    assert idem_key == generate_idempotency_key("whatsapp.send", {"text": "hello"})


def test_session_and_turn_context_containment():
    session_ctx = SessionContext(session_id="s1", user_id="user_1")
    turn_ctx = TurnContext(
        session_id="s1",
        turn_id="t1",
        user_raw_input="Play some rock music",
        active_window="Spotify",
    )
    session_ctx.add_turn(turn_ctx)

    assert len(session_ctx.turns) == 1
    assert session_ctx.turns[0].user_raw_input == "Play some rock music"


class MockScheduler(IScheduler):
    """Skeleton mock scheduler testing IScheduler protocol."""

    def __init__(self):
        self._submitted_graphs = []

    def submit_task(self, task: Task, cancellation_token: Optional[CancellationToken] = None) -> ScheduleResult:
        g = TaskGraph()
        g.add_task(task)
        return self.submit_graph(g, cancellation_token)

    def submit_graph(self, graph: TaskGraph, cancellation_token: Optional[CancellationToken] = None) -> ScheduleResult:
        self._submitted_graphs.append(graph)
        return ScheduleResult(graph_id=graph.graph_id, accepted=True)

    def cancel_task(self, task_id: str, reason: str = "") -> bool:
        return True

    def cancel_graph(self, graph_id: str, reason: str = "") -> bool:
        return True

    def inspect_task(self, task_id: str) -> Optional[Task]:
        return None

    def inspect_graph(self, graph_id: str) -> Optional[TaskGraph]:
        return None

    def get_active_tasks(self) -> List[Task]:
        return []

    def get_worker_statuses(self) -> List[WorkerStatus]:
        return []

    def shutdown(self, wait: bool = True) -> None:
        pass


def test_scheduler_skeleton_interface():
    sched = MockScheduler()
    t = Task(goal="Open browser")
    res = sched.submit_task(t)
    assert res.accepted is True
    assert len(sched._submitted_graphs) == 1


def test_model_request_priority_ordering():
    p0_req = ModelRequest(priority=ModelPriority.P0_INTERACTION, prompt="Turn input")
    p1_req = ModelRequest(priority=ModelPriority.P1_TASK, prompt="Tool args")
    p2_req = ModelRequest(priority=ModelPriority.P2_BACKGROUND, prompt="Summarize memory")

    # Min-heap priority comparison: P0 (10) < P1 (20) < P2 (30)
    assert p0_req < p1_req < p2_req


class MockModelResourceManager(IModelResourceManager):
    def __init__(self):
        self._leases = []

    def acquire_lease(self, request: ModelRequest, timeout: Optional[float] = None) -> Optional[ModelLease]:
        lease = ModelLease(model_kind=request.model_kind, owner_id=request.request_id)
        self._leases.append(lease)
        return lease

    def release_lease(self, lease: ModelLease) -> None:
        lease.released_at = 12345.0

    def cancel_request(self, request_id: str) -> bool:
        return True

    def inspect_queue(self, kind: Optional[ModelKind] = None) -> List[ModelRequest]:
        return []

    def inspect_active_leases(self, kind: Optional[ModelKind] = None) -> List[ModelLease]:
        return [l for l in self._leases if l.is_active]


def test_model_resource_manager_skeleton_interface():
    mrm = MockModelResourceManager()
    req = ModelRequest(model_kind=ModelKind.FAST_1_7B, priority=ModelPriority.P0_INTERACTION)
    lease = mrm.acquire_lease(req)
    assert lease is not None
    assert lease.is_active is True
    assert len(mrm.inspect_active_leases()) == 1

    mrm.release_lease(lease)
    assert lease.is_active is False
    assert len(mrm.inspect_active_leases()) == 0


class MockPlanner(IPlanner):
    def create_plan(self, goal: str, turn_context: TurnContext, available_tools: List[str], cancellation_token: Optional[CancellationToken] = None) -> TaskGraph:
        g = TaskGraph()
        t = Task(goal=goal, required_tools=available_tools[:1])
        g.add_task(t)
        return g

    def replan(self, failed_task: Task, error_message: str, current_graph: TaskGraph, turn_context: TurnContext, cancellation_token: Optional[CancellationToken] = None) -> TaskGraph:
        return current_graph


def test_agent_interface_compliance():
    planner = MockPlanner()
    turn_ctx = TurnContext(session_id="s1", turn_id="t1", user_raw_input="Check weather")
    graph = planner.create_plan("Check weather", turn_ctx, ["weather.get"])
    assert len(graph) == 1
    ready = graph.get_ready_tasks()
    assert len(ready) == 1
    assert ready[0].goal == "Check weather"
