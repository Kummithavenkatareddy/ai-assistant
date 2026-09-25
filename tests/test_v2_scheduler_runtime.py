"""
Comprehensive test suite for Sam V2 Deterministic DAG Scheduler Runtime.
Tests concurrency, dependency serialization, resource arbitration, cancellation, timeouts, retries, and events.
"""

import time
import threading
from typing import Dict, Any, List
import pytest

from core.task_graph.task import Task
from core.task_graph.task_graph import TaskGraph
from core.task_graph.states import TaskStatus, TaskPriority
from core.results.action_result import ActionResult, VerificationStatus
from core.resources.resource_manager import ResourceManager
from core.resources.resource import LockMode
from core.cancellation.token import CancellationTokenSource
from core.system_events.event import SystemEvent
from core.system_events.event_types import SystemEventType
from core.scheduler.scheduler import DeterministicScheduler
from tools.contracts.tool import BaseTool
from tools.contracts.schemas import ToolSchema, ToolParameter, PermissionLevel
from tools.contracts.registry import ToolRegistry
from tools.calling_layer.calling_layer import ToolCallingLayer


# ---------------------------------------------------------------------------
# Test Helpers and Mock Tools
# ---------------------------------------------------------------------------

class TimedMockTool(BaseTool):
    """Tool that sleeps for a controlled duration to verify concurrency."""

    def __init__(self, name: str = "mock.timed", duration: float = 0.1, required_resources=None):
        schema = ToolSchema(
            name=name,
            description="Mock tool with controlled execution duration",
            parameters={
                "value": ToolParameter(name="value", type_name="string", required=False, default=""),
            },
        )
        super().__init__(
            name=name,
            description="Timed mock",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=required_resources or [],
            has_verification=True,
        )
        self.duration = duration
        self.execution_times: List[float] = []

    def execute(self, params, context=None, cancellation_token=None):
        t_start = time.time()
        self.execution_times.append(t_start)

        # Check cancellation periodically during sleep
        step = 0.02
        elapsed = 0.0
        while elapsed < self.duration:
            if cancellation_token and cancellation_token.is_cancelled:
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"Cancelled during sleep: {cancellation_token.cancellation_reason}",
                    error_type="CancelledError",
                )
            time.sleep(step)
            elapsed += step

        return ActionResult.execution_success(
            action=self.name,
            message=f"Executed {self.name} for {self.duration}s",
            data={"value": params.get("value", ""), "started_at": t_start},
        )


class FlakyRetryableTool(BaseTool):
    """Tool that fails a configurable number of times with TimeoutError before succeeding."""

    def __init__(self, fail_count: int = 2):
        super().__init__(
            name="mock.flaky",
            description="Flaky tool",
            input_schema=ToolSchema(name="mock.flaky", description=""),
            permission_level=PermissionLevel.SAFE_WRITE,
        )
        self.fail_count = fail_count
        self.attempts = 0

    def execute(self, params, context=None, cancellation_token=None):
        self.attempts += 1
        if self.attempts <= self.fail_count:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Transient timeout attempt {self.attempts}",
                error_type="TimeoutError",
            )
        return ActionResult.execution_success(
            action=self.name,
            message=f"Succeeded on attempt {self.attempts}",
        )


@pytest.fixture(autouse=True)
def clean_system_state():
    """Reset ResourceManager before each test."""
    rm = ResourceManager.get_instance()
    rm.reset()
    yield
    rm.reset()


def create_test_scheduler(tools: List[BaseTool], max_workers: int = 4, event_sink=None):
    registry = ToolRegistry()
    for t in tools:
        registry.register(t)
    layer = ToolCallingLayer(registry=registry)
    return DeterministicScheduler(
        tool_calling_layer=layer,
        max_workers=max_workers,
        event_sink=event_sink,
    )


# ---------------------------------------------------------------------------
# 1. Single Task Execution
# ---------------------------------------------------------------------------

def test_single_task_execution():
    tool = TimedMockTool(name="mock.single", duration=0.05)
    scheduler = create_test_scheduler([tool])

    task = Task(goal="Run single task", tool_name="mock.single", tool_arguments={"value": "hello"})
    res = scheduler.execute_task(task, timeout=5.0)

    assert res.success is True
    assert res.data["value"] == "hello"
    assert task.status == TaskStatus.COMPLETED
    scheduler.shutdown()


# ---------------------------------------------------------------------------
# 2. Linear DAG (A -> B -> C)
# ---------------------------------------------------------------------------

def test_linear_dag_execution_order():
    tool = TimedMockTool(name="mock.step", duration=0.03)
    scheduler = create_test_scheduler([tool])

    graph = TaskGraph(graph_id="linear_graph")
    tA = Task(task_id="A", goal="Step A", tool_name="mock.step", tool_arguments={"value": "A"})
    tB = Task(task_id="B", goal="Step B", tool_name="mock.step", tool_arguments={"value": "B"})
    tC = Task(task_id="C", goal="Step C", tool_name="mock.step", tool_arguments={"value": "C"})

    graph.add_task(tA)
    graph.add_task(tB)
    graph.add_task(tC)

    graph.add_dependency("B", "A")
    graph.add_dependency("C", "B")

    g_res = scheduler.execute_graph(graph, timeout=5.0)

    assert g_res.is_success is True
    assert g_res.completed_tasks == ["A", "B", "C"]

    # Verify execution order via timestamps
    time_A = g_res.get_result("A").data["started_at"]
    time_B = g_res.get_result("B").data["started_at"]
    time_C = g_res.get_result("C").data["started_at"]
    assert time_A < time_B < time_C
    scheduler.shutdown()


# ---------------------------------------------------------------------------
# 3. Branching and Merge DAG (A -> B, C -> D)
# ---------------------------------------------------------------------------

def test_branch_and_merge_dag():
    r"""
          A
         / \
        B   C
         \ /
          D
    """
    tool = TimedMockTool(name="mock.branch", duration=0.04)
    scheduler = create_test_scheduler([tool], max_workers=4)

    graph = TaskGraph(graph_id="branch_merge_graph")
    tA = Task(task_id="A", goal="Root", tool_name="mock.branch")
    tB = Task(task_id="B", goal="Branch B", tool_name="mock.branch")
    tC = Task(task_id="C", goal="Branch C", tool_name="mock.branch")
    tD = Task(task_id="D", goal="Merge D", tool_name="mock.branch")

    for t in [tA, tB, tC, tD]:
        graph.add_task(t)

    graph.add_dependency("B", "A")
    graph.add_dependency("C", "A")
    graph.add_dependency("D", "B")
    graph.add_dependency("D", "C")

    g_res = scheduler.execute_graph(graph, timeout=5.0)

    assert g_res.is_success is True
    assert set(g_res.completed_tasks) == {"A", "B", "C", "D"}

    time_A = g_res.get_result("A").data["started_at"]
    time_B = g_res.get_result("B").data["started_at"]
    time_C = g_res.get_result("C").data["started_at"]
    time_D = g_res.get_result("D").data["started_at"]

    # A must finish before B and C start
    assert time_A < time_B
    assert time_A < time_C
    # D must start after both B and C
    assert time_D > time_B
    assert time_D > time_C
    scheduler.shutdown()


# ---------------------------------------------------------------------------
# 4. Independent Parallel Tasks (Concurrent Overlap)
# ---------------------------------------------------------------------------

def test_independent_parallel_tasks_execution():
    tool = TimedMockTool(name="mock.parallel", duration=0.08)
    scheduler = create_test_scheduler([tool], max_workers=4)

    graph = TaskGraph(graph_id="parallel_graph")
    t1 = Task(task_id="T1", goal="Parallel 1", tool_name="mock.parallel")
    t2 = Task(task_id="T2", goal="Parallel 2", tool_name="mock.parallel")
    t3 = Task(task_id="T3", goal="Parallel 3", tool_name="mock.parallel")

    for t in [t1, t2, t3]:
        graph.add_task(t)

    g_res = scheduler.execute_graph(graph, timeout=5.0)

    assert g_res.is_success is True
    assert len(g_res.completed_tasks) == 3

    # Total parallel duration should be significantly less than 3 * 0.08s = 0.24s
    assert g_res.duration_ms < 200.0
    assert g_res.telemetry["speedup_ratio"] > 1.2
    scheduler.shutdown()


# ---------------------------------------------------------------------------
# 5. Resource Conflict vs Independent Resources
# ---------------------------------------------------------------------------

def test_resource_conflict_serializes_execution():
    # Both tasks require "exclusive_db"
    tool = TimedMockTool(name="mock.res", duration=0.05, required_resources=["exclusive_db"])
    scheduler = create_test_scheduler([tool], max_workers=4)

    graph = TaskGraph(graph_id="resource_conflict_graph")
    t1 = Task(task_id="T1", goal="Task 1", tool_name="mock.res", required_resources=["exclusive_db"])
    t2 = Task(task_id="T2", goal="Task 2", tool_name="mock.res", required_resources=["exclusive_db"])

    graph.add_task(t1)
    graph.add_task(t2)

    g_res = scheduler.execute_graph(graph, timeout=5.0)

    assert g_res.is_success is True
    time_1 = g_res.get_result("T1").data["started_at"]
    time_2 = g_res.get_result("T2").data["started_at"]

    # One must finish before the second starts due to exclusive lock
    assert abs(time_1 - time_2) >= 0.04
    scheduler.shutdown()


def test_independent_resources_execute_in_parallel():
    tool1 = TimedMockTool(name="mock.res_a", duration=0.06, required_resources=["res_a"])
    tool2 = TimedMockTool(name="mock.res_b", duration=0.06, required_resources=["res_b"])
    scheduler = create_test_scheduler([tool1, tool2], max_workers=4)

    graph = TaskGraph(graph_id="independent_res_graph")
    t1 = Task(task_id="T1", goal="Task A", tool_name="mock.res_a", required_resources=["res_a"])
    t2 = Task(task_id="T2", goal="Task B", tool_name="mock.res_b", required_resources=["res_b"])

    graph.add_task(t1)
    graph.add_task(t2)

    g_res = scheduler.execute_graph(graph, timeout=5.0)

    assert g_res.is_success is True
    time_1 = g_res.get_result("T1").data["started_at"]
    time_2 = g_res.get_result("T2").data["started_at"]

    # Should start almost simultaneously (overlap)
    assert abs(time_1 - time_2) < 0.03
    scheduler.shutdown()


# ---------------------------------------------------------------------------
# 6. Dependency Correctness Beats Priority
# ---------------------------------------------------------------------------

def test_dependency_correctness_beats_priority():
    tool = TimedMockTool(name="mock.prio", duration=0.03)
    scheduler = create_test_scheduler([tool], max_workers=2)

    graph = TaskGraph()
    # A has LOW priority, but B depends on A and has CRITICAL priority
    tA = Task(task_id="A", goal="Step A", tool_name="mock.prio", priority=TaskPriority.LOW)
    tB = Task(task_id="B", goal="Step B", tool_name="mock.prio", priority=TaskPriority.CRITICAL)

    graph.add_task(tA)
    graph.add_task(tB)
    graph.add_dependency("B", "A")

    g_res = scheduler.execute_graph(graph, timeout=5.0)

    assert g_res.is_success is True
    time_A = g_res.get_result("A").data["started_at"]
    time_B = g_res.get_result("B").data["started_at"]
    assert time_A < time_B
    scheduler.shutdown()


# ---------------------------------------------------------------------------
# 7. Cancellation (Before and During Execution)
# ---------------------------------------------------------------------------

def test_cancellation_before_execution():
    tool = TimedMockTool(name="mock.timed", duration=0.05)
    scheduler = create_test_scheduler([tool])

    graph = TaskGraph()
    t1 = Task(task_id="T1", goal="Task 1", tool_name="mock.timed")
    t2 = Task(task_id="T2", goal="Task 2", tool_name="mock.timed")
    graph.add_task(t1)
    graph.add_task(t2)
    graph.add_dependency("T2", "T1")

    # Cancel T2 before T1 even completes
    scheduler.submit_graph(graph)
    scheduler.cancel_task("T2", reason="Cancelled by user before run")

    event = scheduler._graph_events[graph.graph_id]
    event.wait(timeout=2.0)

    res = scheduler._graph_results[graph.graph_id]
    assert "T1" in res.completed_tasks
    assert "T2" in res.cancelled_tasks
    scheduler.shutdown()


def test_cancellation_during_execution():
    tool = TimedMockTool(name="mock.long", duration=0.50)
    scheduler = create_test_scheduler([tool])

    task = Task(task_id="T_long", goal="Long task", tool_name="mock.long")
    scheduler.submit_task(task)

    time.sleep(0.05)
    scheduler.cancel_task("T_long", reason="User stopped task")

    graph_id = scheduler._task_to_graph["T_long"]
    scheduler._graph_events[graph_id].wait(timeout=2.0)

    res = scheduler._graph_results[graph_id]
    assert "T_long" in res.cancelled_tasks
    assert task.status == TaskStatus.CANCELLED
    scheduler.shutdown()


# ---------------------------------------------------------------------------
# 8. Timeouts and Resource Timeouts
# ---------------------------------------------------------------------------

def test_resource_acquisition_timeout():
    # Force resource contention
    rm = ResourceManager.get_instance()
    grant = rm.acquire(task_id="holder", resource_ids=["locked_res"], mode=LockMode.EXCLUSIVE)

    tool = TimedMockTool(name="mock.res_timeout", duration=0.05, required_resources=["locked_res"])
    scheduler = create_test_scheduler([tool])

    # Task has small timeout of 0.1s
    task = Task(task_id="T_timeout", goal="Contended task", tool_name="mock.res_timeout", required_resources=["locked_res"], timeout=0.1)
    res = scheduler.execute_task(task, timeout=2.0)

    assert res.success is False
    assert "Resource acquisition timed out" in res.message
    assert task.status == TaskStatus.TIMEOUT

    rm.release(grant)
    scheduler.shutdown()


# ---------------------------------------------------------------------------
# 9. Failure Propagation vs Failure Isolation
# ---------------------------------------------------------------------------

def test_failure_propagation_to_dependents():
    class FailingTool(BaseTool):
        def __init__(self):
            super().__init__(name="mock.fail", description="", input_schema=ToolSchema(name="mock.fail", description=""))
        def execute(self, params, context=None, cancellation_token=None):
            return ActionResult.execution_failure(action=self.name, error="Database crash")

    fail_tool = FailingTool()
    normal_tool = TimedMockTool(name="mock.ok", duration=0.02)
    scheduler = create_test_scheduler([fail_tool, normal_tool])

    graph = TaskGraph()
    tA = Task(task_id="A", goal="Fail step", tool_name="mock.fail")
    tB = Task(task_id="B", goal="Dependent step", tool_name="mock.ok")

    graph.add_task(tA)
    graph.add_task(tB)
    graph.add_dependency("B", "A")

    g_res = scheduler.execute_graph(graph, timeout=2.0)

    assert "A" in g_res.failed_tasks
    assert "B" in g_res.blocked_tasks
    assert "B" in g_res.failed_tasks
    assert "Database crash" in g_res.get_result("B").message
    scheduler.shutdown()


def test_failure_isolation_between_independent_tasks():
    class FailingTool(BaseTool):
        def __init__(self):
            super().__init__(name="mock.fail", description="", input_schema=ToolSchema(name="mock.fail", description=""))
        def execute(self, params, context=None, cancellation_token=None):
            return ActionResult.execution_failure(action=self.name, error="Independent failure")

    fail_tool = FailingTool()
    normal_tool = TimedMockTool(name="mock.ok", duration=0.03)
    scheduler = create_test_scheduler([fail_tool, normal_tool])

    graph = TaskGraph()
    tA = Task(task_id="A_fail", goal="Independent Fail", tool_name="mock.fail")
    tB = Task(task_id="B_ok", goal="Independent Success", tool_name="mock.ok")

    graph.add_task(tA)
    graph.add_task(tB)

    g_res = scheduler.execute_graph(graph, timeout=2.0)

    # A failed, but independent B still completed successfully
    assert "A_fail" in g_res.failed_tasks
    assert "B_ok" in g_res.completed_tasks
    assert g_res.get_result("B_ok").success is True
    scheduler.shutdown()


# ---------------------------------------------------------------------------
# 10. Retries with Backoff
# ---------------------------------------------------------------------------

def test_deterministic_retry_policy():
    flaky_tool = FlakyRetryableTool(fail_count=2)
    scheduler = create_test_scheduler([flaky_tool])

    task = Task(
        task_id="T_flaky",
        goal="Retry task",
        tool_name="mock.flaky",
        retry_policy={"max_retries": 3, "backoff_s": 0.02},
    )
    res = scheduler.execute_task(task, timeout=2.0)

    assert res.success is True
    assert "Succeeded on attempt 3" in res.message
    assert flaky_tool.attempts == 3
    scheduler.shutdown()


# ---------------------------------------------------------------------------
# 11. Confirmation-Required Task Suspension and Resumption
# ---------------------------------------------------------------------------

def test_confirmation_required_suspends_and_resumes():
    class SensitiveTool(BaseTool):
        def __init__(self):
            super().__init__(
                name="mock.sensitive",
                description="Sensitive tool",
                input_schema=ToolSchema(name="mock.sensitive", description=""),
                permission_level=PermissionLevel.CONFIRMATION_REQUIRED,
            )
        def execute(self, params, context=None, cancellation_token=None):
            return ActionResult.execution_success(action=self.name, message="Sensitive executed")

    tool = SensitiveTool()
    scheduler = create_test_scheduler([tool])

    task = Task(
        task_id="T_sens",
        goal="Send sensitive payload",
        tool_name="mock.sensitive",
        permission_level="CONFIRMATION_REQUIRED",
    )
    scheduler.submit_task(task)

    time.sleep(0.05)
    # Task should be waiting for confirmation
    assert task.status == TaskStatus.WAITING_FOR_CONFIRMATION

    # Confirm task
    assert scheduler.confirm_task("T_sens") is True

    graph_id = scheduler._task_to_graph["T_sens"]
    scheduler._graph_events[graph_id].wait(timeout=2.0)

    res = scheduler._graph_results[graph_id]
    assert "T_sens" in res.completed_tasks
    assert task.status == TaskStatus.COMPLETED
    scheduler.shutdown()


# ---------------------------------------------------------------------------
# 12. Observable System Events Emission
# ---------------------------------------------------------------------------

def test_scheduler_event_emission():
    emitted_events: List[SystemEvent] = []
    tool = TimedMockTool(name="mock.event_tool", duration=0.02, required_resources=["evt_res"])

    scheduler = create_test_scheduler(
        [tool],
        event_sink=lambda e: emitted_events.append(e),
    )

    task = Task(goal="Event task", tool_name="mock.event_tool", required_resources=["evt_res"])
    scheduler.execute_task(task, timeout=2.0)

    event_types = [e.event_type for e in emitted_events]
    assert SystemEventType.TASK_CREATED in event_types
    assert SystemEventType.TASK_READY in event_types
    assert SystemEventType.RESOURCE_WAIT in event_types
    assert SystemEventType.RESOURCE_ACQUIRED in event_types
    assert SystemEventType.TASK_STARTED in event_types
    assert SystemEventType.TOOL_CALL in event_types
    assert SystemEventType.TOOL_RESULT in event_types
    assert SystemEventType.TASK_COMPLETED in event_types
    assert SystemEventType.RESOURCE_RELEASED in event_types
    scheduler.shutdown()


# ---------------------------------------------------------------------------
# 13. Stage A1: Dependency Success Semantics
# ---------------------------------------------------------------------------

def test_dependency_success_semantics_completed_allows_dependent():
    """1. COMPLETED dependency -> dependent can execute."""
    tool = TimedMockTool(name="mock.dep_step", duration=0.02)
    scheduler = create_test_scheduler([tool])

    graph = TaskGraph(graph_id="dep_completed_graph")
    t1 = Task(task_id="T1", goal="Prereq", tool_name="mock.dep_step")
    t2 = Task(task_id="T2", goal="Dependent", tool_name="mock.dep_step")
    graph.add_task(t1)
    graph.add_task(t2)
    graph.add_dependency("T2", "T1")

    res = scheduler.execute_graph(graph, timeout=2.0)
    assert res.is_success is True
    assert "T1" in res.completed_tasks
    assert "T2" in res.completed_tasks
    assert t1.status == TaskStatus.COMPLETED
    assert t2.status == TaskStatus.COMPLETED
    scheduler.shutdown()


def test_dependency_success_semantics_failed_blocks_dependent():
    """2. FAILED dependency -> dependent cannot execute."""
    class FailingTool(BaseTool):
        def __init__(self):
            super().__init__(name="mock.fail_step", description="", input_schema=ToolSchema(name="mock.fail_step", description=""))
        def execute(self, params, context=None, cancellation_token=None):
            return ActionResult.execution_failure(action=self.name, error="Prerequisite failed")

    fail_tool = FailingTool()
    normal_tool = TimedMockTool(name="mock.dep_step", duration=0.02)
    scheduler = create_test_scheduler([fail_tool, normal_tool])

    graph = TaskGraph(graph_id="dep_failed_graph")
    t1 = Task(task_id="T1_fail", goal="Prereq Fail", tool_name="mock.fail_step")
    t2 = Task(task_id="T2_blocked", goal="Dependent", tool_name="mock.dep_step")
    graph.add_task(t1)
    graph.add_task(t2)
    graph.add_dependency("T2_blocked", "T1_fail")

    res = scheduler.execute_graph(graph, timeout=2.0)
    assert "T1_fail" in res.failed_tasks
    assert "T2_blocked" in res.blocked_tasks
    assert "T2_blocked" in res.failed_tasks
    assert t2.status == TaskStatus.FAILED
    assert "Prerequisite task 'T1_fail' failed" in res.get_result("T2_blocked").message
    scheduler.shutdown()


def test_dependency_success_semantics_cancelled_blocks_dependent():
    """3. CANCELLED dependency -> dependent cannot execute."""
    tool = TimedMockTool(name="mock.dep_step", duration=0.50)
    scheduler = create_test_scheduler([tool])

    graph = TaskGraph(graph_id="dep_cancelled_graph")
    t1 = Task(task_id="T1_cancel", goal="Prereq Long", tool_name="mock.dep_step")
    t2 = Task(task_id="T2_blocked", goal="Dependent", tool_name="mock.dep_step")
    graph.add_task(t1)
    graph.add_task(t2)
    graph.add_dependency("T2_blocked", "T1_cancel")

    scheduler.submit_graph(graph)
    time.sleep(0.04)
    scheduler.cancel_task("T1_cancel", reason="User cancelled prerequisite")

    event = scheduler._graph_events[graph.graph_id]
    event.wait(timeout=2.0)

    res = scheduler._graph_results[graph.graph_id]
    assert "T1_cancel" in res.cancelled_tasks
    assert "T2_blocked" in res.cancelled_tasks
    assert "T2_blocked" in res.blocked_tasks
    assert t1.status == TaskStatus.CANCELLED
    assert t2.status == TaskStatus.CANCELLED
    scheduler.shutdown()


def test_dependency_success_semantics_timeout_blocks_dependent():
    """4. TIMEOUT dependency -> dependent cannot execute."""
    tool = TimedMockTool(name="mock.dep_step", duration=0.30)
    scheduler = create_test_scheduler([tool])

    graph = TaskGraph(graph_id="dep_timeout_graph")
    # T1 has a tight timeout of 0.05s
    t1 = Task(task_id="T1_timeout", goal="Prereq Timeout", tool_name="mock.dep_step", timeout=0.05)
    t2 = Task(task_id="T2_blocked", goal="Dependent", tool_name="mock.dep_step")
    graph.add_task(t1)
    graph.add_task(t2)
    graph.add_dependency("T2_blocked", "T1_timeout")

    res = scheduler.execute_graph(graph, timeout=2.0)
    assert t1.status == TaskStatus.TIMEOUT
    assert "T1_timeout" in res.failed_tasks
    assert "T2_blocked" in res.blocked_tasks
    assert "T2_blocked" in res.failed_tasks
    assert t2.status == TaskStatus.FAILED
    scheduler.shutdown()


def test_dependency_success_semantics_rejected_skipped_blocks_dependent():
    """5. REJECTED / SKIPPED dependency cannot satisfy dependency."""
    graph = TaskGraph(graph_id="test_terminal_graph")
    t1 = Task(task_id="T1", goal="Prereq")
    t2 = Task(task_id="T2", goal="Dependent")
    graph.add_task(t1)
    graph.add_task(t2)
    graph.add_dependency("T2", "T1")

    # When T1 is REJECTED
    t1.status = TaskStatus.REJECTED
    assert t1.status != TaskStatus.COMPLETED
    ready = graph.get_ready_tasks()
    assert t2 not in ready

    # When T1 is SKIPPED
    t1.status = TaskStatus.SKIPPED
    assert t1.status != TaskStatus.COMPLETED
    ready = graph.get_ready_tasks()
    assert t2 not in ready

    # When T1 is TIMEOUT
    t1.status = TaskStatus.TIMEOUT
    assert t1.status != TaskStatus.COMPLETED
    ready = graph.get_ready_tasks()
    assert t2 not in ready

    # When T1 is FAILED
    t1.status = TaskStatus.FAILED
    ready = graph.get_ready_tasks()
    assert t2 not in ready

    # Only when T1 is COMPLETED
    t1.status = TaskStatus.COMPLETED
    ready = graph.get_ready_tasks()
    assert t2 in ready


# ---------------------------------------------------------------------------
# 14. Stage A2: Cooperative Timeout Semantics
# ---------------------------------------------------------------------------

def test_cooperative_tool_execution_timeout_and_resource_cleanup():
    """
    Verifies cooperative timeout:
    1. Tool execution timeout requests cooperative cancellation via token.
    2. Cooperative tool observes cancellation, exits cleanly without thread kill.
    3. Acquired resource locks are released in finally block.
    4. Task reaches TaskStatus.TIMEOUT.
    """
    rm = ResourceManager.get_instance()
    resource_id = "cooperative_test_res"

    tool = TimedMockTool(name="mock.timed_coop", duration=0.40, required_resources=[resource_id])
    scheduler = create_test_scheduler([tool])

    # Task timeout is 0.08s, tool takes 0.40s
    task = Task(
        task_id="T_coop_timeout",
        goal="Cooperative timeout task",
        tool_name="mock.timed_coop",
        required_resources=[resource_id],
        timeout=0.08,
    )

    t_start = time.time()
    res = scheduler.execute_task(task, timeout=2.0)
    elapsed = time.time() - t_start

    # Must complete shortly after 0.08s (not wait full 0.40s)
    assert elapsed < 0.30
    assert task.status == TaskStatus.TIMEOUT
    assert res.success is False

    # Invariant: Resource lock MUST be released in finally block
    grant = rm.acquire(task_id="verifier", resource_ids=[resource_id], mode=LockMode.EXCLUSIVE, timeout=0.1)
    assert grant is not None
    rm.release(grant)

    scheduler.shutdown()

