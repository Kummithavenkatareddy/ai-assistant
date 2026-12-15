"""
Verifier Agent Architecture, Independent Outcome Verification & Evidence Integrity (Phase 6).
execution/agents/verifier_agent.py

Responsibilities:
- Evaluates executed tasks and plan steps against expected postconditions and ground-truth evidence.
- Operates under the foundational invariant: "Execution success is not verification success."
- Strictly read-only: NEVER invokes state-mutating production tools, modifies files, or overrides security.
- Distinguishes execution intent, tool invocation, adapter reports, observations, and verified outcomes.
- Enforces deterministic domain verifiers first; falls back to bounded, evidence-grounded PydanticAI reasoning.
- Handles OUTCOME_UNKNOWN with read-only reconciliation without blind retries.
- Evaluates multi-step execution plans and dependent steps with structured recovery feedback.
- Emits granular VERIFIER_* lifecycle events.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Optional, Dict, Any, List, Tuple

from logs.logger import logger
from contracts.agents.verifier import IVerifier
from contracts.agents.verification import (
    VerificationRequest,
    VerificationReport,
    VerificationOutcome,
    VerificationLevel,
    ObservationRecord,
    OUTCOME_TO_STATUS_MAP,
    STATUS_TO_OUTCOME_MAP,
)
from contracts.agents.execution import StepExecutionReport, ExecutionOutcome
from contracts.action_result import ActionResult, VerificationStatus, ExecutionStatus
from contracts.task_state import FailureClassification
from orchestration.task_graph.task import Task
from interaction.sessions.context import TaskContext
from core.cancellation.token import CancellationToken
from events.state import emit_event
from core.system_events.event_types import SystemEventType
from core.system_events.event import SystemEvent
from execution.verification.registry import VerificationRegistry
from execution.verification.base import BaseVerifier
from providers.llm.pydantic_ai_adapter import SamGatewayModel
from pydantic import BaseModel, Field


VERIFIER_SYSTEM_PROMPT = """You are SAM's Verifier Agent (version 1.0.0).
Your mission is to evaluate empirical evidence collected from real-world system state
to determine whether an executed task step achieved its required postconditions.

CRITICAL OPERATING INVARIANTS:
1. Execution success is NOT verification success. An adapter claiming success=True is not proof.
2. You must ONLY evaluate the specific empirical observations supplied in the evidence.
3. NEVER invent, fabricate, or assume observations.
4. You must reference exact evidence IDs for every claim you make.
5. If evidence is missing, conflicting, or ambiguous, return outcome='INCONCLUSIVE'.
6. You are strictly read-only and have zero execution authority.
"""


class LLMVerificationAssessment(BaseModel):
    """
    Structured Pydantic model for bounded LLM verification reasoning.
    """
    postconditions_satisfied: bool = Field(..., description="Whether observed evidence supports expected postconditions")
    outcome: VerificationOutcome = Field(..., description="VERIFIED, FAILED, or INCONCLUSIVE")
    evidence_sufficiency: bool = Field(..., description="Whether provided evidence is sufficient to make a determination")
    satisfied_conditions: List[str] = Field(default_factory=list, description="Postconditions supported by evidence")
    failed_conditions: List[str] = Field(default_factory=list, description="Postconditions refuted by evidence")
    inconclusive_conditions: List[str] = Field(default_factory=list, description="Postconditions with ambiguous/insufficient evidence")
    reasoning: str = Field(..., description="Evidence-grounded rationale explaining the determination")
    referenced_evidence_ids: List[str] = Field(default_factory=list, description="IDs of evidence items that ground this evaluation")
    recovery_suggestion: Optional[str] = Field(default=None, description="Suggested recovery category if failed or inconclusive")

    model_config = {
        "extra": "ignore",
        "frozen": False,
        "populate_by_name": True,
    }


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class VerifierAgent(IVerifier):
    """
    Authoritative, hardened Verifier Agent for Sam V2 Multi-Agent Architecture.
    
    Guarantees:
    - Pure read-only inspection: zero state-mutating actions or tool invocations.
    - Deterministic verification precedence via VerificationRegistry.
    - Grounded LLM reasoning fallback with strict evidence reference verification.
    - First-class OUTCOME_UNKNOWN preservation and read-only reconciliation.
    - Bound task/step/attempt evidence integrity (cross-task evidence rejected).
    """

    def __init__(
        self,
        agent_id: str = "VerifierAgent",
        registry: Optional[VerificationRegistry] = None,
        model: Optional[Any] = None,
        event_sink: Optional[Any] = None,
    ):
        self.agent_id = agent_id
        self.registry = registry or VerificationRegistry.get_instance()
        self.model = model
        self.event_sink = event_sink
        self._probe_cache: Dict[str, Any] = {}

    def _emit_event(
        self,
        event_type: SystemEventType,
        payload: Dict[str, Any],
        task_id: str = "",
        step_id: str = "",
        attempt_id: str = "",
        session_id: str = "",
        correlation_id: str = "",
    ) -> None:
        """Emits structured verifier lifecycle telemetry with request/session correlation."""
        try:
            eff_sess = str(session_id or "").strip()
            eff_corr = str(correlation_id or "").strip()
            if not eff_sess or not eff_corr:
                try:
                    from core.request_context import get_request_id, get_request_metadata
                    rm = get_request_metadata()
                    eff_sess = eff_sess or str(rm.get("session_id") or "").strip()
                    eff_corr = eff_corr or str(get_request_id() or rm.get("request_id") or rm.get("turn_id") or "").strip()
                except Exception:
                    pass
            eff_corr = eff_corr or str(task_id or step_id or "").strip()
            event_data = {
                "agent": self.agent_id,
                "task_id": task_id,
                "step_id": step_id,
                "attempt_id": attempt_id,
                "session_id": eff_sess,
                "correlation_id": eff_corr,
                "timestamp": time.time(),
                **payload,
            }
            emit_event(event_type.value, event_data)
            if self.event_sink:
                evt = SystemEvent.create(
                    event_type=event_type,
                    payload=event_data,
                    session_id=eff_sess or "default_session",
                    task_id=task_id,
                    correlation_id=eff_corr,
                    source=self.agent_id,
                )
                self.event_sink(evt)
        except Exception as err:
            logger.debug(f"[VerifierAgent] Telemetry dispatch error: {err}")

    # ==============================================================================
    # 1. Request Validation & Binding Integrity
    # ==============================================================================

    def validate_verification_request(self, request: VerificationRequest) -> None:
        """
        Validates contract invariants, attempt bindings, deadlines, and caller security.
        Raises ValueError or TimeoutError on contract violations.
        """
        # 1. Validate required identifiers
        if not request.task_id or not request.task_id.strip():
            raise ValueError("VerificationRequest missing required task_id.")
        if not request.step_id or not request.step_id.strip():
            raise ValueError("VerificationRequest missing required step_id.")
        if not request.attempt_id or not request.attempt_id.strip():
            raise ValueError("VerificationRequest missing required attempt_id.")

        # 2. Check execution report binding
        exec_rep = request.execution_report
        if not exec_rep:
            raise ValueError("VerificationRequest missing required execution_report.")
        if exec_rep.task_id != request.task_id:
            raise ValueError(
                f"Cross-task verification rejected: Request task_id '{request.task_id}' "
                f"does not match ExecutionReport task_id '{exec_rep.task_id}'."
            )
        if exec_rep.attempt_id != request.attempt_id:
            raise ValueError(
                f"Attempt mismatch rejected: Request attempt_id '{request.attempt_id}' "
                f"does not match ExecutionReport attempt_id '{exec_rep.attempt_id}'."
            )

        # 3. Check deadline expiration
        if request.deadline is not None and time.time() > request.deadline:
            raise TimeoutError(
                f"Verification deadline expired: deadline={request.deadline}, current_time={time.time()}."
            )

        # 4. Check evidence provenance & cross-task contamination
        all_evidence = list(request.evidence_references)
        if exec_rep.evidence_references:
            for ev in exec_rep.evidence_references:
                if isinstance(ev, dict) and ev not in all_evidence:
                    all_evidence.append(ev)

        for ev in all_evidence:
            if isinstance(ev, dict):
                ev_task = ev.get("task_id")
                ev_attempt = ev.get("attempt_id")
                ev_step = ev.get("step_id")
                ev_plan = ev.get("plan_id")
                ev_plan_version = ev.get("plan_version")
                ev_tool = ev.get("tool_name")
                if ev_task and ev_task != request.task_id:
                    raise ValueError(
                        f"Cross-task evidence reference rejected: Evidence bound to task '{ev_task}', "
                        f"executing verification for '{request.task_id}'."
                    )
                if ev_attempt and ev_attempt != request.attempt_id:
                    raise ValueError(
                        f"Stale attempt evidence reference rejected: Evidence bound to attempt '{ev_attempt}', "
                        f"executing verification for '{request.attempt_id}'."
                    )
                if ev_step and ev_step != request.step_id:
                    raise ValueError(
                        f"Mismatched step evidence reference rejected: Evidence bound to step '{ev_step}', "
                        f"executing verification for '{request.step_id}'."
                    )
                if ev_plan and getattr(request, "plan_id", None) and ev_plan != request.plan_id:
                    raise ValueError(
                        f"Mismatched plan evidence reference rejected: Evidence bound to plan '{ev_plan}', "
                        f"executing verification for '{request.plan_id}'."
                    )
                if (
                    ev_plan_version is not None
                    and getattr(request, "plan_version", None) is not None
                    and int(ev_plan_version) != int(request.plan_version)
                ):
                    raise ValueError(
                        f"Stale plan-version evidence reference rejected: Evidence version '{ev_plan_version}', "
                        f"expected '{request.plan_version}'."
                    )
                if ev_tool and request.tool_name:
                    ev_norm = str(ev_tool).strip().lower()
                    req_norm = str(request.tool_name).strip().lower()
                    same_tool = (
                        ev_norm == req_norm
                        or ev_norm.replace("_", ".") == req_norm.replace("_", ".")
                        or ev_norm.endswith("." + req_norm)
                        or req_norm.endswith("." + ev_norm)
                    )
                    if not same_tool:
                        raise ValueError(
                            f"Mismatched tool evidence reference rejected: Evidence for '{ev_tool}', "
                            f"expected '{request.tool_name}'."
                        )

        # 5. Caller security bypass flag rejection
        meta = request.metadata or {}
        forbidden_flags = {
            "bypass_approval", "confirmed", "_confirmed", "approved", "is_confirmed",
            "force_verified", "skip_verification"
        }
        for k in meta.keys():
            if k in forbidden_flags:
                raise ValueError(
                    f"Security violation: Caller supplied forbidden parameter '{k}' in verification metadata."
                )

    # ==============================================================================
    # 2. Evidence Sufficiency Evaluation
    # ==============================================================================

    def evaluate_evidence_sufficiency(
        self,
        request: VerificationRequest,
        observations: List[ObservationRecord],
    ) -> Tuple[bool, str]:
        """
        Evaluates whether the collected evidence and observations satisfy the
        requested VerificationLevel.
        """
        lvl = request.verification_level or VerificationLevel.LEVEL_2
        exec_report = request.execution_report

        # LEVEL_0: Low-risk informational or pure read operations
        if lvl == VerificationLevel.LEVEL_0:
            if exec_report.outcome == ExecutionOutcome.SUCCEEDED:
                return True, "Level 0 informational verification satisfied by executor completion."
            return False, "Level 0 execution reported failure or uncertain outcome."

        # LEVEL_1: Basic postcondition check
        if lvl == VerificationLevel.LEVEL_1:
            if observations or (exec_report.evidence_references and len(exec_report.evidence_references) > 0):
                return True, "Level 1 basic evidence available."
            return False, "Level 1 requires at least one observation or execution evidence record."

        # LEVEL_2: Independent read-only state verification (default for mutations)
        if lvl == VerificationLevel.LEVEL_2:
            trusted_obs = [o for o in observations if o.status == "TRUSTED" and o.is_independent]
            if trusted_obs:
                return True, f"Level 2 independent observation available ({len(trusted_obs)} trusted observations)."
            return False, "Level 2 requires at least one independent, trusted read-only observation."

        # LEVEL_3: High-impact operations requiring multiple trusted observations
        if lvl == VerificationLevel.LEVEL_3:
            trusted_obs = [o for o in observations if o.status == "TRUSTED" and o.is_independent]
            if len(trusted_obs) >= 2:
                return True, f"Level 3 multi-point verification satisfied ({len(trusted_obs)} trusted observations)."
            elif len(trusted_obs) == 1:
                return False, "Level 3 requires multi-point independent verification (at least 2 trusted observations)."
            return False, "Level 3 high-impact verification lacks independent trusted observations."

        return False, "Unknown verification level."

    # ==============================================================================
    # 3. Read-Only Observation Collection
    # ==============================================================================

    def collect_observations(
        self,
        request: VerificationRequest,
    ) -> List[ObservationRecord]:
        """
        Collects permitted read-only observations using registered domain verifiers.
        Guarantees: Zero state mutation. All collected items are bound to (task_id, step_id, attempt_id).
        """
        self._emit_event(
            SystemEventType.VERIFIER_OBSERVATION_STARTED,
            {"domain": request.domain, "tool": request.tool_name},
            task_id=request.task_id,
            step_id=request.step_id,
            attempt_id=request.attempt_id,
        )

        observations: List[ObservationRecord] = []
        domain_or_tool = request.tool_name or request.domain
        domain_verifier = self.registry.get_verifier(domain_or_tool)

        try:
            # Build read-only inspection context
            temp_result = request.execution_report.to_action_result()
            read_context = dict(request.metadata)
            read_context["requested_by"] = "VerifierAgent"
            read_context["is_read_only"] = True
            if request.expected_postconditions:
                read_context["expected_postconditions"] = request.expected_postconditions

            # Run read-only domain inspection
            probe_result = domain_verifier.verify(temp_result, context=read_context)
            probe_details = probe_result.get("verification_details") or {}
            if not isinstance(probe_details, dict):
                probe_details = {"raw": str(probe_details)}

            obs_refs = probe_result.get("observation_references") or probe_details.get("observation_references", [])
            digest_src = str(sorted(probe_details.items()))
            content_digest = hashlib.sha256(digest_src.encode("utf-8")).hexdigest()[:16]

            is_indep = bool(probe_details.get("independent_observation", True))
            obs_status = (
                "UNAVAILABLE"
                if probe_result.verification_status == VerificationStatus.UNAVAILABLE.value
                else ("TRUSTED" if is_indep else "PAYLOAD_VALIDATED")
            )
            obs = ObservationRecord(
                evidence_id=f"ev_{uuid.uuid4().hex[:8]}",
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                source=domain_verifier.__class__.__name__,
                timestamp_utc=time.time(),
                resource_reference=str(probe_details.get("path") or probe_details.get("hwnd") or request.tool_name),
                observation_type=f"{request.domain}_inspection" if is_indep else f"{request.domain}_payload_check",
                content_digest=content_digest,
                is_independent=is_indep,
                status=obs_status,
                details=probe_details,
            )
            self._probe_cache[obs.evidence_id] = probe_result
            observations.append(obs)

        except Exception as obs_err:
            logger.warning(f"[VerifierAgent] Read-only observation error on task '{request.task_id}': {obs_err}")
            obs = ObservationRecord(
                evidence_id=f"ev_{uuid.uuid4().hex[:8]}",
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                source=domain_verifier.__class__.__name__,
                timestamp_utc=time.time(),
                resource_reference=request.tool_name,
                observation_type="observation_fault",
                content_digest="",
                is_independent=True,
                status="UNAVAILABLE",
                details={"error": str(obs_err), "error_type": type(obs_err).__name__},
            )
            observations.append(obs)

        self._emit_event(
            SystemEventType.VERIFIER_OBSERVATION_COMPLETED,
            {"observation_count": len(observations)},
            task_id=request.task_id,
            step_id=request.step_id,
            attempt_id=request.attempt_id,
        )
        return observations

    # ==============================================================================
    # 4. Canonical Verification Entry Point
    # ==============================================================================

    def verify(
        self,
        request: VerificationRequest,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> VerificationReport:
        """
        Canonical verification method consuming a strongly typed VerificationRequest
        and emitting an authoritative VerificationReport.
        
        Guarantees:
        - Never trusts executor self-reported claims.
        - Strictly read-only inspection.
        - Produces explicit outcome: VERIFIED, FAILED, INCONCLUSIVE, or OUTCOME_UNKNOWN.
        """
        if cancellation_token is not None:
            cancellation_token.throw_if_cancelled()

        # Step 0: Emit Request Received
        self._emit_event(
            SystemEventType.VERIFIER_REQUEST_RECEIVED,
            {"tool": request.tool_name, "level": request.verification_level.value},
            task_id=request.task_id,
            step_id=request.step_id,
            attempt_id=request.attempt_id,
        )

        # Step 1: Validate Contract Boundaries & Provenance
        try:
            self.validate_verification_request(request)
        except Exception as val_err:
            err_msg = str(val_err)
            logger.warning(f"[VerifierAgent] Verification request validation failed: {err_msg}")
            if "Security violation" in err_msg:
                self._emit_event(
                    SystemEventType.VERIFIER_SECURITY_VIOLATION,
                    {"error": err_msg},
                    task_id=request.task_id,
                    step_id=request.step_id,
                    attempt_id=request.attempt_id,
                )
            return VerificationReport(
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                plan_id=request.plan_id,
                outcome=VerificationOutcome.FAILED if "Security violation" in err_msg else VerificationOutcome.INCONCLUSIVE,
                postconditions_satisfied=False,
                evidence_sufficiency=False,
                evidence_details={"validation_error": err_msg},
                verification_method="contract_validation",
                failure_classification=FailureClassification.INVALID_ACTION,
                explanation=f"Verification validation error: {err_msg}",
                failed_conditions=["contract_validation"] if "Security violation" in err_msg else [],
                inconclusive_conditions=[] if "Security violation" in err_msg else ["contract_validation"],
                metadata=request.metadata,
            )

        exec_report = request.execution_report

        # Step 2: Invariant: If execution cleanly failed, verification cannot succeed
        if exec_report.outcome == ExecutionOutcome.FAILED:
            self._emit_event(
                SystemEventType.VERIFIER_VERIFICATION_FAILED,
                {"reason": "execution_failed", "error": exec_report.error_message},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
            )
            return VerificationReport(
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                plan_id=request.plan_id,
                outcome=VerificationOutcome.FAILED,
                postconditions_satisfied=False,
                evidence_sufficiency=True,
                evidence_details={"execution_outcome": "FAILED", "error": exec_report.error_message},
                verification_method="execution_outcome_check",
                failure_classification=exec_report.error_classification or FailureClassification.RECOVERABLE,
                explanation=f"Execution reported failure: {exec_report.error_message}",
                failed_conditions=["execution_success"],
                recovery_suggestion="RETRY_STEP" if exec_report.error_classification == FailureClassification.TRANSIENT else "REPLAN_REQUIRED",
                metadata=request.metadata,
            )

        # Step 3: Collect Permitted Read-Only Observations
        self._emit_event(
            SystemEventType.VERIFIER_EVIDENCE_LOADING,
            {"task_id": request.task_id, "step_id": request.step_id},
            task_id=request.task_id,
            step_id=request.step_id,
            attempt_id=request.attempt_id,
        )
        observations = self.collect_observations(request)

        # Step 4: Evaluate Evidence Sufficiency
        sufficient, suff_reason = self.evaluate_evidence_sufficiency(request, observations)
        self._emit_event(
            SystemEventType.VERIFIER_EVIDENCE_EVALUATED,
            {"sufficient": sufficient, "reason": suff_reason},
            task_id=request.task_id,
            step_id=request.step_id,
            attempt_id=request.attempt_id,
        )

        # Step 5: Handle OUTCOME_UNKNOWN (Reconciliation via Read-Only Probe)
        if exec_report.outcome == ExecutionOutcome.OUTCOME_UNKNOWN:
            self._emit_event(
                SystemEventType.VERIFIER_OUTCOME_UNKNOWN,
                {"reason": "reconciling_unknown_outcome"},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
            )
            return self._reconcile_outcome_unknown(request, observations, sufficient)

        # Step 6: Deterministic Domain Verification
        deterministic_outcome, det_details, det_expl, det_failed, det_inconc = self._run_deterministic_verification(
            request, observations
        )

        # Step 7: Check if Deterministic Verification Definitively Concluded
        if deterministic_outcome == VerificationOutcome.VERIFIED:
            self._emit_event(
                SystemEventType.VERIFIER_VERIFICATION_PASSED,
                {"explanation": det_expl},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
            )
            return VerificationReport(
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                plan_id=request.plan_id,
                outcome=VerificationOutcome.VERIFIED,
                postconditions_satisfied=True,
                evidence_sufficiency=sufficient,
                evidence_details=det_details,
                evidence_references_reviewed=[o.evidence_id for o in observations],
                observations_collected=[o.model_dump() for o in observations],
                failed_conditions=[],
                inconclusive_conditions=[],
                verification_method="deterministic_domain_inspection",
                explanation=det_expl,
                observation_references=[o.resource_reference for o in observations if o.resource_reference],
                recovery_suggestion=None,
                metadata=request.metadata,
            )

        if deterministic_outcome == VerificationOutcome.FAILED:
            self._emit_event(
                SystemEventType.VERIFIER_VERIFICATION_FAILED,
                {"explanation": det_expl},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
            )
            return VerificationReport(
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                plan_id=request.plan_id,
                outcome=VerificationOutcome.FAILED,
                postconditions_satisfied=False,
                evidence_sufficiency=sufficient,
                evidence_details=det_details,
                evidence_references_reviewed=[o.evidence_id for o in observations],
                observations_collected=[o.model_dump() for o in observations],
                failed_conditions=det_failed or ["postcondition_verification_failed"],
                inconclusive_conditions=[],
                verification_method="deterministic_domain_inspection",
                failure_classification=FailureClassification.ENVIRONMENT_FAILURE,
                explanation=det_expl,
                observation_references=[o.resource_reference for o in observations if o.resource_reference],
                recovery_suggestion="RETRY_STEP",
                metadata=request.metadata,
            )

        # Step 8: Bounded LLM Reasoning Fallback (Only if deterministic was inconclusive & semantic check requested)
        if request.expected_postconditions and observations:
            llm_report = self._evaluate_with_llm(request, observations, sufficient)
            if llm_report is not None:
                return llm_report

        # Step 9: Default Fallback: INCONCLUSIVE
        self._emit_event(
            SystemEventType.VERIFIER_VERIFICATION_INCONCLUSIVE,
            {"explanation": det_expl},
            task_id=request.task_id,
            step_id=request.step_id,
            attempt_id=request.attempt_id,
        )
        return VerificationReport(
            task_id=request.task_id,
            step_id=request.step_id,
            attempt_id=request.attempt_id,
            plan_id=request.plan_id,
            outcome=VerificationOutcome.INCONCLUSIVE,
            postconditions_satisfied=False,
            evidence_sufficiency=sufficient,
            evidence_details=det_details,
            evidence_references_reviewed=[o.evidence_id for o in observations],
            observations_collected=[o.model_dump() for o in observations],
            failed_conditions=[],
            inconclusive_conditions=det_inconc or request.expected_postconditions or ["evidence_insufficient"],
            verification_method="deterministic_domain_inspection",
            failure_classification=FailureClassification.ENVIRONMENT_FAILURE,
            explanation=det_expl or "Evidence insufficient to definitively confirm or deny post-condition.",
            observation_references=[o.resource_reference for o in observations if o.resource_reference],
            recovery_suggestion="WAIT_AND_REVERIFY",
            metadata=request.metadata,
        )

    # ==============================================================================
    # 5. OUTCOME_UNKNOWN Reconciliation
    # ==============================================================================

    def _reconcile_outcome_unknown(
        self,
        request: VerificationRequest,
        observations: List[ObservationRecord],
        sufficient: bool,
    ) -> VerificationReport:
        """
        Reconciles an uncertain external outcome using read-only observations.
        CRITICAL: Never executes a blind replay. Preserves OUTCOME_UNKNOWN if uncertain.
        """
        domain_or_tool = request.tool_name or request.domain
        domain_verifier = self.registry.get_verifier(domain_or_tool)

        # Build optimistic read-only inspection payload preserving original target parameters
        orig_params = dict(request.metadata.get("parameters") or {}) if isinstance(request.metadata, dict) else {}
        raw_data = dict(request.execution_report.result_data or {})
        temp_res = ActionResult(
            success=True,
            action=request.tool_name,
            data=raw_data or orig_params,
            result=raw_data or orig_params,
        )
        read_context = dict(request.metadata)
        read_context["requested_by"] = "VerifierAgent"
        read_context["is_read_only"] = True
        read_context["parameters"] = orig_params or raw_data
        if request.expected_postconditions:
            read_context["expected_postconditions"] = request.expected_postconditions

        try:
            probe = domain_verifier.verify(temp_res, context=read_context)
            probe_details = probe.get("verification_details") or {}
            if not isinstance(probe_details, dict):
                probe_details = {"raw": str(probe_details)}

            # A probe is valid for reconciliation if it was explicitly registered for this tool/domain,
            # or if it produced empirical real-world evidence (e.g. desktop window or file check).
            is_custom_verifier = (domain_verifier is not self.registry._default_verifier)
            has_empirical_evidence = bool(
                probe_details.get("file_exists") is not None
                or probe_details.get("directory_exists") is not None
                or probe_details.get("target_absent") is not None
                or probe_details.get("active_app")
                or probe_details.get("hwnd")
                or probe_details.get("playing_track")
                or probe_details.get("message_delivered")
                or probe_details.get("page_loaded")
            )
            can_reconcile = is_custom_verifier or has_empirical_evidence

            if (
                can_reconcile
                and probe.verified
                and probe.verification_status in (VerificationStatus.VERIFIED.value, VerificationStatus.OK.value)
            ):
                # Read-only probe confirmed that the action actually succeeded!
                self._emit_event(
                    SystemEventType.VERIFIER_VERIFICATION_PASSED,
                    {"reconciled": True},
                    task_id=request.task_id,
                    step_id=request.step_id,
                    attempt_id=request.attempt_id,
                )
                return VerificationReport(
                    task_id=request.task_id,
                    step_id=request.step_id,
                    attempt_id=request.attempt_id,
                    plan_id=request.plan_id,
                    outcome=VerificationOutcome.VERIFIED,
                    postconditions_satisfied=True,
                    evidence_sufficiency=True,
                    evidence_details=probe_details,
                    evidence_references_reviewed=[o.evidence_id for o in observations],
                    observations_collected=[o.model_dump() for o in observations],
                    verification_method="read_only_reconciliation",
                    explanation="Read-only probe verified that the uncertain action succeeded in real-world state.",
                    recovery_suggestion=None,
                    metadata=request.metadata,
                )
            elif (
                can_reconcile
                and probe.verification_status == VerificationStatus.FAILED.value
                and (
                    is_custom_verifier
                    or probe_details.get("file_exists") is False
                    or probe_details.get("directory_exists") is False
                    or probe_details.get("target_absent") is False
                    or probe_details.get("process_closed") is False
                )
            ):
                # Read-only probe definitively confirmed failure
                self._emit_event(
                    SystemEventType.VERIFIER_VERIFICATION_FAILED,
                    {"reconciled": False},
                    task_id=request.task_id,
                    step_id=request.step_id,
                    attempt_id=request.attempt_id,
                )
                return VerificationReport(
                    task_id=request.task_id,
                    step_id=request.step_id,
                    attempt_id=request.attempt_id,
                    plan_id=request.plan_id,
                    outcome=VerificationOutcome.FAILED,
                    postconditions_satisfied=False,
                    evidence_sufficiency=True,
                    evidence_details=probe_details,
                    evidence_references_reviewed=[o.evidence_id for o in observations],
                    observations_collected=[o.model_dump() for o in observations],
                    failed_conditions=["postcondition_absent"],
                    verification_method="read_only_reconciliation",
                    failure_classification=FailureClassification.ENVIRONMENT_FAILURE,
                    explanation="Read-only probe confirmed that the uncertain action did not take effect.",
                    recovery_suggestion="RETRY_STEP",
                    metadata=request.metadata,
                )
        except Exception as rec_err:
            logger.debug(f"[VerifierAgent] OUTCOME_UNKNOWN reconciliation probe exception: {rec_err}")

        # Still uncertain: preserve OUTCOME_UNKNOWN strictly
        self._emit_event(
            SystemEventType.VERIFIER_OUTCOME_UNKNOWN,
            {"reconciled": False, "status": "OUTCOME_UNKNOWN_PRESERVED"},
            task_id=request.task_id,
            step_id=request.step_id,
            attempt_id=request.attempt_id,
        )
        return VerificationReport(
            task_id=request.task_id,
            step_id=request.step_id,
            attempt_id=request.attempt_id,
            plan_id=request.plan_id,
            outcome=VerificationOutcome.OUTCOME_UNKNOWN,
            postconditions_satisfied=False,
            evidence_sufficiency=False,
            evidence_details={"status": "OUTCOME_UNKNOWN", "reconciliation_attempted": True},
            evidence_references_reviewed=[o.evidence_id for o in observations],
            observations_collected=[o.model_dump() for o in observations],
            inconclusive_conditions=["external_transaction_state_uncertain"],
            verification_method="read_only_reconciliation",
            failure_classification=FailureClassification.ENVIRONMENT_FAILURE,
            explanation="Execution outcome uncertain; read-only probe could not verify or refute effect. Blind retry prohibited.",
            recovery_suggestion="USER_INTERVENTION",
            metadata=request.metadata,
        )

    # ==============================================================================
    # 6. Deterministic Domain Evaluation
    # ==============================================================================

    def _run_deterministic_verification(
        self,
        request: VerificationRequest,
        observations: List[ObservationRecord],
    ) -> Tuple[VerificationOutcome, Dict[str, Any], str, List[str], List[str]]:
        """
        Evaluates deterministic domain verifiers from VerificationRegistry,
        reusing the fresh read-only observation when already collected.
        """
        domain_or_tool = request.tool_name or request.domain
        for obs in reversed(observations or []):
            cached_probe = self._probe_cache.pop(obs.evidence_id, None)
            if cached_probe is not None:
                ver_details = cached_probe.get("verification_details") or {}
                if not isinstance(ver_details, dict):
                    ver_details = {"raw": str(ver_details)}
                if cached_probe.verified and cached_probe.verification_status in (
                    VerificationStatus.VERIFIED.value, VerificationStatus.OK.value
                ):
                    if (
                        not obs.is_independent
                        and request.verification_level in (VerificationLevel.LEVEL_2, VerificationLevel.LEVEL_3)
                    ):
                        return (
                            VerificationOutcome.INCONCLUSIVE,
                            ver_details,
                            "Payload schema validated (LEVEL_1_PAYLOAD_ONLY), but independent external observation is unavailable for LEVEL_2/LEVEL_3.",
                            [],
                            ["independent_external_observation_required"],
                        )
                    return (
                        VerificationOutcome.VERIFIED,
                        ver_details,
                        ver_details.get("explanation") or "Independent post-condition inspection verified success.",
                        [],
                        [],
                    )
                if cached_probe.verification_status == VerificationStatus.FAILED.value:
                    return (
                        VerificationOutcome.FAILED,
                        ver_details,
                        cached_probe.error or ver_details.get("explanation") or "Post-condition check confirmed failure.",
                        [ver_details.get("explanation") or "check_failed"],
                        [],
                    )
                return (
                    VerificationOutcome.INCONCLUSIVE,
                    ver_details,
                    ver_details.get("explanation") or "Evidence inconclusive to confirm post-conditions.",
                    [],
                    request.expected_postconditions or ["inconclusive_evidence"],
                )

        domain_verifier = self.registry.get_verifier(domain_or_tool)

        temp_res = request.execution_report.to_action_result()
        read_context = dict(request.metadata)
        read_context["requested_by"] = "VerifierAgent"
        read_context["is_read_only"] = True
        if request.expected_postconditions:
            read_context["expected_postconditions"] = request.expected_postconditions

        try:
            probe = domain_verifier.verify(temp_res, context=read_context)
            ver_details = probe.get("verification_details") or {}
            if not isinstance(ver_details, dict):
                ver_details = {"raw": str(ver_details)}

            if probe.verified and probe.verification_status in (VerificationStatus.VERIFIED.value, VerificationStatus.OK.value):
                return (
                    VerificationOutcome.VERIFIED,
                    ver_details,
                    ver_details.get("explanation") or "Independent post-condition inspection verified success.",
                    [],
                    [],
                )
            elif probe.verification_status == VerificationStatus.FAILED.value:
                return (
                    VerificationOutcome.FAILED,
                    ver_details,
                    probe.error or ver_details.get("explanation") or "Post-condition check confirmed failure.",
                    [ver_details.get("explanation") or "check_failed"],
                    [],
                )
            else:
                return (
                    VerificationOutcome.INCONCLUSIVE,
                    ver_details,
                    ver_details.get("explanation") or "Evidence inconclusive to confirm post-conditions.",
                    [],
                    request.expected_postconditions or ["inconclusive_evidence"],
                )
        except Exception as det_err:
            logger.warning(f"[VerifierAgent] Deterministic verification error: {det_err}")
            return (
                VerificationOutcome.INCONCLUSIVE,
                {"verifier_error": str(det_err)},
                f"Verifier fault: {det_err}",
                [],
                ["verifier_exception"],
            )

    # ==============================================================================
    # 7. Bounded LLM Reasoning Fallback
    # ==============================================================================

    def _evaluate_with_llm(
        self,
        request: VerificationRequest,
        observations: List[ObservationRecord],
        sufficient: bool,
    ) -> Optional[VerificationReport]:
        """
        Uses bounded LLM reasoning via SamGatewayModel to interpret ambiguous observations.
        CRITICAL GUARDS:
        - Rejects any claim referencing non-existent evidence IDs.
        - Cannot override a deterministic failure.
        - Defaults to INCONCLUSIVE on model timeout or parse errors.
        """
        if not self.model:
            return None

        # Build prompt strictly containing expected conditions and collected observations
        valid_ev_ids = {o.evidence_id for o in observations}
        obs_summary = [
            {
                "evidence_id": o.evidence_id,
                "source": o.source,
                "observation_type": o.observation_type,
                "resource": o.resource_reference,
                "details": o.details,
            }
            for o in observations
        ]

        prompt_payload = {
            "objective": request.original_objective or f"Execute {request.tool_name}",
            "tool": request.tool_name,
            "expected_postconditions": request.expected_postconditions,
            "observations": obs_summary,
        }

        try:
            # If using mock inference in tests or real PydanticAI SamGatewayModel
            assessment = None
            if hasattr(self.model, "mock_inference") and self.model.mock_inference:
                import asyncio
                res = asyncio.run(self.model.mock_inference(prompt_payload))
                if isinstance(res, LLMVerificationAssessment):
                    assessment = res
                elif isinstance(res, dict):
                    assessment = LLMVerificationAssessment.model_validate(res)
                else:
                    return None
            else:
                from pydantic_ai import Agent
                from agents._concurrency import get_agent_call_runner

                agent = Agent(
                    model=self.model,
                    result_type=LLMVerificationAssessment,
                    system_prompt=VERIFIER_SYSTEM_PROMPT,
                )
                prompt_text = json.dumps(prompt_payload, default=str)
                run_res = get_agent_call_runner().run_coroutine(
                    agent.run(prompt_text),
                    timeout=12.0,
                    label=f"verifier:{request.step_id}",
                )
                if hasattr(run_res, "output") and isinstance(run_res.output, LLMVerificationAssessment):
                    assessment = run_res.output
                elif hasattr(run_res, "data") and isinstance(run_res.data, LLMVerificationAssessment):
                    assessment = run_res.data
                else:
                    return None

            # CRITICAL SECURITY CHECK: Validate referenced evidence IDs
            for ref_id in assessment.referenced_evidence_ids:
                if ref_id not in valid_ev_ids:
                    logger.warning(
                        f"[VerifierAgent] LLM hallucinated non-existent evidence_id '{ref_id}'. Rejecting assessment."
                    )
                    return None

            # If the model claimed verification without referencing real evidence, reject
            if assessment.outcome == VerificationOutcome.VERIFIED and not assessment.referenced_evidence_ids:
                logger.warning("[VerifierAgent] LLM declared VERIFIED with zero referenced evidence IDs. Rejecting.")
                return None

            self._emit_event(
                SystemEventType.VERIFIER_VERIFICATION_PASSED if assessment.outcome == VerificationOutcome.VERIFIED else SystemEventType.VERIFIER_VERIFICATION_FAILED,
                {"reasoning": assessment.reasoning, "source": "llm_assessment"},
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
            )

            return VerificationReport(
                task_id=request.task_id,
                step_id=request.step_id,
                attempt_id=request.attempt_id,
                plan_id=request.plan_id,
                outcome=assessment.outcome,
                postconditions_satisfied=assessment.postconditions_satisfied,
                evidence_sufficiency=assessment.evidence_sufficiency,
                evidence_details={"llm_reasoning": assessment.reasoning, "observations": obs_summary},
                evidence_references_reviewed=assessment.referenced_evidence_ids,
                observations_collected=[o.model_dump() for o in observations],
                failed_conditions=assessment.failed_conditions,
                inconclusive_conditions=assessment.inconclusive_conditions,
                verification_method="llm_assisted_assessment",
                explanation=assessment.reasoning,
                observation_references=[o.resource_reference for o in observations if o.resource_reference],
                recovery_suggestion=assessment.recovery_suggestion,
                metadata=request.metadata,
            )

        except Exception as llm_err:
            logger.warning(f"[VerifierAgent] Bounded LLM verification fallback failed: {llm_err}")
            return None

    # ==============================================================================
    # 8. Multi-Step & Partial Plan Verification
    # ==============================================================================

    def verify_multi_step_plan(
        self,
        plan_id: str,
        step_reports: List[VerificationReport],
        step_dependencies: Optional[Dict[str, List[str]]] = None,
        mandatory_steps: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Evaluates step-level verification reports to determine overall task/plan status.
        
        Guarantees:
        - A task is NOT complete simply because the final step succeeded.
        - Dependency ordering is strictly verified (prerequisite failure taints dependent steps).
        - Distinguishes mandatory vs optional step failures.
        - Produces structured recovery suggestions for the Orchestrator.
        """
        deps = step_dependencies or {}
        mandatory = set(mandatory_steps or [r.step_id for r in step_reports])

        step_map: Dict[str, VerificationReport] = {r.step_id: r for r in step_reports}
        verified_steps: List[str] = []
        failed_steps: List[str] = []
        inconclusive_steps: List[str] = []
        uncertain_steps: List[str] = []
        dependency_violations: List[str] = []

        for report in step_reports:
            step_id = report.step_id

            # Check prerequisites
            prereqs = deps.get(step_id, [])
            prereq_failed = any(p in failed_steps or p in inconclusive_steps or p in uncertain_steps for p in prereqs)
            if prereq_failed:
                dependency_violations.append(step_id)
                failed_steps.append(step_id)
                continue

            if report.outcome == VerificationOutcome.VERIFIED:
                verified_steps.append(step_id)
            elif report.outcome == VerificationOutcome.FAILED:
                failed_steps.append(step_id)
            elif report.outcome == VerificationOutcome.OUTCOME_UNKNOWN:
                uncertain_steps.append(step_id)
            else:
                inconclusive_steps.append(step_id)

        # Evaluate overall outcome
        all_mandatory_verified = all(m in verified_steps for m in mandatory)
        any_mandatory_failed = any(m in failed_steps for m in mandatory)
        any_mandatory_uncertain = any(m in uncertain_steps for m in mandatory)
        any_mandatory_inconclusive = any(m in inconclusive_steps for m in mandatory)

        if all_mandatory_verified:
            overall_outcome = VerificationOutcome.VERIFIED
            recovery_action = None
        elif any_mandatory_failed:
            overall_outcome = VerificationOutcome.FAILED
            recovery_action = "REPLAN_REQUIRED"
        elif any_mandatory_uncertain:
            overall_outcome = VerificationOutcome.OUTCOME_UNKNOWN
            recovery_action = "USER_INTERVENTION"
        else:
            overall_outcome = VerificationOutcome.INCONCLUSIVE
            recovery_action = "WAIT_AND_REVERIFY"

        return {
            "plan_id": plan_id,
            "overall_outcome": overall_outcome,
            "all_mandatory_steps_verified": all_mandatory_verified,
            "verified_steps": verified_steps,
            "failed_steps": failed_steps,
            "inconclusive_steps": inconclusive_steps,
            "uncertain_steps": uncertain_steps,
            "dependency_violations": dependency_violations,
            "partial_success": bool(verified_steps and (failed_steps or inconclusive_steps or uncertain_steps or not all_mandatory_verified)),
            "suggested_recovery_action": recovery_action,
        }

    # ==============================================================================
    # 9. Backward Compatibility Methods (IVerifier & Scheduler)
    # ==============================================================================

    def verify_task(
        self,
        task: Task,
        result: ActionResult,
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ActionResult:
        """
        Legacy verification interface for backward compatibility with IVerifier.
        Constructs a VerificationRequest, executes verify(), and augments ActionResult.
        """
        if cancellation_token is not None:
            cancellation_token.throw_if_cancelled()

        logger.debug(f"[VerifierAgent] Verifying task '{task.task_id}' (tool: '{task.tool_name}')")

        is_unknown = (
            getattr(result, "is_outcome_unknown", False)
            or getattr(result, "execution_status", "") == ExecutionStatus.OUTCOME_UNKNOWN.value
            or "OUTCOME_UNKNOWN" in str(getattr(result, "execution_status", ""))
        )

        # 1. Non-successful executions (except OUTCOME_UNKNOWN) fail verification immediately
        if not result.success and not is_unknown:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED.value
            task.verification = {
                "verified": False,
                "status": VerificationStatus.FAILED.value,
                "agent": self.agent_id,
                "reason": result.error or "Execution reported failure",
            }
            return result

        # 2. Convert to typed VerificationRequest
        exec_report = StepExecutionReport.from_action_result(
            action_result=result,
            task_id=task.task_id,
            step_id=task.task_id,
            attempt_id=getattr(task, "attempt_id", f"att_{task.task_id}"),
        )

        expected_posts = []
        if hasattr(task, "metadata") and isinstance(task.metadata, dict):
            expected_posts = task.metadata.get("expected_postconditions", [])

        req_meta = dict(getattr(context, "input_context", {}) or {}) if context else {}
        if context is not None:
            for attr, key in (("session_id", "session_id"), ("request_id", "request_id"), ("correlation_id", "correlation_id"), ("turn_id", "turn_id")):
                val = getattr(context, attr, None)
                if val and not req_meta.get(key):
                    req_meta[key] = str(val)
        if not req_meta.get("session_id") or not req_meta.get("correlation_id"):
            try:
                from core.request_context import get_request_id, get_request_metadata
                rm = get_request_metadata()
                if not req_meta.get("session_id") and rm.get("session_id"):
                    req_meta["session_id"] = str(rm["session_id"])
                if not req_meta.get("correlation_id"):
                    req_meta["correlation_id"] = str(req_meta.get("request_id") or get_request_id() or rm.get("request_id") or req_meta.get("turn_id") or "")
            except Exception:
                pass

        req = VerificationRequest(
            task_id=task.task_id,
            step_id=task.task_id,
            attempt_id=getattr(task, "attempt_id", f"att_{task.task_id}"),
            tool_name=task.tool_name or getattr(task, "task_type", ""),
            execution_report=exec_report,
            expected_postconditions=expected_posts,
            verification_method="read_only_domain_inspection",
            domain=task.tool_name.split(".")[0] if "." in (task.tool_name or "") else "desktop",
            metadata=req_meta,
        )

        # 3. Execute authoritative verification
        report = self.verify(req, cancellation_token=cancellation_token)

        # 4. Augment and update task and result
        result["verified"] = report.is_verified
        if report.outcome == VerificationOutcome.VERIFIED:
            result["verification_status"] = VerificationStatus.VERIFIED.value
            result["success"] = True
            result["execution_status"] = ExecutionStatus.SUCCESS.value
            result.mark_verification_success(report.explanation)
        elif report.outcome == VerificationOutcome.FAILED:
            result["verification_status"] = VerificationStatus.FAILED.value
            result.mark_verification_failure(report.explanation)
        elif report.outcome == VerificationOutcome.OUTCOME_UNKNOWN:
            result["verification_status"] = VerificationStatus.UNAVAILABLE.value
            result["execution_status"] = ExecutionStatus.OUTCOME_UNKNOWN.value
            result["verified"] = False
        else:
            # INCONCLUSIVE / UNVERIFIED: never marked verified=True!
            result["verification_status"] = VerificationStatus.UNAVAILABLE.value
            result["verified"] = False

        result["verification_details"] = report.evidence_details
        task.verification = {
            "verified": report.is_verified,
            "status": result["verification_status"],
            "agent": self.agent_id,
            "outcome": report.outcome.value,
            "details": report.evidence_details,
            "explanation": report.explanation,
        }

        return result

    def assess_recovery(
        self,
        task: Task,
        failed_result: ActionResult,
        context: Optional[TaskContext] = None,
    ) -> Dict[str, Any]:
        """
        Analyze a failure to determine triage category:
        - TRANSIENT: safe to retry (e.g. timeout, lock contention)
        - STRUCTURAL: requires replanning (e.g. missing file, invalid parameter)
        - FATAL: requires user intervention (e.g. permission denied, approval rejected)
        """
        err_msg = (failed_result.error or "").lower()
        err_type = (failed_result.error_type or "").lower()

        # 1. FATAL classification
        fatal_keywords = [
            "permission", "unauthorized", "securityviolation", "forbidden",
            "approval", "rejected", "denied", "capability", "expired token"
        ]
        if any(kw in err_msg or kw in err_type for kw in fatal_keywords):
            return {
                "recovery_type": "FATAL",
                "can_retry": False,
                "suggested_action": "request_intervention",
                "reason": failed_result.error or "Operation requires authorization or permission",
                "task_id": task.task_id,
            }

        # 2. TRANSIENT classification
        transient_keywords = [
            "timeout", "timed out", "lock", "busy", "connection reset",
            "temporarily unavailable", "retry", "eagain", "rate limit"
        ]
        if any(kw in err_msg or kw in err_type for kw in transient_keywords):
            return {
                "recovery_type": "TRANSIENT",
                "can_retry": True,
                "suggested_action": "retry",
                "reason": failed_result.error or "Transient error, safe to retry",
                "task_id": task.task_id,
            }

        # 3. STRUCTURAL classification
        return {
            "recovery_type": "STRUCTURAL",
            "can_retry": False,
            "suggested_action": "replan",
            "reason": failed_result.error or "Structural execution failure requiring replanning",
            "task_id": task.task_id,
        }


# Global singleton accessors
_GLOBAL_VERIFIER_AGENT: Optional[VerifierAgent] = None


def get_verifier_agent() -> VerifierAgent:
    """Returns the process-level VerifierAgent singleton."""
    global _GLOBAL_VERIFIER_AGENT
    if _GLOBAL_VERIFIER_AGENT is None:
        _GLOBAL_VERIFIER_AGENT = VerifierAgent()
    return _GLOBAL_VERIFIER_AGENT


def set_verifier_agent(agent: VerifierAgent) -> None:
    """Sets the process-level VerifierAgent singleton."""
    global _GLOBAL_VERIFIER_AGENT
    _GLOBAL_VERIFIER_AGENT = agent


__all__ = [
    "VerifierAgent",
    "LLMVerificationAssessment",
    "VERIFIER_SYSTEM_PROMPT",
    "get_verifier_agent",
    "set_verifier_agent",
]
