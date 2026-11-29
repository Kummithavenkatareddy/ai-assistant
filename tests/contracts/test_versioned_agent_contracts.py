"""
Unit and Invariant Tests for Versioned Agent Contracts and Envelopes (Phase 1).
tests/contracts/test_versioned_agent_contracts.py

Validates:
1. AgentMessageEnvelope validation, UTC timestamp enforcement, and serialization.
2. Version compatibility rejection for unsupported versions.
3. Strict extra field rejection and sensitive credential prevention.
4. Main Agent IntentContract bounds, non-authorization invariant, and adapters.
5. Planner StepPlanContract, PlanProposalContract, DAG cycle/duplicate/missing dependency checks.
6. Executor StepExecutionRequest, caller flag rejection, and explicit OUTCOME_UNKNOWN preservation.
7. Verifier VerificationRequest, VerificationReport, outcome distinctions, and adapters.
8. Orchestrator FinalTaskResult, outcome mappings, and control-plane message types.
"""

import json
import pytest
from datetime import datetime, timezone
from pydantic import ValidationError

from contracts.agents.base import (
    AgentMessageEnvelope,
    AgentRole,
    DEFAULT_CONTRACT_VERSION,
    SUPPORTED_CONTRACT_VERSIONS,
    UnsupportedContractVersionError,
    SensitivePayloadError,
    utc_now_iso,
    is_valid_utc_iso,
)
from contracts.agents.intent import (
    IntentType,
    IntentDecisionContract,
    INTENT_TO_INTERACTION_TYPE_MAP,
    INTERACTION_TO_INTENT_TYPE_MAP,
)
from contracts.agents.planning import (
    StepPlanContract,
    PlanProposalContract,
)
from contracts.agents.execution import (
    ExecutionOutcome,
    StepExecutionRequest,
    StepExecutionReport,
)
from contracts.agents.verification import (
    VerificationOutcome,
    VerificationRequest,
    VerificationReport,
    OUTCOME_TO_STATUS_MAP,
    STATUS_TO_OUTCOME_MAP,
)
from contracts.agents.orchestration import (
    OrchestratorMessageType,
    FinalTaskOutcome,
    OUTCOME_TO_TASK_STATE_MAP,
    FinalTaskResult,
)
from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from contracts.task_state import TaskStateEnum, FailureClassification
from contracts.decision_routing import InteractionDecision, InteractionType
from contracts.planner import PlannerOutput, PlannedTask
from contracts.task_graph import TaskGraphContract


# ==============================================================================
# 1. Base Message Envelope Tests
# ==============================================================================

class TestAgentMessageEnvelope:
    def test_valid_envelope_roundtrip_dict(self):
        env = AgentMessageEnvelope(
            correlation_id="corr_12345678",
            conversation_id="conv_main",
            session_id="sess_001",
            sender=AgentRole.MAIN_AGENT.value,
            recipient=AgentRole.ORCHESTRATOR.value,
            message_type="INTENT_DECISION",
            payload={"intent": "CHAT", "confidence": 0.95},
        )
        data = env.to_dict()
        assert data["contract_version"] == "1.0.0"
        assert data["correlation_id"] == "corr_12345678"
        assert data["sender"] == "MAIN_AGENT"
        assert data["recipient"] == "ORCHESTRATOR"
        assert is_valid_utc_iso(data["created_at_utc"])

        # Deserialization
        loaded = AgentMessageEnvelope.from_dict(data)
        assert loaded.message_id == env.message_id
        assert loaded.payload["confidence"] == 0.95

    def test_valid_envelope_roundtrip_json(self):
        env = AgentMessageEnvelope(
            correlation_id="corr_test_json",
            conversation_id="conv_json",
            session_id="sess_json",
            sender=AgentRole.PLANNER_AGENT.value,
            recipient=AgentRole.ORCHESTRATOR.value,
            message_type="PLAN_PROPOSAL",
            payload={"steps_count": 3},
        )
        json_str = env.to_json()
        assert isinstance(json_str, str)
        loaded = AgentMessageEnvelope.from_json(json_str)
        assert loaded.correlation_id == "corr_test_json"
        assert loaded.payload["steps_count"] == 3

    def test_unsupported_version_rejected(self):
        with pytest.raises((UnsupportedContractVersionError, ValidationError)) as exc_info:
            AgentMessageEnvelope(
                contract_version="99.0.0",
                correlation_id="corr_bad_ver",
                conversation_id="conv_1",
                session_id="sess_1",
                sender="SYSTEM",
                recipient="USER",
                message_type="TEST",
            )
        assert "Unsupported contract version" in str(exc_info.value)

    def test_unknown_extra_fields_rejected(self):
        raw = {
            "contract_version": "1.0.0",
            "message_id": "msg_valid_123",
            "correlation_id": "corr_valid",
            "conversation_id": "conv_valid",
            "session_id": "sess_valid",
            "sender": "SYSTEM",
            "recipient": "USER",
            "message_type": "TEST",
            "created_at_utc": utc_now_iso(),
            "untrusted_injection_field": "exploit",
        }
        with pytest.raises(ValidationError) as exc_info:
            AgentMessageEnvelope.from_dict(raw)
        assert "extra_forbidden" in str(exc_info.value) or "untrusted_injection_field" in str(exc_info.value)

    def test_empty_identifiers_rejected(self):
        with pytest.raises(ValidationError):
            AgentMessageEnvelope(
                correlation_id="",  # Empty
                conversation_id="conv_1",
                session_id="sess_1",
                sender="SYSTEM",
                recipient="USER",
                message_type="TEST",
            )

    def test_non_utc_timestamp_rejected(self):
        with pytest.raises(ValidationError) as exc_info:
            AgentMessageEnvelope(
                correlation_id="corr_1",
                conversation_id="conv_1",
                session_id="sess_1",
                sender="SYSTEM",
                recipient="USER",
                message_type="TEST",
                created_at_utc="2026-11-08 17:00:00",  # No timezone
            )
        assert "created_at_utc" in str(exc_info.value)

    def test_sensitive_credentials_in_payload_rejected(self):
        with pytest.raises((SensitivePayloadError, ValidationError)) as exc_info:
            AgentMessageEnvelope(
                correlation_id="corr_sec",
                conversation_id="conv_sec",
                session_id="sess_sec",
                sender="SYSTEM",
                recipient="ORCHESTRATOR",
                message_type="SECRET_MSG",
                payload={"api_key": "AIzaSySecret123"},
            )
        assert "api_key" in str(exc_info.value)

    def test_capability_token_in_payload_rejected(self):
        with pytest.raises((SensitivePayloadError, ValidationError)):
            AgentMessageEnvelope(
                correlation_id="corr_sec",
                conversation_id="conv_sec",
                session_id="sess_sec",
                sender="EXECUTOR",
                recipient="ORCHESTRATOR",
                message_type="EXEC_MSG",
                payload={"nested": {"capability_token": "cap_xyz"}},
            )


# ==============================================================================
# 2. Main Agent Intent Contract Tests
# ==============================================================================

class TestIntentDecisionContract:
    def test_intent_all_canonical_types(self):
        for itype in [IntentType.CHAT, IntentType.ACTIONABLE_TASK, IntentType.TASK_CONTROL, IntentType.CLARIFICATION_REQUIRED, IntentType.IGNORE]:
            decision = IntentDecisionContract(
                intent_type=itype,
                confidence=0.88,
                normalized_user_request="test query",
                original_text="Test query",
                session_id="sess_intent",
                conversation_id="conv_intent",
            )
            assert decision.intent_type == itype
            assert decision.is_authorization is False

    def test_intent_confidence_bounds(self):
        with pytest.raises(ValidationError):
            IntentDecisionContract(
                intent_type=IntentType.CHAT,
                confidence=1.5,  # Out of bounds
                normalized_user_request="query",
                original_text="query",
                session_id="sess_1",
            )

        with pytest.raises(ValidationError):
            IntentDecisionContract(
                intent_type=IntentType.CHAT,
                confidence=-0.1,  # Out of bounds
                normalized_user_request="query",
                original_text="query",
                session_id="sess_1",
            )

    def test_clarification_required_auto_populates_prompt_if_none(self):
        decision = IntentDecisionContract(
            intent_type=IntentType.CLARIFICATION_REQUIRED,
            confidence=0.75,
            normalized_user_request="do it",
            original_text="do it",
            session_id="sess_clarify",
        )
        assert decision.user_facing_clarification is not None
        assert len(decision.user_facing_clarification) > 5

    def test_bidirectional_adapter_with_interaction_decision(self):
        legacy = InteractionDecision(
            interaction_type=InteractionType.TASK,
            confidence=0.92,
            normalized_text="play queen on spotify",
            original_text="Play Queen on Spotify",
            reason="Music playback intent detected",
            session_id="sess_music",
            turn_id="turn_music_1",
            active_task_id=None,
            metadata={"source": "stt"},
        )

        contract = IntentDecisionContract.from_interaction_decision(legacy, conversation_id="conv_music")
        assert contract.intent_type == IntentType.ACTIONABLE_TASK
        assert contract.confidence == 0.92
        assert contract.normalized_user_request == "play queen on spotify"
        assert contract.conversation_id == "conv_music"

        # Convert back
        adapted_back = contract.to_interaction_decision()
        assert adapted_back.interaction_type == InteractionType.TASK
        assert adapted_back.confidence == 0.92
        assert adapted_back.normalized_text == "play queen on spotify"


# ==============================================================================
# 3. Planner Contract Tests
# ==============================================================================

class TestPlannerContracts:
    def test_valid_plan_proposal_dag(self):
        step1 = StepPlanContract(
            step_id="step_search",
            goal="Search song",
            tool_name="spotify.search",
            tool_args={"query": "Bohemian Rhapsody"},
        )
        step2 = StepPlanContract(
            step_id="step_play",
            goal="Play song",
            tool_name="spotify.play",
            dependencies=["step_search"],
        )
        plan = PlanProposalContract(
            task_id="task_spotify_001",
            goal="Play Bohemian Rhapsody",
            steps=[step1, step2],
        )
        is_valid, errors = plan.validate_dag()
        assert is_valid is True
        assert len(errors) == 0
        assert plan.is_executed is False

    def test_dag_cycle_detection(self):
        step1 = StepPlanContract(
            step_id="step_a",
            goal="Action A",
            tool_name="tool.a",
            dependencies=["step_b"],
        )
        step2 = StepPlanContract(
            step_id="step_b",
            goal="Action B",
            tool_name="tool.b",
            dependencies=["step_a"],
        )
        plan = PlanProposalContract(
            task_id="task_cycle",
            goal="Cycle plan",
            steps=[step1, step2],
        )
        is_valid, errors = plan.validate_dag()
        assert is_valid is False
        assert any("Cyclic" in err for err in errors)

    def test_dag_duplicate_step_id_detection(self):
        step1 = StepPlanContract(step_id="step_dup", goal="Action 1", tool_name="tool.a")
        step2 = StepPlanContract(step_id="step_dup", goal="Action 2", tool_name="tool.b")
        plan = PlanProposalContract(
            task_id="task_dup",
            goal="Duplicate step plan",
            steps=[step1, step2],
        )
        is_valid, errors = plan.validate_dag()
        assert is_valid is False
        assert any("Duplicate" in err for err in errors)

    def test_dag_missing_dependency_detection(self):
        step1 = StepPlanContract(
            step_id="step_only",
            goal="Action with missing dep",
            tool_name="tool.a",
            dependencies=["step_nonexistent"],
        )
        plan = PlanProposalContract(
            task_id="task_missing",
            goal="Missing dep plan",
            steps=[step1],
        )
        is_valid, errors = plan.validate_dag()
        assert is_valid is False
        assert any("missing dependency" in err for err in errors)

    def test_bidirectional_adapter_with_planner_output(self):
        legacy_po = PlannerOutput(
            plan_id="plan_legacy_123",
            session_id="sess_leg",
            turn_id="turn_leg",
            goal="Open chrome",
            tasks=[
                PlannedTask(task_id="t1", goal="Launch chrome", tool_name="browser.open"),
            ],
            explanation="Single step launch",
        )
        proposal = PlanProposalContract.from_planner_output(legacy_po, task_id="task_leg_001")
        assert proposal.plan_id == "plan_legacy_123"
        assert proposal.task_id == "task_leg_001"
        assert len(proposal.steps) == 1
        assert proposal.steps[0].tool_name == "browser.open"

        # Roundtrip back
        roundtrip_po = proposal.to_planner_output()
        assert roundtrip_po.plan_id == legacy_po.plan_id
        assert len(roundtrip_po.tasks) == 1
        assert roundtrip_po.tasks[0].tool_name == "browser.open"


# ==============================================================================
# 4. Executor Contract Tests
# ==============================================================================

class TestExecutorContracts:
    def test_step_execution_request_to_tool_call_request(self):
        req = StepExecutionRequest(
            task_id="task_exec_100",
            step_id="step_calc",
            attempt_id="exec_att_1",
            tool_name="math.add",
            parameters={"a": 5, "b": 10},
            timeout_seconds=15.0,
        )
        tcr = req.to_tool_call_request()
        assert tcr.tool_name == "math.add"
        assert tcr.arguments == {"a": 5, "b": 10}
        assert tcr.task_id == "task_exec_100"
        assert tcr.timeout == 15.0
        assert tcr.requested_by == "ExecutorAgent"

    def test_executor_rejects_caller_supplied_approval_flags(self):
        for forbidden in ["bypass_approval", "confirmed", "_confirmed", "approved", "is_confirmed"]:
            with pytest.raises(ValidationError) as exc_info:
                StepExecutionRequest(
                    task_id="task_bypass",
                    step_id="step_1",
                    tool_name="terminal.execute",
                    parameters={"command": "dir", forbidden: True},
                )
            assert "Security violation" in str(exc_info.value)

    def test_outcome_unknown_preservation(self):
        report = StepExecutionReport(
            task_id="task_unknown",
            step_id="step_net",
            attempt_id="att_unknown",
            tool_name="http.request",
            outcome=ExecutionOutcome.OUTCOME_UNKNOWN,
            error_message="Socket timeout before receiving response",
        )
        assert report.outcome == ExecutionOutcome.OUTCOME_UNKNOWN

        # Adapter to ActionResult must preserve OUTCOME_UNKNOWN, NOT FAILED or SUCCESS
        action_res = report.to_action_result()
        assert action_res.execution_status == ExecutionStatus.OUTCOME_UNKNOWN
        assert action_res.is_outcome_unknown is True
        assert action_res.is_success is False

        # Adapter back to StepExecutionReport
        back_report = StepExecutionReport.from_action_result(
            action_res,
            task_id="task_unknown",
            step_id="step_net",
            attempt_id="att_unknown",
        )
        assert back_report.outcome == ExecutionOutcome.OUTCOME_UNKNOWN


# ==============================================================================
# 5. Verifier Contract Tests
# ==============================================================================

class TestVerifierContracts:
    def test_verification_report_all_outcomes(self):
        for vo in [VerificationOutcome.VERIFIED, VerificationOutcome.FAILED, VerificationOutcome.INCONCLUSIVE, VerificationOutcome.UNVERIFIED]:
            report = VerificationReport(
                task_id="task_v",
                step_id="step_v",
                attempt_id="att_v",
                outcome=vo,
                explanation=f"Testing {vo.value}",
            )
            assert report.outcome == vo
            if vo == VerificationOutcome.VERIFIED:
                assert report.is_verified is True
            else:
                assert report.is_verified is False

    def test_verifier_adapter_with_action_result(self):
        # 1. VERIFIED case
        v_report = VerificationReport(
            task_id="task_v1",
            step_id="step_v1",
            attempt_id="att_v1",
            outcome=VerificationOutcome.VERIFIED,
            evidence_details={"window_title": "Spotify Free"},
            explanation="Window confirmed in foreground",
        )
        augmented = v_report.to_action_result()
        assert augmented["verified"] is True
        assert augmented["verification_status"] == VerificationStatus.VERIFIED

        # 2. INCONCLUSIVE case
        v_inconclusive = VerificationReport(
            task_id="task_v2",
            step_id="step_v2",
            attempt_id="att_v2",
            outcome=VerificationOutcome.INCONCLUSIVE,
            explanation="Timeout inspecting DOM",
        )
        aug2 = v_inconclusive.to_action_result()
        assert aug2["verified"] is False
        assert aug2["verification_status"] == VerificationStatus.UNAVAILABLE


# ==============================================================================
# 6. Orchestrator Control Plane & Final Task Result Tests
# ==============================================================================

class TestOrchestratorContracts:
    def test_final_task_result_outcomes_and_mappings(self):
        result = FinalTaskResult(
            task_id="task_final_001",
            session_id="sess_f",
            goal="Backup files",
            outcome=FinalTaskOutcome.COMPLETED,
            summary="All 3 files backed up successfully",
            completed_steps=["step_1", "step_2", "step_3"],
            failed_steps=[],
            duration_seconds=4.2,
        )
        assert result.outcome == FinalTaskOutcome.COMPLETED
        assert result.canonical_task_state == TaskStateEnum.COMPLETED
        assert result.is_terminal is True

        # Waiting for user outcome
        waiting_res = FinalTaskResult(
            task_id="task_wait_001",
            session_id="sess_w",
            goal="Book flight",
            outcome=FinalTaskOutcome.WAITING_FOR_USER,
            summary="Awaiting seat preference selection",
        )
        assert waiting_res.outcome == FinalTaskOutcome.WAITING_FOR_USER
        assert waiting_res.canonical_task_state == TaskStateEnum.WAITING_FOR_USER
        assert waiting_res.is_terminal is False

    def test_orchestrator_message_type_enum(self):
        assert OrchestratorMessageType.TASK_SUBMISSION.value == "TASK_SUBMISSION"
        assert OrchestratorMessageType.APPROVAL_REQUIRED_NOTIFICATION.value == "APPROVAL_REQUIRED_NOTIFICATION"
        assert OrchestratorMessageType.FINAL_TASK_RESULT.value == "FINAL_TASK_RESULT"
