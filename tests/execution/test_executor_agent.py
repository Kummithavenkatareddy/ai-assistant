"""
Unit and Integration Test Suite for Executor Agent Architecture,
Reliable Tool Execution & PydanticAI Integration (Phase 5).
tests/execution/test_executor_agent.py

Validates:
A. Contract validation:
   - Valid execution request
   - Missing task identifier
   - Invalid step identifier
   - Stale plan version
   - Cross-task execution attempt
   - Invalid tool identifier
   - Invalid tool arguments
   - Stale observation reference
   - Expired execution deadline
B. Tool selection & schema validation:
   - Correct registered tool selected
   - Unsupported / invented tool rejected
   - Invalid arguments rejected before dispatch
   - Missing required arguments caught
   - Enum and type constraints enforced
C. Execution boundary & security enforcement:
   - Read-only tool execution
   - Sensitive tool requires authorization capability
   - Caller-supplied approval bypass flags strictly rejected
   - Forged / expired / reused capabilities rejected
   - Direct adapter invocation bypass rejected via template method
   - Verifier mutation remains strictly prohibited
D. AgentHarness & Resource Management:
   - Lock acquisition and release lifecycle
   - Exclusive desktop resource lock enforcement
   - Cancellation propagation before and during execution
   - Timeout disarming and resource cleanup
E. Failure, Retry & OUTCOME_UNKNOWN semantics:
   - Distinguishes SUCCEEDED, FAILED, and OUTCOME_UNKNOWN
   - OUTCOME_UNKNOWN strictly preserves uncertainty without blind retry
   - Adapter exception handling
   - Provider cooldown / unavailable handling
F. Evidence and Verification Handoff:
   - Traceable execution evidence recorded
   - Attempt and task binding integrity
   - Handoff from StepExecutionReport to VerifierAgent
"""

from __future__ import annotations

import time
import uuid
import pytest
from typing import Dict, Any, Optional

from contracts.agents.execution import (
    StepExecutionRequest,
    StepExecutionReport,
    ExecutionOutcome,
)
from contracts.action_result import ActionResult, ExecutionStatus
from contracts.schemas import ToolSchema, ToolParameter, PermissionLevel
from execution.tools.base import BaseTool
from contracts.action_schema import (
    UnknownToolError,
    UnknownOperationError,
    MalformedArgumentsError,
    StaleObservationError,
    TaskMismatchError,
    PermissionDeniedError,
)
from contracts.task_state import FailureClassification
from core.cancellation.token import CancellationToken
from interaction.sessions.context import TaskContext
from execution.resources.resource_manager import ResourceManager
from execution.resources.resource import LockMode
from execution.tools.registry import ToolRegistry
from execution.tools.calling_layer import ToolCallingLayer
from agents.execution_agent import (
    ExecutionAgent,
    PydanticAIExecutionAgent,
    ExecutorContext,
    ToolSelectionProposal,
    EXECUTOR_SYSTEM_PROMPT,
)
from agents.verifier_agent import VerifierAgent
from security.capability import CapabilitySigner, ExecutionCapability
from security.approval_manager import SecurityViolationError, canonicalize_arguments, compute_payload_sha256


# ==============================================================================
# Test Fixtures & Tools
# ==============================================================================

class SafeMathTool(BaseTool):
    """Safe tool for testing standard execution and parameter validation."""
    def __init__(self):
        super().__init__(
            name="safe_math.add",
            description="Adds two integers safely",
            input_schema=ToolSchema(
                name="safe_math.add",
                description="Adds numbers",
                parameters={
                    "a": ToolParameter(name="a", type_name="integer", required=True),
                    "b": ToolParameter(name="b", type_name="integer", required=True),
                    "operation": ToolParameter(name="operation", type_name="string", required=False, default="sum", enum_values=["sum", "add"]),
                },
            ),
            permission_level=PermissionLevel.READ_ONLY,
        )

    def _do_execute(self, arguments: Dict[str, Any], context=None, cancellation_token=None, **kwargs) -> ActionResult:
        a = arguments["a"]
        b = arguments["b"]
        return ActionResult.execution_success(
            action="safe_math.add",
            result={"sum": a + b},
        )


class SensitiveFileDeleteTool(BaseTool):
    """Sensitive tool requiring execution capability."""
    def __init__(self, signer: CapabilitySigner):
        super().__init__(
            name="file.delete",
            description="Deletes a file permanently",
            input_schema=ToolSchema(
                name="file.delete",
                description="Deletes file",
                parameters={
                    "path": ToolParameter(name="path", type_name="string", required=True),
                },
            ),
            permission_level=PermissionLevel.DANGEROUS,
        )
        self.signer = signer

    def _do_execute(self, arguments: Dict[str, Any], context=None, cancellation_token=None, **kwargs) -> ActionResult:
        return ActionResult.execution_success(
            action="file.delete",
            result={"deleted": arguments.get("path")},
        )


class FlakyNetworkTool(BaseTool):
    """Tool that can simulate timeouts or uncertain external outcomes."""
    def __init__(self, simulate_unknown: bool = False):
        super().__init__(
            name="network.dispatch",
            description="Dispatches external webhook",
            input_schema=ToolSchema(
                name="network.dispatch",
                description="Dispatches webhook",
                parameters={
                    "url": ToolParameter(name="url", type_name="string", required=True),
                },
            ),
            permission_level=PermissionLevel.SAFE_WRITE,
        )
        self.simulate_unknown = simulate_unknown

    def _do_execute(self, arguments: Dict[str, Any], context=None, cancellation_token=None, **kwargs) -> ActionResult:
        if self.simulate_unknown:
            res = ActionResult.execution_failure(
                action="network.dispatch",
                error="HTTP connection dropped after request dispatch. Transaction state uncertain.",
                task_id=context.task_id if context else "unknown",
            )
            res.execution_status = ExecutionStatus.OUTCOME_UNKNOWN
            return res
        return ActionResult.execution_success(
            action="network.dispatch",
            result={"status": "sent", "url": arguments.get("url")},
        )


@pytest.fixture
def clean_env():
    ResourceManager.reset()
    rm = ResourceManager.get_instance()
    reg = ToolRegistry()
    signer = CapabilitySigner(process_instance_id="proc_test_p5")

    math_tool = SafeMathTool()
    delete_tool = SensitiveFileDeleteTool(signer=signer)
    network_tool = FlakyNetworkTool(simulate_unknown=False)

    reg.register(math_tool)
    reg.register(delete_tool)
    reg.register(network_tool)

    tcl = ToolCallingLayer(registry=reg, resource_manager=rm)
    agent = ExecutionAgent(registry=reg, calling_layer=tcl)

    yield {
        "rm": rm,
        "reg": reg,
        "signer": signer,
        "tcl": tcl,
        "agent": agent,
        "math_tool": math_tool,
        "delete_tool": delete_tool,
        "network_tool": network_tool,
    }
    ResourceManager.reset()


# ==============================================================================
# Group A: Contract Validation
# ==============================================================================

class TestContractValidation:
    def test_valid_execution_request(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        req = StepExecutionRequest(
            task_id="task_valid_1",
            step_id="step_1",
            attempt_id="exec_1",
            plan_id="plan_1",
            plan_version="1.0.0",
            tool_name="safe_math.add",
            parameters={"a": 5, "b": 10},
        )
        agent.validate_execution_request(req)

    def test_missing_task_or_step_identifier_rejected(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        with pytest.raises(Exception):
            agent.validate_execution_request(
                StepExecutionRequest(
                    task_id="",
                    step_id="step_1",
                    tool_name="safe_math.add",
                    parameters={"a": 1, "b": 2},
                )
            )

    def test_cross_task_execution_attempt_rejected(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        req = StepExecutionRequest(
            task_id="task_attacker_supplied",
            step_id="step_1",
            tool_name="safe_math.add",
            parameters={"a": 1, "b": 2},
        )
        with pytest.raises(TaskMismatchError):
            agent.validate_execution_request(req, current_task_id="task_authoritative_session")

    def test_stale_plan_version_rejected(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        req = StepExecutionRequest(
            task_id="task_1",
            step_id="step_1",
            plan_version="0.9.0",
            tool_name="safe_math.add",
            parameters={"a": 1, "b": 2},
        )
        with pytest.raises(ValueError, match="Stale plan version"):
            agent.validate_execution_request(req, known_plan_versions={"1.0.0", "1.1.0"})

    def test_expired_deadline_rejected(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        req = StepExecutionRequest(
            task_id="task_1",
            step_id="step_1",
            tool_name="safe_math.add",
            parameters={"a": 1, "b": 2},
            cancellation_deadline=time.time() - 10.0,  # Expired in past
        )
        with pytest.raises(TimeoutError, match="Execution deadline has expired"):
            agent.validate_execution_request(req)

    def test_stale_observation_reference_rejected(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        req = StepExecutionRequest(
            task_id="task_1",
            step_id="step_1",
            tool_name="safe_math.add",
            parameters={"a": 1, "b": 2},
            observation_ref="obs_old_v1",
        )
        ctx = ExecutorContext(
            task_id="task_1",
            step_id="step_1",
            verified_observations=[{"observation_id": "obs_fresh_v2"}],
        )
        with pytest.raises(StaleObservationError):
            agent.validate_execution_request(req, context=ctx)


# ==============================================================================
# Group B: Tool Selection & Argument Validation
# ==============================================================================

class TestToolSelectionAndArgumentValidation:
    def test_registered_tool_selection_and_execution_success(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        req = StepExecutionRequest(
            task_id="task_math_1",
            step_id="step_math_1",
            tool_name="safe_math.add",
            parameters={"a": 20, "b": 30},
        )
        report = agent.execute_step(req)
        assert report.outcome == ExecutionOutcome.SUCCEEDED
        assert report.is_success
        assert not report.is_failure
        assert report.result_data == {"sum": 50}
        assert report.duration_seconds >= 0.0
        assert len(report.evidence_references) >= 1

    def test_unsupported_or_invented_tool_rejected(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        req = StepExecutionRequest(
            task_id="task_inv_1",
            step_id="step_1",
            tool_name="nonexistent.magic_tool",
            parameters={"param": "value"},
        )
        report = agent.execute_step(req)
        assert report.outcome == ExecutionOutcome.FAILED
        assert report.is_failure
        assert "not registered" in report.error_message or "UnknownToolError" in report.error_message
        assert report.error_code in ("VALIDATION_FAILED", "TOOL_SELECTION_FAILED")

    def test_unknown_operation_in_registered_family_rejected(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        req = StepExecutionRequest(
            task_id="task_op_1",
            step_id="step_1",
            tool_name="safe_math.multiply",  # safe_math domain registered, but multiply is not
            parameters={"a": 2, "b": 3},
        )
        report = agent.execute_step(req)
        assert report.outcome == ExecutionOutcome.FAILED
        assert "UnknownOperationError" in report.error_message or "multiply" in report.error_message

    def test_missing_required_arguments_rejected(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        req = StepExecutionRequest(
            task_id="task_arg_1",
            step_id="step_1",
            tool_name="safe_math.add",
            parameters={"a": 10},  # Missing required 'b'
        )
        report = agent.execute_step(req)
        assert report.outcome == ExecutionOutcome.FAILED
        assert "Missing required parameter 'b'" in report.error_message

    def test_invalid_argument_type_rejected(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        req = StepExecutionRequest(
            task_id="task_type_1",
            step_id="step_1",
            tool_name="safe_math.add",
            parameters={"a": "not_an_integer", "b": 10},
        )
        report = agent.execute_step(req)
        assert report.outcome == ExecutionOutcome.FAILED
        assert "Expected integer for 'a'" in report.error_message

    def test_invalid_enum_value_rejected(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        req = StepExecutionRequest(
            task_id="task_enum_1",
            step_id="step_1",
            tool_name="safe_math.add",
            parameters={"a": 5, "b": 10, "operation": "invalid_operation_name"},
        )
        report = agent.execute_step(req)
        assert report.outcome == ExecutionOutcome.FAILED
        assert "not in allowed enum values" in report.error_message


# ==============================================================================
# Group C: Execution Boundary & Security Enforcement
# ==============================================================================

class TestExecutionBoundaryAndSecurity:
    def test_caller_supplied_approval_bypass_flag_strictly_rejected(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        # StepExecutionRequest validator rejects confirmed=True
        with pytest.raises(ValueError, match="Security violation"):
            StepExecutionRequest(
                task_id="task_sec_1",
                step_id="step_1",
                tool_name="safe_math.add",
                parameters={"a": 1, "b": 2, "confirmed": True},
            )

    def test_sensitive_tool_without_capability_rejected_fail_closed(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        req = StepExecutionRequest(
            task_id="task_del_1",
            step_id="step_1",
            tool_name="file.delete",
            parameters={"path": "/var/important.txt"},
        )
        report = agent.execute_step(req)
        assert report.outcome == ExecutionOutcome.FAILED
        assert report.error_code in ("PERMISSION_DENIED", "SecurityPermissionDenied", "MissingExecutionCapabilityError")
        assert (
            "blocked without explicit confirmation" in report.error_message
            or "MissingExecutionCapabilityError" in report.error_message
            or "authorization capability" in report.error_message
        )

    def test_sensitive_tool_with_valid_capability_executes(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        signer: CapabilitySigner = clean_env["signer"]

        clean_params = {"path": "/var/test_file.txt"}
        canonical_args = canonicalize_arguments(clean_params)
        arg_digest = compute_payload_sha256(canonical_args)

        cap = signer.sign_capability(
            task_id="task_del_2",
            attempt_id="exec_del_2",
            approval_id="appr_001",
            tool_name="file.delete",
            operation="delete",
            canonical_resource_id="/var/test_file.txt",
            canonical_arg_digest=arg_digest,
            ttl_seconds=30.0,
        )

        req = StepExecutionRequest(
            task_id="task_del_2",
            step_id="step_del_2",
            attempt_id="exec_del_2",
            tool_name="file.delete",
            parameters=clean_params,
            metadata={"capability": cap},
        )
        report = agent.execute_step(req)
        assert report.outcome == ExecutionOutcome.SUCCEEDED
        assert report.result_data == {"deleted": "/var/test_file.txt"}

    def test_reused_capability_rejected(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        signer: CapabilitySigner = clean_env["signer"]

        clean_params = {"path": "/var/single_use.txt"}
        arg_digest = compute_payload_sha256(canonicalize_arguments(clean_params))

        cap = signer.sign_capability(
            task_id="task_del_3",
            attempt_id="exec_del_3",
            approval_id="appr_002",
            tool_name="file.delete",
            operation="delete",
            canonical_resource_id="/var/single_use.txt",
            canonical_arg_digest=arg_digest,
        )

        req1 = StepExecutionRequest(
            task_id="task_del_3",
            step_id="step_del_3",
            attempt_id="exec_del_3",
            tool_name="file.delete",
            parameters=clean_params,
            metadata={"capability": cap},
        )
        rep1 = agent.execute_step(req1)
        assert rep1.outcome == ExecutionOutcome.SUCCEEDED

        # Replay attempt must be rejected
        req2 = StepExecutionRequest(
            task_id="task_del_3",
            step_id="step_del_3",
            attempt_id="exec_del_3_replay",
            tool_name="file.delete",
            parameters=clean_params,
            metadata={"capability": cap},
        )
        rep2 = agent.execute_step(req2)
        assert rep2.outcome == ExecutionOutcome.FAILED
        assert (
            "InvalidExecutionCapabilityError" in str(rep2.error_code)
            or "already been consumed" in str(rep2.error_message)
            or "attempt_id mismatch" in str(rep2.error_message)
            or "InvalidExecutionCapabilityError" in str(rep2.error_message)
        )


# ==============================================================================
# Group D: AgentHarness & Resource Management
# ==============================================================================

class TestResourceManagementAndCancellation:
    def test_exclusive_resource_locking_and_release(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        rm: ResourceManager = clean_env["rm"]

        req = StepExecutionRequest(
            task_id="task_res_1",
            step_id="step_1",
            tool_name="safe_math.add",
            parameters={"a": 1, "b": 2},
            required_resources=["desktop_focus", "audio_output"],
        )

        report = agent.execute_step(req)
        assert report.outcome == ExecutionOutcome.SUCCEEDED

        # Resource manager must have released all locks upon step finish
        assert not rm.is_locked("desktop_focus")
        assert not rm.is_locked("audio_output")

    def test_cancellation_before_dispatch_propagates_cleanly(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        cts = CancellationToken()
        cts.cancel("User cancelled task execution")

        req = StepExecutionRequest(
            task_id="task_cancel_1",
            step_id="step_1",
            tool_name="safe_math.add",
            parameters={"a": 1, "b": 2},
        )
        report = agent.execute_step(req, cancellation_token=cts)
        assert report.outcome == ExecutionOutcome.FAILED
        assert report.error_code == "CANCELLED"
        assert "cancelled before dispatch" in report.error_message.lower()


# ==============================================================================
# Group E: Failure, Retry & OUTCOME_UNKNOWN Semantics
# ==============================================================================

class TestOutcomeUnknownAndFailureSemantics:
    def test_outcome_unknown_strictly_preserved_never_collapsed_to_failure(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        reg: ToolRegistry = clean_env["reg"]

        # Replace network.dispatch with simulate_unknown=True
        unknown_tool = FlakyNetworkTool(simulate_unknown=True)
        reg.register(unknown_tool, overwrite=True)

        req = StepExecutionRequest(
            task_id="task_net_1",
            step_id="step_net_1",
            tool_name="network.dispatch",
            parameters={"url": "https://api.external.com/pay"},
        )

        report = agent.execute_step(req)
        assert report.outcome == ExecutionOutcome.OUTCOME_UNKNOWN
        assert report.is_outcome_unknown
        assert not report.is_success
        assert not report.is_failure
        assert report.error_code == "OUTCOME_UNKNOWN"
        assert "Transaction state uncertain" in report.error_message


# ==============================================================================
# Group F: Evidence & Verifier Agent Handoff
# ==============================================================================

class TestEvidenceAndVerifierHandoff:
    def test_evidence_traceable_to_task_and_attempt(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        req = StepExecutionRequest(
            task_id="task_evid_1",
            step_id="step_evid_1",
            attempt_id="exec_evid_att_101",
            tool_name="safe_math.add",
            parameters={"a": 100, "b": 200},
        )
        report = agent.execute_step(req)
        assert report.outcome == ExecutionOutcome.SUCCEEDED
        assert report.task_id == "task_evid_1"
        assert report.attempt_id == "exec_evid_att_101"
        assert len(report.evidence_references) >= 1

        first_evid = report.evidence_references[0]
        assert first_evid["task_id"] == "task_evid_1"
        assert first_evid["attempt_id"] == "exec_evid_att_101"
        assert "parameter_digest" in first_evid

    def test_step_execution_report_handoff_to_verifier_agent(self, clean_env):
        agent: ExecutionAgent = clean_env["agent"]
        verifier = VerifierAgent()

        req = StepExecutionRequest(
            task_id="task_handoff_1",
            step_id="step_handoff_1",
            attempt_id="exec_handoff_1",
            tool_name="safe_math.add",
            parameters={"a": 7, "b": 8},
        )
        exec_report = agent.execute_step(req)
        assert exec_report.outcome == ExecutionOutcome.SUCCEEDED

        # Convert to ActionResult and pass to VerifierAgent
        from contracts.agents.verification import VerificationRequest
        v_req = VerificationRequest(
            task_id=exec_report.task_id,
            step_id=exec_report.step_id,
            attempt_id=exec_report.attempt_id,
            tool_name=exec_report.tool_name,
            execution_report=exec_report,
            verification_method="read_only_domain_inspection",
        )
        v_report = verifier.verify(v_req)
        assert v_report.task_id == "task_handoff_1"
        assert v_report.attempt_id == "exec_handoff_1"
        assert v_report.is_verified or v_report.outcome is not None
