"""
Unit and integration test suite for Orchestrator Verification Gate and Lifecycle Enforcement.
Tests:
- Verification gating: State-mutating tasks cannot transition to COMPLETED without independent verification.
- Successful execution + failed verification: Task transitions to FAILED (error_type="VerificationFailedError").
- Inconclusive verification handling: Task transitions to FAILED (error_type="InconclusiveVerificationError").
- OUTCOME_UNKNOWN non-replay: When outcome is unknown, scheduler does not blindly retry; attempts read-only verification.
- Read-only tools complete directly without mandatory verification.
- Dependency failure propagation when verification fails.
- Complete event stream lifecycle auditing.
"""

import pytest
import time
from typing import Dict, Any, Optional, List

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from contracts.agents.verification import VerificationOutcome
from contracts.schemas import PermissionLevel, ToolSchema, ToolParameter
from contracts.tool import BaseTool
from core.session.context import TaskContext
from core.task_graph.task import Task
from core.task_graph.task_graph import TaskGraph
from core.task_graph.states import TaskStatus
from core.system_events.event import SystemEvent
from core.system_events.event_types import SystemEventType
from core.scheduler.scheduler import DeterministicScheduler
from core.scheduler.models import ScheduleRequest
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.registry import ToolRegistry
from execution.verification.registry import VerificationRegistry
from execution.verification.base import BaseVerifier


class MutatingGateTool(BaseTool):
    """Mutating tool with SAFE_WRITE permission."""
    def __init__(self, name: str = "mutating_gate_tool"):
        super().__init__(
            name=name,
            description="Mutating tool for verification gate testing",
            input_schema=ToolSchema(
                name=name,
                description="Mutating tool",
                parameters={"target": ToolParameter(name="target", type_name="string", required=True)},
            ),
            permission_level=PermissionLevel.SAFE_WRITE,
        )

    def _do_execute(self, arguments: Dict[str, Any], context: Optional[TaskContext] = None, cancellation_token=None) -> ActionResult:
        return ActionResult.execution_success(
            action=self.name,
            result={"target": arguments.get("target"), "status": "executed"},
        )


class ReadOnlyGateTool(BaseTool):
    """Pure read-only tool."""
    def __init__(self, name: str = "readonly_gate_tool"):
        super().__init__(
            name=name,
            description="Read-only tool",
            input_schema=ToolSchema(
                name=name,
                description="Read-only query tool",
                parameters={"query": ToolParameter(name="query", type_name="string", required=True)},
            ),
            permission_level=PermissionLevel.READ_ONLY,
        )

    def _do_execute(self, arguments: Dict[str, Any], context: Optional[TaskContext] = None, cancellation_token=None) -> ActionResult:
        return ActionResult.execution_success(
            action=self.name,
            result={"query": arguments.get("query"), "status": "found"},
        )


class UncertainSideEffectTool(BaseTool):
    """Tool that yields OUTCOME_UNKNOWN (e.g. socket timeout after network send)."""
    def __init__(self, name: str = "uncertain_tool"):
        super().__init__(
            name=name,
            description="Tool yielding OUTCOME_UNKNOWN",
            input_schema=ToolSchema(
                name=name,
                description="Uncertain tool",
                parameters={},
            ),
            permission_level=PermissionLevel.SAFE_WRITE,
        )
        self.call_count = 0

    def _do_execute(self, arguments: Dict[str, Any], context: Optional[TaskContext] = None, cancellation_token=None) -> ActionResult:
        self.call_count += 1
        res = ActionResult.execution_failure(
            action=self.name,
            error="Connection dropped while waiting for ACK; external outcome unknown",
            error_type="TimeoutError",
        )
        res["execution_status"] = ExecutionStatus.OUTCOME_UNKNOWN.value
        res["is_outcome_unknown"] = True
        return res


class SuccessVerifier(BaseVerifier):
    def verify(self, action_result: ActionResult, context: Optional[Dict[str, Any]] = None) -> ActionResult:
        res = ActionResult.execution_success(action=action_result.action, result=action_result.data)
        res.verified = True
        res.verification_status = VerificationStatus.VERIFIED.value
        res.verification_details = {"confirmed_state": "VERIFIED"}
        return res


class FailureVerifier(BaseVerifier):
    def verify(self, action_result: ActionResult, context: Optional[Dict[str, Any]] = None) -> ActionResult:
        res = ActionResult.execution_success(action=action_result.action, result=action_result.data)
        res.verified = False
        res.verification_status = VerificationStatus.FAILED.value
        res.error = "Post-condition check confirmed expected change did not happen"
        return res


class InconclusiveVerifier(BaseVerifier):
    def verify(self, action_result: ActionResult, context: Optional[Dict[str, Any]] = None) -> ActionResult:
        res = ActionResult.execution_success(action=action_result.action, result=action_result.data)
        res.verified = False
        res.verification_status = VerificationStatus.UNAVAILABLE.value
        res.error = "Telemetry unavailable to confirm state"
        return res


@pytest.fixture
def test_setup():
    captured_events: List[SystemEvent] = []
    def event_sink(evt: SystemEvent):
        captured_events.append(evt)

    reg = ToolRegistry()
    mut_tool = MutatingGateTool("gate_write_tool")
    read_tool = ReadOnlyGateTool("gate_read_tool")
    unc_tool = UncertainSideEffectTool("gate_uncertain_tool")
    reg.register(mut_tool)
    reg.register(read_tool)
    reg.register(unc_tool)

    calling_layer = ToolCallingLayer(registry=reg)
    scheduler = DeterministicScheduler(tool_calling_layer=calling_layer, event_sink=event_sink)

    return scheduler, unc_tool, captured_events


def test_state_mutating_task_verified_completes_successfully(test_setup):
    """
    State-mutating task transitions EXECUTING -> VERIFYING -> COMPLETED when verifier confirms.
    """
    scheduler, _, events = test_setup
    v_reg = VerificationRegistry.get_instance()
    v_reg.register_verifier("gate_write_tool", SuccessVerifier())

    graph = TaskGraph(graph_id="g_success")
    task = Task(
        task_id="t_success_mut",
        goal="Perform mutating write",
        tool_name="gate_write_tool",
        tool_arguments={"target": "config.json"},
    )
    graph.add_task(task)

    res = scheduler.execute_graph(graph, timeout=5.0)

    assert res.status == "COMPLETED"
    assert task.status == TaskStatus.COMPLETED
    assert task.result.verified is True
    assert task.result.verification_status == VerificationStatus.VERIFIED.value

    # Verify event sequence
    event_types = [e.event_type for e in events]
    assert SystemEventType.STEP_EXECUTION_REQUESTED in event_types
    assert SystemEventType.STEP_EXECUTION_STARTED in event_types
    assert SystemEventType.STEP_EXECUTION_COMPLETED in event_types
    assert SystemEventType.STEP_VERIFICATION_STARTED in event_types
    assert SystemEventType.STEP_VERIFICATION_COMPLETED in event_types
    assert SystemEventType.TASK_COMPLETED in event_types


def test_successful_execution_with_failed_verification_fails_task(test_setup):
    """
    When tool execution succeeds but independent verification fails, task must transition
    to TaskStatus.FAILED with VerificationFailedError (never COMPLETED).
    """
    scheduler, _, events = test_setup
    v_reg = VerificationRegistry.get_instance()
    v_reg.register_verifier("gate_write_tool", FailureVerifier())

    graph = TaskGraph(graph_id="g_fail_ver")
    task = Task(
        task_id="t_fail_ver",
        goal="Perform mutating write that fails verification",
        tool_name="gate_write_tool",
        tool_arguments={"target": "config.json"},
    )
    graph.add_task(task)

    res = scheduler.execute_graph(graph, timeout=5.0)

    assert res.status == "FAILED"
    assert task.status == TaskStatus.FAILED
    assert task.error_type == "VerificationFailedError"
    assert "Verification failed" in task.error
    assert task.result.verified is False

    event_types = [e.event_type for e in events]
    assert SystemEventType.STEP_EXECUTION_COMPLETED in event_types
    assert SystemEventType.STEP_VERIFICATION_STARTED in event_types
    assert SystemEventType.STEP_VERIFICATION_FAILED in event_types
    assert SystemEventType.TASK_FAILED in event_types
    assert SystemEventType.TASK_COMPLETED not in event_types


def test_inconclusive_verification_fails_task(test_setup):
    """
    When independent verification is inconclusive, task transitions to FAILED
    with InconclusiveVerificationError.
    """
    scheduler, _, events = test_setup
    v_reg = VerificationRegistry.get_instance()
    v_reg.register_verifier("gate_write_tool", InconclusiveVerifier())

    graph = TaskGraph(graph_id="g_inconclusive")
    task = Task(
        task_id="t_inc_ver",
        goal="Perform mutating write with inconclusive telemetry",
        tool_name="gate_write_tool",
        tool_arguments={"target": "config.json"},
    )
    graph.add_task(task)

    res = scheduler.execute_graph(graph, timeout=5.0)

    assert res.status == "FAILED"
    assert task.status == TaskStatus.FAILED
    assert task.error_type == "InconclusiveVerificationError"
    assert "Verification inconclusive" in task.error

    event_types = [e.event_type for e in events]
    assert SystemEventType.STEP_VERIFICATION_INCONCLUSIVE in event_types
    assert SystemEventType.TASK_FAILED in event_types


def test_outcome_unknown_never_blind_retried(test_setup):
    """
    When execution yields OUTCOME_UNKNOWN, retry policy is aborted immediately (no blind retry).
    The system attempts read-only verification. If inconclusive, routes to recovery / failure.
    """
    scheduler, unc_tool, events = test_setup
    v_reg = VerificationRegistry.get_instance()
    v_reg.register_verifier("gate_uncertain_tool", InconclusiveVerifier())

    graph = TaskGraph(graph_id="g_uncertain")
    task = Task(
        task_id="t_unc_ver",
        goal="Perform action with uncertain outcome",
        tool_name="gate_uncertain_tool",
        tool_arguments={},
        retry_policy={"max_retries": 3, "backoff_s": 0.05},
    )
    graph.add_task(task)

    res = scheduler.execute_graph(graph, timeout=5.0)

    # Must only be invoked once — never blindly retried!
    assert unc_tool.call_count == 1
    assert res.status == "FAILED"
    assert task.status == TaskStatus.FAILED
    assert task.error_type == "OutcomeUnknownError"

    event_types = [e.event_type for e in events]
    assert SystemEventType.STEP_OUTCOME_UNKNOWN in event_types
    assert SystemEventType.STEP_VERIFICATION_INCONCLUSIVE in event_types
    assert SystemEventType.TASK_RECOVERY_REQUIRED in event_types


def test_outcome_unknown_recovered_by_read_only_verification(test_setup):
    """
    When execution yields OUTCOME_UNKNOWN but subsequent read-only probe confirms completion,
    the task transitions to COMPLETED without replay.
    """
    scheduler, unc_tool, events = test_setup
    v_reg = VerificationRegistry.get_instance()
    v_reg.register_verifier("gate_uncertain_tool", SuccessVerifier())

    graph = TaskGraph(graph_id="g_uncertain_recovered")
    task = Task(
        task_id="t_unc_rec",
        goal="Perform action with uncertain outcome that succeeded",
        tool_name="gate_uncertain_tool",
        tool_arguments={},
        retry_policy={"max_retries": 3, "backoff_s": 0.05},
    )
    graph.add_task(task)

    res = scheduler.execute_graph(graph, timeout=5.0)

    assert unc_tool.call_count == 1
    assert res.status == "COMPLETED"
    assert task.status == TaskStatus.COMPLETED
    assert task.result.verified is True

    event_types = [e.event_type for e in events]
    assert SystemEventType.STEP_OUTCOME_UNKNOWN in event_types
    assert SystemEventType.STEP_VERIFICATION_COMPLETED in event_types
    assert SystemEventType.TASK_COMPLETED in event_types


def test_read_only_tool_completes_without_mandatory_verification(test_setup):
    """
    Pure READ_ONLY tools do not require verification step and transition directly to COMPLETED.
    """
    scheduler, _, events = test_setup

    graph = TaskGraph(graph_id="g_readonly")
    task = Task(
        task_id="t_read",
        goal="Perform query",
        tool_name="gate_read_tool",
        tool_arguments={"query": "version"},
    )
    graph.add_task(task)

    res = scheduler.execute_graph(graph, timeout=5.0)

    assert res.status == "COMPLETED"
    assert task.status == TaskStatus.COMPLETED

    event_types = [e.event_type for e in events]
    assert SystemEventType.STEP_EXECUTION_COMPLETED in event_types
    assert SystemEventType.STEP_VERIFICATION_STARTED not in event_types
    assert SystemEventType.TASK_COMPLETED in event_types


def test_verification_failure_propagates_to_downstream_dependents(test_setup):
    """
    When a prerequisite task fails verification, downstream tasks must not execute
    and must be marked blocked/FAILED with DependencyFailedError.
    """
    scheduler, _, _ = test_setup
    v_reg = VerificationRegistry.get_instance()
    v_reg.register_verifier("gate_write_tool", FailureVerifier())

    graph = TaskGraph(graph_id="g_dag_propagate")
    task1 = Task(
        task_id="t1_prereq",
        goal="Step 1: Write file",
        tool_name="gate_write_tool",
        tool_arguments={"target": "file1.txt"},
    )
    task2 = Task(
        task_id="t2_dependent",
        goal="Step 2: Read written file",
        tool_name="gate_read_tool",
        tool_arguments={"query": "file1.txt"},
    )
    graph.add_task(task1)
    graph.add_task(task2)
    graph.add_dependency(dependent_id="t2_dependent", prerequisite_id="t1_prereq")

    res = scheduler.execute_graph(graph, timeout=5.0)

    assert res.status == "FAILED"
    assert task1.status == TaskStatus.FAILED
    assert task1.error_type == "VerificationFailedError"
    assert task2.status == TaskStatus.FAILED
    assert task2.error_type == "DependencyFailedError"
    assert "Prerequisite task 't1_prereq' failed" in task2.error
