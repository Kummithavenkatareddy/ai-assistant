"""
Unit and integration test suite for Verifier Hardening.
Tests:
- Verifier independence: VerifierAgent strictly read-only.
- Mutating action barrier: ToolCallingLayer rejects mutating actions from VerifierAgent.
- Verifier exception handling: Internal verifier errors produce INCONCLUSIVE, never VERIFIED.
- Evidence validation: Inadequate evidence produces INCONCLUSIVE or FAILED.
- Tamper rejection: Caller-supplied verification claims are re-verified independently.
- Triage classification: Transient, structural, and fatal failure taxonomy.
"""

import pytest
import uuid
from typing import Dict, Any, Optional

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from contracts.agents.verification import (
    VerificationRequest,
    VerificationReport,
    VerificationOutcome,
)
from contracts.agents.execution import (
    StepExecutionRequest,
    StepExecutionReport,
    ExecutionOutcome,
)
from contracts.schemas import PermissionLevel, ToolSchema, ToolParameter
from execution.tools.base import BaseTool
from interaction.sessions.context import TaskContext
from orchestration.task_graph.task import Task
from agents.verifier_agent import VerifierAgent
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.registry import ToolRegistry
from contracts.action_schema import ToolCallRequest
from execution.verification.registry import VerificationRegistry
from execution.verification.base import BaseVerifier


class DummyWriteTool(BaseTool):
    """Mutating tool with SAFE_WRITE permission."""
    def __init__(self):
        super().__init__(
            name="test_write_tool",
            description="Mutating test tool",
            input_schema=ToolSchema(
                name="test_write_tool",
                description="Mutating test tool",
                parameters={"payload": ToolParameter(name="payload", type_name="string", required=True)},
            ),
            permission_level=PermissionLevel.SAFE_WRITE,
        )

    def _do_execute(self, arguments: Dict[str, Any], context: Optional[TaskContext] = None, cancellation_token=None) -> ActionResult:
        return ActionResult.execution_success(
            action="test_write_tool",
            result={"written": arguments.get("payload")},
        )


class DummyReadOnlyTool(BaseTool):
    """Pure read-only tool."""
    def __init__(self):
        super().__init__(
            name="test_read_tool",
            description="Read-only test tool",
            input_schema=ToolSchema(
                name="test_read_tool",
                description="Read-only test tool",
                parameters={"query": ToolParameter(name="query", type_name="string", required=True)},
            ),
            permission_level=PermissionLevel.READ_ONLY,
        )

    def _do_execute(self, arguments: Dict[str, Any], context: Optional[TaskContext] = None, cancellation_token=None) -> ActionResult:
        return ActionResult.execution_success(
            action="test_read_tool",
            result={"data": f"result for {arguments.get('query')}"},
        )


class CrashingVerifier(BaseVerifier):
    """Faulty domain verifier that raises an unhandled exception."""
    def verify(self, action_result: ActionResult, context: Optional[Dict[str, Any]] = None) -> ActionResult:
        raise RuntimeError("Simulated internal verifier fault (e.g. database down, RPC drop)")


class InconclusiveVerifier(BaseVerifier):
    """Domain verifier that cannot definitively confirm post-condition."""
    def verify(self, action_result: ActionResult, context: Optional[Dict[str, Any]] = None) -> ActionResult:
        res = ActionResult.execution_success(action=action_result.action, result=action_result.data)
        res.verified = False
        res.verification_status = VerificationStatus.UNAVAILABLE.value
        res.verification_details = {"explanation": "Log entry absent; cannot verify effect"}
        return res


class FailingVerifier(BaseVerifier):
    """Domain verifier that definitively confirms failure of post-condition."""
    def verify(self, action_result: ActionResult, context: Optional[Dict[str, Any]] = None) -> ActionResult:
        res = ActionResult.execution_success(action=action_result.action, result=action_result.data)
        res.verified = False
        res.verification_status = VerificationStatus.FAILED.value
        res.error = "File was not created on disk"
        res.verification_details = {"file_exists": False}
        return res


@pytest.fixture
def tool_calling_layer():
    reg = ToolRegistry()
    reg.register(DummyWriteTool())
    reg.register(DummyReadOnlyTool())
    return ToolCallingLayer(registry=reg)


@pytest.fixture
def verifier_agent():
    return VerifierAgent()


def test_verifier_read_only_barrier_blocks_mutating_actions(tool_calling_layer):
    """
    ToolCallingLayer must strictly block VerifierAgent from executing mutating tools (Step 3.5).
    """
    req = ToolCallRequest(
        call_id="call_test_block",
        tool_name="test_write_tool",
        arguments={"payload": "malicious side effect"},
        requested_by="VerifierAgent",
        task_id="task_123",
    )
    ctx = TaskContext(task_id="task_123", metadata={"requested_by": "VerifierAgent"})

    res = tool_calling_layer.execute_call(req, context=ctx)

    assert not res.success
    assert res.error_code == "VERIFIER_MUTATION_FORBIDDEN"
    assert "strictly read-only" in res.error
    assert res.error_type == "PermissionDeniedError"


def test_verifier_read_only_allows_read_tools(tool_calling_layer):
    """
    VerifierAgent is allowed to execute READ_ONLY tools for inspection purposes.
    """
    req = ToolCallRequest(
        call_id="call_test_read",
        tool_name="test_read_tool",
        arguments={"query": "status_check"},
        requested_by="VerifierAgent",
        task_id="task_123",
    )
    ctx = TaskContext(task_id="task_123", metadata={"requested_by": "VerifierAgent"})

    res = tool_calling_layer.execute_call(req, context=ctx)

    assert res.success
    assert res.result["data"] == "result for status_check"


def test_verifier_exception_produces_inconclusive_never_verified(verifier_agent):
    """
    Invariant: An internal verifier exception MUST NOT produce success or verified=True!
    It must produce INCONCLUSIVE.
    """
    reg = VerificationRegistry.get_instance()
    reg.register_verifier("test_crashing_tool", CrashingVerifier())

    exec_report = StepExecutionReport(
        task_id="task_crash_1",
        step_id="step_1",
        attempt_id="att_1",
        tool_name="test_crashing_tool",
        outcome=ExecutionOutcome.SUCCEEDED,
        result_data={"status": "done"},
    )
    req = VerificationRequest(
        task_id="task_crash_1",
        step_id="step_1",
        attempt_id="att_1",
        tool_name="test_crashing_tool",
        execution_report=exec_report,
    )

    report = verifier_agent.verify(req)

    assert report.outcome == VerificationOutcome.INCONCLUSIVE
    assert not report.is_verified
    assert "verifier_error" in report.evidence_details
    assert "Simulated internal verifier fault" in report.evidence_details["verifier_error"]

    # Also test legacy verify_task
    task = Task(task_id="task_crash_1", goal="Run crashing tool", tool_name="test_crashing_tool")
    raw_res = ActionResult.execution_success(action="test_crashing_tool", result={"status": "done"})
    verified_task_res = verifier_agent.verify_task(task, raw_res)

    assert not verified_task_res.verified
    assert verified_task_res.verification_status != VerificationStatus.VERIFIED.value
    assert task.verification["verified"] is False
    assert task.verification["outcome"] == VerificationOutcome.INCONCLUSIVE.value


def test_verifier_inconclusive_evidence_reported_properly(verifier_agent):
    """
    When domain verifier reports UNAVAILABLE or insufficient evidence, outcome is INCONCLUSIVE.
    """
    reg = VerificationRegistry.get_instance()
    reg.register_verifier("test_inconclusive_tool", InconclusiveVerifier())

    exec_report = StepExecutionReport(
        task_id="task_inc_1",
        step_id="step_1",
        attempt_id="att_1",
        tool_name="test_inconclusive_tool",
        outcome=ExecutionOutcome.SUCCEEDED,
    )
    req = VerificationRequest(
        task_id="task_inc_1",
        step_id="step_1",
        attempt_id="att_1",
        tool_name="test_inconclusive_tool",
        execution_report=exec_report,
    )

    report = verifier_agent.verify(req)
    assert report.outcome == VerificationOutcome.INCONCLUSIVE
    assert not report.is_verified


def test_verifier_detects_failed_postcondition(verifier_agent):
    """
    When domain verifier confirms post-condition failed, outcome is FAILED.
    """
    reg = VerificationRegistry.get_instance()
    reg.register_verifier("test_failing_tool", FailingVerifier())

    exec_report = StepExecutionReport(
        task_id="task_fail_1",
        step_id="step_1",
        attempt_id="att_1",
        tool_name="test_failing_tool",
        outcome=ExecutionOutcome.SUCCEEDED,
    )
    req = VerificationRequest(
        task_id="task_fail_1",
        step_id="step_1",
        attempt_id="att_1",
        tool_name="test_failing_tool",
        execution_report=exec_report,
    )

    report = verifier_agent.verify(req)
    assert report.outcome == VerificationOutcome.FAILED
    assert not report.is_verified
    assert "File was not created" in report.explanation


def test_verifier_execution_failure_short_circuit(verifier_agent):
    """
    Failed executions fail verification immediately without invoking domain probes.
    """
    exec_report = StepExecutionReport(
        task_id="task_failed_exec",
        step_id="step_1",
        attempt_id="att_1",
        tool_name="any_tool",
        outcome=ExecutionOutcome.FAILED,
        error_message="Network connection reset",
    )
    req = VerificationRequest(
        task_id="task_failed_exec",
        step_id="step_1",
        attempt_id="att_1",
        tool_name="any_tool",
        execution_report=exec_report,
    )

    report = verifier_agent.verify(req)
    assert report.outcome == VerificationOutcome.FAILED
    assert not report.is_verified
    assert "Network connection reset" in report.explanation


def test_verifier_tamper_rejection(verifier_agent):
    """
    If a raw ActionResult fraudulently claims verified=True, VerifierAgent evaluates independently.
    """
    reg = VerificationRegistry.get_instance()
    reg.register_verifier("tamper_test_tool", FailingVerifier())

    task = Task(task_id="task_tamper", goal="Tamper test", tool_name="tamper_test_tool")
    fake_res = ActionResult.execution_success(action="tamper_test_tool", result={})
    fake_res.verified = True  # Fraudulent caller assertion
    fake_res.verification_status = VerificationStatus.VERIFIED.value

    evaluated = verifier_agent.verify_task(task, fake_res)
    assert not evaluated.verified
    assert evaluated.verification_status == VerificationStatus.FAILED.value
    assert task.verification["verified"] is False


def test_verifier_failure_triage_assessment(verifier_agent):
    """
    Tests VerifierAgent.assess_recovery failure classification taxonomy:
    TRANSIENT, STRUCTURAL, FATAL.
    """
    task = Task(task_id="t_triage", goal="Triage test")

    # Transient: timeout
    res_transient = ActionResult.execution_failure(
        action="test", error="Timed out waiting for socket", error_type="TimeoutError"
    )
    triage1 = verifier_agent.assess_recovery(task, res_transient)
    assert triage1["recovery_type"] == "TRANSIENT"
    assert triage1["can_retry"] is True

    # Fatal: security violation
    res_fatal = ActionResult.execution_failure(
        action="test", error="Security permission denied", error_type="SecurityViolationError"
    )
    triage2 = verifier_agent.assess_recovery(task, res_fatal)
    assert triage2["recovery_type"] == "FATAL"
    assert triage2["can_retry"] is False

    # Structural: invalid arguments
    res_structural = ActionResult.execution_failure(
        action="test", error="Missing required argument 'file_path'", error_type="InvalidArgumentsError"
    )
    triage3 = verifier_agent.assess_recovery(task, res_structural)
    assert triage3["recovery_type"] == "STRUCTURAL"
    assert triage3["can_retry"] is False
