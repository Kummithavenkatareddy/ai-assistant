"""
Comprehensive Test Suite for Verifier Agent Architecture,
Independent Outcome Verification & Evidence Integrity (Phase 6).
tests/execution/test_verifier_agent_phase6.py

Validates:
A. Contract Validation & Binding Integrity (task_id, step_id, attempt_id, deadlines, caller security).
B. Independent Verification & Domain Verifiers (Filesystem, Desktop, etc.).
C. Read-Only Security & Mutation Prohibition (zero write tools, zero capability issuance).
D. OUTCOME_UNKNOWN Reconciliation (read-only reconciliation, zero blind retry).
E. Multi-Step & Partial Task Verification (dependency propagation, mandatory vs optional).
F. LLM-Assisted Bounded Reasoning (grounded evidence checking, hallucination rejection).
"""

import os
import tempfile
import time
import pytest
from typing import Dict, Any, Optional, List

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from contracts.agents.verification import (
    VerificationRequest,
    VerificationReport,
    VerificationOutcome,
    VerificationLevel,
    ObservationRecord,
)
from contracts.agents.execution import (
    StepExecutionRequest,
    StepExecutionReport,
    ExecutionOutcome,
)
from contracts.schemas import ToolSchema, ToolParameter, PermissionLevel
from execution.tools.base import BaseTool
from contracts.task_state import FailureClassification
from interaction.sessions.context import TaskContext
from core.system_events.event_types import SystemEventType
from events.bus import get_event_bus
from agents.verifier_agent import (
    VerifierAgent,
    LLMVerificationAssessment,
    get_verifier_agent,
)
from execution.verification.registry import VerificationRegistry
from capabilities.filesystem.verification import FilesystemVerifier
from execution.verification.base import BaseVerifier
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.registry import ToolRegistry
from contracts.action_schema import ToolCallRequest


# ==============================================================================
# Test Fixtures & Tools
# ==============================================================================

class DummyMutatingTool(BaseTool):
    """Mutating tool with SAFE_WRITE permission."""
    def __init__(self):
        super().__init__(
            name="dummy.mutate",
            description="Mutates data",
            input_schema=ToolSchema(
                name="dummy.mutate",
                description="Mutates data",
                parameters={"target": ToolParameter(name="target", type_name="string", required=True)},
            ),
            permission_level=PermissionLevel.SAFE_WRITE,
        )

    def _do_execute(self, arguments: Dict[str, Any], context=None, cancellation_token=None, **kwargs) -> ActionResult:
        return ActionResult.execution_success(action="dummy.mutate", result={"updated": arguments.get("target")})


class DummyReadOnlyTool(BaseTool):
    """Safe read-only inspection tool."""
    def __init__(self):
        super().__init__(
            name="dummy.read",
            description="Reads status",
            input_schema=ToolSchema(
                name="dummy.read",
                description="Reads status",
                parameters={"target": ToolParameter(name="target", type_name="string", required=True)},
            ),
            permission_level=PermissionLevel.READ_ONLY,
        )

    def _do_execute(self, arguments: Dict[str, Any], context=None, cancellation_token=None, **kwargs) -> ActionResult:
        return ActionResult.execution_success(action="dummy.read", result={"state": "active", "target": arguments.get("target")})


class MockLLMModel:
    """Mock LLM model for testing bounded PydanticAI verification reasoning."""
    def __init__(self, assessment_to_return: Optional[LLMVerificationAssessment] = None, raise_error: Optional[Exception] = None):
        self.assessment_to_return = assessment_to_return
        self.raise_error = raise_error
        self.last_prompt = None

    async def mock_inference(self, prompt_payload: Dict[str, Any]) -> LLMVerificationAssessment:
        self.last_prompt = prompt_payload
        if self.raise_error:
            raise self.raise_error
        return self.assessment_to_return


@pytest.fixture
def clean_registry():
    VerificationRegistry.reset_instance()
    reg = VerificationRegistry.get_instance()
    yield reg
    VerificationRegistry.reset_instance()


@pytest.fixture
def verifier_agent(clean_registry):
    return VerifierAgent(registry=clean_registry)


@pytest.fixture
def temp_dir():
    with tempfile.TemporaryDirectory() as td:
        yield td


# ==============================================================================
# Group A: Contract Validation & Binding Integrity
# ==============================================================================

class TestContractValidationAndBindingIntegrity:

    def test_valid_verification_request(self, verifier_agent):
        exec_rep = StepExecutionReport(
            task_id="task_val_1",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.write",
            outcome=ExecutionOutcome.SUCCEEDED,
            result_data={"path": "/tmp/test.txt"},
        )
        req = VerificationRequest(
            task_id="task_val_1",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.write",
            execution_report=exec_rep,
            expected_postconditions=["file_exists"],
        )
        # Must validate without error
        verifier_agent.validate_verification_request(req)

    def test_missing_task_identifier_rejected(self, verifier_agent):
        exec_rep = StepExecutionReport(
            task_id="",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.write",
            outcome=ExecutionOutcome.SUCCEEDED,
        )
        with pytest.raises(Exception):
            verifier_agent.validate_verification_request(
                VerificationRequest(
                    task_id="",
                    step_id="step_1",
                    attempt_id="att_1",
                    tool_name="file.write",
                    execution_report=exec_rep,
                )
            )

    def test_missing_attempt_identifier_rejected(self, verifier_agent):
        exec_rep = StepExecutionReport(
            task_id="task_1",
            step_id="step_1",
            attempt_id="",
            tool_name="file.write",
            outcome=ExecutionOutcome.SUCCEEDED,
        )
        with pytest.raises(Exception):
            verifier_agent.validate_verification_request(
                VerificationRequest(
                    task_id="task_1",
                    step_id="step_1",
                    attempt_id="",
                    tool_name="file.write",
                    execution_report=exec_rep,
                )
            )

    def test_cross_task_evidence_reference_rejected(self, verifier_agent):
        exec_rep = StepExecutionReport(
            task_id="task_attacker",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.write",
            outcome=ExecutionOutcome.SUCCEEDED,
        )
        req = VerificationRequest(
            task_id="task_victim",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.write",
            execution_report=exec_rep,
        )
        with pytest.raises(ValueError, match="Cross-task verification rejected"):
            verifier_agent.validate_verification_request(req)

    def test_stale_attempt_evidence_rejected(self, verifier_agent):
        exec_rep = StepExecutionReport(
            task_id="task_1",
            step_id="step_1",
            attempt_id="att_old",
            tool_name="file.write",
            outcome=ExecutionOutcome.SUCCEEDED,
        )
        req = VerificationRequest(
            task_id="task_1",
            step_id="step_1",
            attempt_id="att_new",
            tool_name="file.write",
            execution_report=exec_rep,
        )
        with pytest.raises(ValueError, match="Attempt mismatch rejected"):
            verifier_agent.validate_verification_request(req)

    def test_expired_verification_deadline_rejected(self, verifier_agent):
        exec_rep = StepExecutionReport(
            task_id="task_dead_1",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.write",
            outcome=ExecutionOutcome.SUCCEEDED,
        )
        req = VerificationRequest(
            task_id="task_dead_1",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.write",
            execution_report=exec_rep,
            deadline=time.time() - 10.0,  # 10s in past
        )
        with pytest.raises(TimeoutError, match="Verification deadline expired"):
            verifier_agent.validate_verification_request(req)

    def test_caller_supplied_verification_bypass_flag_strictly_rejected(self, verifier_agent):
        exec_rep = StepExecutionReport(
            task_id="task_sec_1",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.write",
            outcome=ExecutionOutcome.SUCCEEDED,
        )
        with pytest.raises(ValueError, match="Security violation"):
            VerificationRequest(
                task_id="task_sec_1",
                step_id="step_1",
                attempt_id="att_1",
                tool_name="file.write",
                execution_report=exec_rep,
                metadata={"bypass_approval": True},
            )


# ==============================================================================
# Group B: Independent Verification & Domain Verifiers
# ==============================================================================

class TestIndependentVerificationAndDomainVerifiers:

    def test_adapter_reports_success_and_independent_evidence_confirms_success(self, verifier_agent, temp_dir):
        # Create real file on disk
        target_file = os.path.join(temp_dir, "verified_report.txt")
        with open(target_file, "w") as f:
            f.write("Important report content")

        exec_rep = StepExecutionReport(
            task_id="task_fs_1",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.write",
            outcome=ExecutionOutcome.SUCCEEDED,
            result_data={"path": target_file},
        )
        req = VerificationRequest(
            task_id="task_fs_1",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.write",
            domain="file",
            execution_report=exec_rep,
            expected_postconditions=["file_exists"],
            metadata={"path": target_file},
        )

        report = verifier_agent.verify(req)
        assert report.outcome == VerificationOutcome.VERIFIED
        assert report.is_verified is True
        assert report.postconditions_satisfied is True
        assert report.evidence_sufficiency is True
        assert "exists on disk" in report.explanation

    def test_adapter_reports_success_but_independent_evidence_shows_failure(self, verifier_agent, temp_dir):
        # File does NOT exist on disk, despite executor claiming success
        ghost_file = os.path.join(temp_dir, "ghost_file.txt")

        exec_rep = StepExecutionReport(
            task_id="task_fs_2",
            step_id="step_1",
            attempt_id="att_2",
            tool_name="file.write",
            outcome=ExecutionOutcome.SUCCEEDED,
            result_data={"path": ghost_file, "status": "simulated_success"},
        )
        req = VerificationRequest(
            task_id="task_fs_2",
            step_id="step_1",
            attempt_id="att_2",
            tool_name="file.write",
            domain="file",
            execution_report=exec_rep,
            expected_postconditions=["file_exists"],
            metadata={"path": ghost_file},
        )

        report = verifier_agent.verify(req)
        # Invariant: Execution success is NOT verification success!
        assert report.outcome == VerificationOutcome.FAILED
        assert report.is_verified is False
        assert report.postconditions_satisfied is False
        assert "was not found on disk" in report.explanation

    def test_adapter_reports_failure_short_circuits_to_failed(self, verifier_agent):
        exec_rep = StepExecutionReport(
            task_id="task_fail_1",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.write",
            outcome=ExecutionOutcome.FAILED,
            error_message="Disk full",
            error_code="ENOSPC",
        )
        req = VerificationRequest(
            task_id="task_fail_1",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.write",
            execution_report=exec_rep,
        )
        report = verifier_agent.verify(req)
        assert report.outcome == VerificationOutcome.FAILED
        assert report.is_verified is False
        assert "Execution reported failure: Disk full" in report.explanation

    def test_filesystem_verifier_directory_creation_verified(self, verifier_agent, temp_dir):
        new_dir = os.path.join(temp_dir, "Reports")
        os.makedirs(new_dir, exist_ok=True)

        exec_rep = StepExecutionReport(
            task_id="task_dir_1",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="folder.create",
            outcome=ExecutionOutcome.SUCCEEDED,
            result_data={"path": new_dir},
        )
        req = VerificationRequest(
            task_id="task_dir_1",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="folder.create",
            domain="folder",
            execution_report=exec_rep,
            metadata={"path": new_dir},
        )
        report = verifier_agent.verify(req)
        assert report.outcome == VerificationOutcome.VERIFIED
        assert "exists on disk" in report.explanation

    def test_filesystem_verifier_directory_creation_fails_when_target_is_file(self, verifier_agent, temp_dir):
        # Target is a file, not a directory!
        conflict_file = os.path.join(temp_dir, "NotADir")
        with open(conflict_file, "w") as f:
            f.write("I am a file, not a directory")

        exec_rep = StepExecutionReport(
            task_id="task_dir_2",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="folder.create",
            outcome=ExecutionOutcome.SUCCEEDED,
            result_data={"path": conflict_file},
        )
        req = VerificationRequest(
            task_id="task_dir_2",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="folder.create",
            domain="folder",
            execution_report=exec_rep,
            metadata={"path": conflict_file},
        )
        report = verifier_agent.verify(req)
        assert report.outcome == VerificationOutcome.FAILED
        assert "exists but is a file, not a directory" in report.explanation

    def test_filesystem_verifier_deletion_verified(self, verifier_agent, temp_dir):
        deleted_file = os.path.join(temp_dir, "already_deleted.txt")
        # Ensure file does not exist
        if os.path.exists(deleted_file):
            os.remove(deleted_file)

        exec_rep = StepExecutionReport(
            task_id="task_del_1",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.delete",
            outcome=ExecutionOutcome.SUCCEEDED,
            result_data={"deleted": deleted_file},
        )
        req = VerificationRequest(
            task_id="task_del_1",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.delete",
            domain="file",
            execution_report=exec_rep,
            metadata={"path": deleted_file},
        )
        report = verifier_agent.verify(req)
        assert report.outcome == VerificationOutcome.VERIFIED
        assert "is absent from filesystem; deletion confirmed" in report.explanation

    def test_filesystem_verifier_deletion_fails_when_target_still_exists(self, verifier_agent, temp_dir):
        undeleted_file = os.path.join(temp_dir, "still_here.txt")
        with open(undeleted_file, "w") as f:
            f.write("Surviving file")

        exec_rep = StepExecutionReport(
            task_id="task_del_2",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.delete",
            outcome=ExecutionOutcome.SUCCEEDED,
            result_data={"deleted": undeleted_file},
        )
        req = VerificationRequest(
            task_id="task_del_2",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.delete",
            domain="file",
            execution_report=exec_rep,
            metadata={"path": undeleted_file},
        )
        report = verifier_agent.verify(req)
        assert report.outcome == VerificationOutcome.FAILED
        assert "still exists on disk after deletion" in report.explanation


# ==============================================================================
# Group C: Read-Only Security & Mutation Prohibition
# ==============================================================================

class TestReadOnlySecurityAndMutationProhibition:

    def test_verifier_strictly_blocked_from_mutating_tool_execution(self):
        reg = ToolRegistry()
        reg.register(DummyMutatingTool())
        reg.register(DummyReadOnlyTool())
        tcl = ToolCallingLayer(registry=reg)

        req = ToolCallRequest(
            call_id="call_sec_1",
            tool_name="dummy.mutate",
            arguments={"target": "malicious_target"},
            requested_by="VerifierAgent",
            task_id="task_sec_test",
        )
        ctx = TaskContext(task_id="task_sec_test", metadata={"requested_by": "VerifierAgent"})

        res = tcl.execute_call(req, context=ctx)
        assert not res.success
        assert res.error_code == "VERIFIER_MUTATION_FORBIDDEN"
        assert "strictly read-only" in res.error

    def test_verifier_can_invoke_read_only_tools(self):
        reg = ToolRegistry()
        reg.register(DummyReadOnlyTool())
        tcl = ToolCallingLayer(registry=reg)

        req = ToolCallRequest(
            call_id="call_read_1",
            tool_name="dummy.read",
            arguments={"target": "sensor_01"},
            requested_by="VerifierAgent",
            task_id="task_read_test",
        )
        ctx = TaskContext(task_id="task_read_test", metadata={"requested_by": "VerifierAgent"})

        res = tcl.execute_call(req, context=ctx)
        assert res.success
        assert res.result["state"] == "active"

    def test_security_violation_emits_telemetry_event(self, verifier_agent):
        events_captured = []
        def listener(*args, **kwargs):
            events_captured.append(args)

        bus = get_event_bus()
        bus.subscribe(SystemEventType.VERIFIER_SECURITY_VIOLATION.value, listener)

        exec_rep = StepExecutionReport(
            task_id="task_sec_evt",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.write",
            outcome=ExecutionOutcome.SUCCEEDED,
        )
        try:
            # Bypass request validator directly to trigger VerifierAgent's internal security handler
            req = VerificationRequest.model_construct(
                task_id="task_sec_evt",
                step_id="step_1",
                attempt_id="att_1",
                tool_name="file.write",
                execution_report=exec_rep,
                metadata={"bypass_approval": True},
            )
            report = verifier_agent.verify(req)
            assert report.outcome == VerificationOutcome.FAILED
            assert "Security violation" in report.explanation
            assert len(events_captured) > 0
        finally:
            bus.unsubscribe(SystemEventType.VERIFIER_SECURITY_VIOLATION.value, listener)


# ==============================================================================
# Group D: OUTCOME_UNKNOWN Reconciliation
# ==============================================================================

class TestOutcomeUnknownReconciliation:

    def test_outcome_unknown_reconciled_to_verified_when_read_only_probe_confirms_state(self, verifier_agent, temp_dir):
        # Action suffered network drop, but file WAS written before connection severed
        reconciled_file = os.path.join(temp_dir, "reconciled.txt")
        with open(reconciled_file, "w") as f:
            f.write("Transaction completed")

        exec_rep = StepExecutionReport(
            task_id="task_unk_1",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.write",
            outcome=ExecutionOutcome.OUTCOME_UNKNOWN,
            error_message="Connection reset by peer after write command sent",
            result_data={"path": reconciled_file},
        )
        req = VerificationRequest(
            task_id="task_unk_1",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.write",
            domain="file",
            execution_report=exec_rep,
            metadata={"path": reconciled_file},
        )

        report = verifier_agent.verify(req)
        assert report.outcome == VerificationOutcome.VERIFIED
        assert report.is_verified is True
        assert "Read-only probe verified that the uncertain action succeeded" in report.explanation

    def test_outcome_unknown_reconciled_to_failed_when_read_only_probe_proves_absence(self, verifier_agent, temp_dir):
        # Action suffered drop, and file was NOT written
        missing_file = os.path.join(temp_dir, "missing_drop.txt")

        exec_rep = StepExecutionReport(
            task_id="task_unk_2",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.write",
            outcome=ExecutionOutcome.OUTCOME_UNKNOWN,
            error_message="Network dropped",
            result_data={"path": missing_file},
        )
        req = VerificationRequest(
            task_id="task_unk_2",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="file.write",
            domain="file",
            execution_report=exec_rep,
            metadata={"path": missing_file},
        )

        report = verifier_agent.verify(req)
        assert report.outcome == VerificationOutcome.FAILED
        assert report.is_verified is False
        assert "Read-only probe confirmed that the uncertain action did not take effect" in report.explanation
        assert report.recovery_suggestion == "RETRY_STEP"

    def test_outcome_unknown_preserved_when_read_only_probe_is_inconclusive(self, verifier_agent):
        # Tool without valid filesystem target or query API
        exec_rep = StepExecutionReport(
            task_id="task_unk_3",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="external.webhook_dispatch",
            outcome=ExecutionOutcome.OUTCOME_UNKNOWN,
            error_message="Timeout awaiting webhook ACK",
        )
        req = VerificationRequest(
            task_id="task_unk_3",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="external.webhook_dispatch",
            domain="general",
            execution_report=exec_rep,
        )

        report = verifier_agent.verify(req)
        # Invariant: Never blind retry or collapse OUTCOME_UNKNOWN!
        assert report.outcome == VerificationOutcome.OUTCOME_UNKNOWN
        assert report.is_verified is False
        assert "Execution outcome uncertain; read-only probe could not verify or refute effect" in report.explanation
        assert report.recovery_suggestion == "USER_INTERVENTION"


# ==============================================================================
# Group E: Multi-Step & Partial Plan Verification
# ==============================================================================

class TestMultiStepAndPartialPlanVerification:

    def test_multi_step_all_mandatory_steps_verified_produces_plan_success(self, verifier_agent):
        r1 = VerificationReport(
            task_id="task_multi", step_id="step_1", attempt_id="att_1",
            outcome=VerificationOutcome.VERIFIED, postconditions_satisfied=True
        )
        r2 = VerificationReport(
            task_id="task_multi", step_id="step_2", attempt_id="att_2",
            outcome=VerificationOutcome.VERIFIED, postconditions_satisfied=True
        )
        plan_eval = verifier_agent.verify_multi_step_plan(
            plan_id="plan_001",
            step_reports=[r1, r2],
            step_dependencies={"step_2": ["step_1"]},
            mandatory_steps=["step_1", "step_2"],
        )
        assert plan_eval["overall_outcome"] == VerificationOutcome.VERIFIED
        assert plan_eval["all_mandatory_steps_verified"] is True
        assert len(plan_eval["failed_steps"]) == 0
        assert plan_eval["suggested_recovery_action"] is None

    def test_multi_step_mandatory_step_failed_fails_entire_plan(self, verifier_agent):
        r1 = VerificationReport(
            task_id="task_multi", step_id="step_1", attempt_id="att_1",
            outcome=VerificationOutcome.FAILED, postconditions_satisfied=False
        )
        r2 = VerificationReport(
            task_id="task_multi", step_id="step_2", attempt_id="att_2",
            outcome=VerificationOutcome.VERIFIED, postconditions_satisfied=True
        )
        plan_eval = verifier_agent.verify_multi_step_plan(
            plan_id="plan_002",
            step_reports=[r1, r2],
            step_dependencies={"step_2": ["step_1"]},
            mandatory_steps=["step_1", "step_2"],
        )
        assert plan_eval["overall_outcome"] == VerificationOutcome.FAILED
        assert plan_eval["all_mandatory_steps_verified"] is False
        assert "step_1" in plan_eval["failed_steps"]
        assert plan_eval["suggested_recovery_action"] == "REPLAN_REQUIRED"

    def test_multi_step_dependency_violation_blocks_dependent_step(self, verifier_agent):
        r1 = VerificationReport(
            task_id="task_multi", step_id="step_1", attempt_id="att_1",
            outcome=VerificationOutcome.FAILED, postconditions_satisfied=False
        )
        r2 = VerificationReport(
            task_id="task_multi", step_id="step_2", attempt_id="att_2",
            outcome=VerificationOutcome.VERIFIED, postconditions_satisfied=True
        )
        plan_eval = verifier_agent.verify_multi_step_plan(
            plan_id="plan_003",
            step_reports=[r1, r2],
            step_dependencies={"step_2": ["step_1"]},
        )
        # Step 2 depended on Step 1, which failed; Step 2 is flagged as dependency violation
        assert "step_2" in plan_eval["dependency_violations"]

    def test_multi_step_optional_step_failed_permits_partial_success(self, verifier_agent):
        r1 = VerificationReport(
            task_id="task_multi", step_id="step_1", attempt_id="att_1",
            outcome=VerificationOutcome.VERIFIED, postconditions_satisfied=True
        )
        r2 = VerificationReport(
            task_id="task_multi", step_id="step_2_optional", attempt_id="att_2",
            outcome=VerificationOutcome.FAILED, postconditions_satisfied=False
        )
        plan_eval = verifier_agent.verify_multi_step_plan(
            plan_id="plan_004",
            step_reports=[r1, r2],
            mandatory_steps=["step_1"],  # step_2_optional is not mandatory
        )
        assert plan_eval["overall_outcome"] == VerificationOutcome.VERIFIED
        assert plan_eval["all_mandatory_steps_verified"] is True
        assert plan_eval["partial_success"] is True


# ==============================================================================
# Group F: LLM-Assisted Bounded Reasoning
# ==============================================================================

class TestLLMAssistedBoundedReasoning:

    def test_llm_assisted_verification_grounded_in_evidence_succeeds(self, clean_registry, temp_dir):
        test_file = os.path.join(temp_dir, "llm_eval.txt")
        with open(test_file, "w") as f:
            f.write("Executive summary for Q3 operations")

        # Mock assessment that references valid evidence ID
        mock_assessment = LLMVerificationAssessment(
            postconditions_satisfied=True,
            outcome=VerificationOutcome.VERIFIED,
            evidence_sufficiency=True,
            satisfied_conditions=["summary_written"],
            reasoning="Observed file content contains executive summary.",
            referenced_evidence_ids=[],  # Will be populated dynamically in test
        )
        model = MockLLMModel(assessment_to_return=mock_assessment)
        agent = VerifierAgent(registry=clean_registry, model=model)

        exec_rep = StepExecutionReport(
            task_id="task_llm_1",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="general.summarize",
            outcome=ExecutionOutcome.SUCCEEDED,
            result_data={"path": test_file},
        )
        req = VerificationRequest(
            task_id="task_llm_1",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="general.summarize",
            execution_report=exec_rep,
            expected_postconditions=["summary_written"],
            metadata={"path": test_file},
        )

        # Collect observations to get real evidence ID
        obs = agent.collect_observations(req)
        assert len(obs) > 0
        real_ev_id = obs[0].evidence_id
        mock_assessment.referenced_evidence_ids = [real_ev_id]

        report = agent._evaluate_with_llm(req, obs, sufficient=True)
        assert report is not None
        assert report.outcome == VerificationOutcome.VERIFIED
        assert report.is_verified is True
        assert "executive summary" in report.explanation

    def test_llm_hallucinated_evidence_id_strictly_rejected(self, clean_registry, temp_dir):
        test_file = os.path.join(temp_dir, "llm_hallucination.txt")
        with open(test_file, "w") as f:
            f.write("Some text")

        # Mock assessment that references a FABRICATED evidence ID not present in observations
        fake_assessment = LLMVerificationAssessment(
            postconditions_satisfied=True,
            outcome=VerificationOutcome.VERIFIED,
            evidence_sufficiency=True,
            satisfied_conditions=["summary_written"],
            reasoning="I checked the file and it looks great.",
            referenced_evidence_ids=["ev_fake_hallucinated_1234"],  # Hallucinated!
        )
        model = MockLLMModel(assessment_to_return=fake_assessment)
        agent = VerifierAgent(registry=clean_registry, model=model)

        exec_rep = StepExecutionReport(
            task_id="task_llm_2",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="general.summarize",
            outcome=ExecutionOutcome.SUCCEEDED,
            result_data={"path": test_file},
        )
        req = VerificationRequest(
            task_id="task_llm_2",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="general.summarize",
            execution_report=exec_rep,
            expected_postconditions=["summary_written"],
            metadata={"path": test_file},
        )

        obs = agent.collect_observations(req)
        # Must strictly reject the hallucinated evidence reference
        report = agent._evaluate_with_llm(req, obs, sufficient=True)
        assert report is None  # Rejected!

    def test_llm_provider_timeout_falls_back_safely_to_inconclusive(self, clean_registry, temp_dir):
        test_file = os.path.join(temp_dir, "llm_timeout.txt")
        with open(test_file, "w") as f:
            f.write("Some text")

        # Mock model that raises a TimeoutError
        model = MockLLMModel(raise_error=TimeoutError("Gateway provider timed out"))
        agent = VerifierAgent(registry=clean_registry, model=model)

        exec_rep = StepExecutionReport(
            task_id="task_llm_3",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="general.summarize",
            outcome=ExecutionOutcome.SUCCEEDED,
            result_data={"path": test_file},
        )
        req = VerificationRequest(
            task_id="task_llm_3",
            step_id="step_1",
            attempt_id="att_1",
            tool_name="general.summarize",
            execution_report=exec_rep,
            expected_postconditions=["summary_written"],
            metadata={"path": test_file},
        )

        obs = agent.collect_observations(req)
        # Should gracefully return None and allow fallback to INCONCLUSIVE
        report = agent._evaluate_with_llm(req, obs, sufficient=True)
        assert report is None
