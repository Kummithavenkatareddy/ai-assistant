"""
Verifier Agent Verification Contracts and Invariants for Sam V2 Multi-Agent Architecture.
contracts/agents/verification.py

Defines:
1. VerificationOutcome: authoritative verification outcome states (VERIFIED, FAILED, INCONCLUSIVE, OUTCOME_UNKNOWN, UNVERIFIED).
2. VerificationLevel: policy-driven verification rigor levels (LEVEL_0 to LEVEL_3).
3. ObservationRecord: structured, traceable read-only observation provenance.
4. VerificationRequest: input criteria for independent read-only post-condition verification.
5. VerificationReport: structured outcome report with postcondition checks, evidence sufficiency, and recovery triage.
6. Bidirectional compatibility with contracts.action_result.ActionResult and VerificationStatus.
7. Security Invariants:
   - Verifier NEVER executes write-capable actions.
   - Verifier NEVER accepts the Executor's self-reported success as evidence.
   - Absence of evidence (INCONCLUSIVE/UNVERIFIED) is strictly distinguished from evidence of failure (FAILED).
   - Caller-supplied confirmation or bypass flags are strictly rejected.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, field_validator, model_validator

from contracts.action_result import ActionResult, VerificationStatus
from contracts.agents.execution import StepExecutionReport
from contracts.task_state import FailureClassification


class VerificationOutcome(str, Enum):
    """
    Authoritative verification outcome states.
    - VERIFIED: Ground truth independently confirmed post-conditions.
    - FAILED: Ground truth confirmed post-conditions were NOT satisfied.
    - INCONCLUSIVE: Observation tools could not confirm or deny (e.g. timeout reading UI).
    - OUTCOME_UNKNOWN: External operation may have occurred, but outcome cannot currently be established.
    - UNVERIFIED: No domain verifier available or verification skipped.
    """
    VERIFIED = "VERIFIED"
    FAILED = "FAILED"
    INCONCLUSIVE = "INCONCLUSIVE"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"
    UNVERIFIED = "UNVERIFIED"


class VerificationLevel(str, Enum):
    """
    Policy-driven verification level based on operation risk:
    - LEVEL_0: No independent verification required (informational / read-only).
    - LEVEL_1: Basic postcondition verification.
    - LEVEL_2: Independent read-only state verification (default for state mutations).
    - LEVEL_3: Strong external/cryptographic evidence for critical/high-impact operations.
    """
    LEVEL_0 = "LEVEL_0"
    LEVEL_1 = "LEVEL_1"
    LEVEL_2 = "LEVEL_2"
    LEVEL_3 = "LEVEL_3"


# Mapping between VerificationOutcome and legacy VerificationStatus
OUTCOME_TO_STATUS_MAP: Dict[VerificationOutcome, VerificationStatus] = {
    VerificationOutcome.VERIFIED: VerificationStatus.VERIFIED,
    VerificationOutcome.FAILED: VerificationStatus.FAILED,
    VerificationOutcome.INCONCLUSIVE: VerificationStatus.UNAVAILABLE,
    VerificationOutcome.OUTCOME_UNKNOWN: VerificationStatus.UNAVAILABLE,
    VerificationOutcome.UNVERIFIED: VerificationStatus.NOT_APPLICABLE,
}

STATUS_TO_OUTCOME_MAP: Dict[VerificationStatus, VerificationOutcome] = {
    VerificationStatus.OK: VerificationOutcome.VERIFIED,
    VerificationStatus.VERIFIED: VerificationOutcome.VERIFIED,
    VerificationStatus.FAILED: VerificationOutcome.FAILED,
    VerificationStatus.UNAVAILABLE: VerificationOutcome.INCONCLUSIVE,
    VerificationStatus.DELIVERY_UNVERIFIED: VerificationOutcome.UNVERIFIED,
    VerificationStatus.NOT_APPLICABLE: VerificationOutcome.UNVERIFIED,
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ObservationRecord(BaseModel):
    """
    Granular, traceable observation collected by the Verifier.
    """
    evidence_id: str = Field(default_factory=lambda: f"ev_{uuid.uuid4().hex[:8]}", description="Unique evidence ID")
    task_id: str = Field(..., description="Canonical task ID")
    step_id: str = Field(..., description="Step ID")
    attempt_id: str = Field(..., description="Attempt ID")
    source: str = Field(..., description="Source tool or verifier name")
    timestamp_utc: float = Field(default_factory=time.time, description="Collection epoch timestamp")
    resource_reference: str = Field(default="", description="Target path, URL, hwnd, or handle")
    observation_type: str = Field(default="read_only_inspection", description="Type of observation")
    content_digest: str = Field(default="", description="SHA-256 hash or summary digest of observed state")
    is_independent: bool = Field(default=True, description="True if collected independently from executor")
    status: str = Field(default="TRUSTED", description="TRUSTED, UNTRUSTED, STALE, or UNAVAILABLE")
    details: Dict[str, Any] = Field(default_factory=dict, description="Raw observation details")

    model_config = {
        "extra": "ignore",
        "frozen": False,
        "populate_by_name": True,
    }


class VerificationRequest(BaseModel):
    """
    Input specification for the Verifier Agent to perform independent ground truth inspection.
    """
    task_id: str = Field(..., description="Canonical task identifier")
    step_id: str = Field(..., description="Step identifier")
    attempt_id: str = Field(..., description="Attempt identifier of the execution")
    tool_name: str = Field(..., description="Tool that was executed")
    execution_report: StepExecutionReport = Field(..., description="Execution report to verify")
    plan_id: str = Field(default="plan_default", description="Associated plan identifier")
    plan_version: str = Field(default="1.0.0", description="Associated plan version")
    original_objective: str = Field(default="", description="Original task objective or goal description")
    expected_postconditions: List[str] = Field(default_factory=list, description="Target post-conditions to verify")
    verification_method: str = Field(default="read_only_inspection", description="Method/strategy for verification")
    verification_level: VerificationLevel = Field(default=VerificationLevel.LEVEL_2, description="Required verification level")
    domain: str = Field(default="general", description="Verification domain (browser, desktop, spotify, filesystem, etc.)")
    evidence_references: List[Dict[str, Any]] = Field(default_factory=list, description="Evidence references from executor report")
    required_resources: List[str] = Field(default_factory=list, description="Relevant resource identifiers")
    deadline: Optional[float] = Field(default=None, description="Absolute verification deadline epoch")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Contextual verification metadata")

    model_config = {
        "extra": "forbid",
        "frozen": False,
        "populate_by_name": True,
    }

    @field_validator("metadata")
    @classmethod
    def reject_untrusted_caller_flags(cls, v: Dict[str, Any]) -> Dict[str, Any]:
        """SECURITY INVARIANT: Reject caller-supplied approval or verification bypass flags."""
        forbidden_flags = {
            "bypass_approval", "confirmed", "_confirmed", "approved", "is_confirmed",
            "force_verified", "skip_verification"
        }
        for k in v.keys():
            if k in forbidden_flags:
                raise ValueError(
                    f"Security violation: Caller supplied forbidden parameter '{k}' in verification request metadata."
                )
        return v


class VerificationReport(BaseModel):
    """
    Authoritative report produced after independent verification.
    """
    task_id: str = Field(..., description="Canonical task identifier")
    step_id: str = Field(..., description="Step identifier")
    attempt_id: str = Field(..., description="Attempt identifier")
    plan_id: str = Field(default="plan_default", description="Plan identifier")
    outcome: VerificationOutcome = Field(..., description="Explicit outcome (VERIFIED, FAILED, INCONCLUSIVE, OUTCOME_UNKNOWN, UNVERIFIED)")
    postconditions_satisfied: bool = Field(default=False, description="Whether required postconditions were satisfied")
    evidence_sufficiency: bool = Field(default=False, description="Whether collected evidence is sufficient")
    evidence_details: Dict[str, Any] = Field(default_factory=dict, description="Empirical evidence details observed")
    evidence_references_reviewed: List[str] = Field(default_factory=list, description="Evidence references reviewed")
    observations_collected: List[Dict[str, Any]] = Field(default_factory=list, description="Observations collected by verifier")
    failed_conditions: List[str] = Field(default_factory=list, description="Specific postconditions that failed")
    inconclusive_conditions: List[str] = Field(default_factory=list, description="Postconditions that were inconclusive")
    verification_method: str = Field(default="inspection", description="Method employed")
    evaluated_at_utc: str = Field(default_factory=_utc_now_iso, description="UTC ISO evaluation timestamp")
    failure_classification: Optional[FailureClassification] = Field(
        default=None,
        description="Failure taxonomy if verification determined step failure"
    )
    explanation: str = Field(default="", description="Human/orchestrator-readable rationale")
    observation_references: List[str] = Field(
        default_factory=list,
        description="References to screenshots, element IDs, DOM hashes, or observation records"
    )
    recovery_suggestion: Optional[str] = Field(default=None, description="Suggested recovery category for orchestrator")
    verifier_identity: str = Field(default="VerifierAgent:1.0.0", description="Verifier identity and version")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Telemetry metadata")

    model_config = {
        "extra": "forbid",
        "frozen": False,
        "populate_by_name": True,
    }

    @property
    def is_verified(self) -> bool:
        """Returns True if and only if outcome is strictly VERIFIED."""
        return self.outcome == VerificationOutcome.VERIFIED

    def to_dict(self) -> Dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=False)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> VerificationReport:
        return cls.model_validate(data)

    def to_action_result(self, base_result: Optional[ActionResult] = None) -> ActionResult:
        """Augments or creates an ActionResult reflecting verification outcome."""
        res = base_result if base_result is not None else ActionResult(success=self.is_verified)
        res["verified"] = self.is_verified
        res["verification_status"] = OUTCOME_TO_STATUS_MAP.get(self.outcome, VerificationStatus.NOT_APPLICABLE).value
        res["verification_details"] = {
            "evidence": self.evidence_details,
            "explanation": self.explanation,
            "observation_references": self.observation_references,
            "evaluated_at_utc": self.evaluated_at_utc,
            "outcome": self.outcome.value,
            "postconditions_satisfied": self.postconditions_satisfied,
            "evidence_sufficiency": self.evidence_sufficiency,
            "failed_conditions": self.failed_conditions,
            "inconclusive_conditions": self.inconclusive_conditions,
            "recovery_suggestion": self.recovery_suggestion,
        }
        if self.outcome == VerificationOutcome.FAILED:
            res.mark_verification_failure(self.explanation or "Verification post-condition check failed")
        elif self.outcome == VerificationOutcome.VERIFIED:
            res.mark_verification_success(self.explanation or "Post-conditions verified")

        return res

    @classmethod
    def from_action_result(
        cls,
        action_result: ActionResult,
        task_id: str,
        step_id: str,
        attempt_id: str,
    ) -> VerificationReport:
        """Adapts legacy ActionResult verification fields into a VerificationReport."""
        raw_status = action_result.get("verification_status")
        if isinstance(raw_status, VerificationStatus):
            outcome = STATUS_TO_OUTCOME_MAP.get(raw_status, VerificationOutcome.UNVERIFIED)
        elif raw_status == "VERIFIED" or action_result.get("verified") is True:
            outcome = VerificationOutcome.VERIFIED
        elif raw_status == "FAILED" or action_result.get("verified") is False:
            outcome = VerificationOutcome.FAILED
        elif raw_status in ("UNAVAILABLE", "TIMEOUT"):
            outcome = VerificationOutcome.INCONCLUSIVE
        elif raw_status == "OUTCOME_UNKNOWN" or action_result.get("execution_status") == "OUTCOME_UNKNOWN":
            outcome = VerificationOutcome.OUTCOME_UNKNOWN
        else:
            outcome = VerificationOutcome.UNVERIFIED

        verif_details = dict(action_result.get("verification_details", {}))
        evidence = verif_details.get("evidence", verif_details)
        explanation = verif_details.get("explanation", action_result.get("error", ""))
        obs_refs = verif_details.get("observation_references", [])
        post_sat = verif_details.get("postconditions_satisfied", outcome == VerificationOutcome.VERIFIED)
        ev_suff = verif_details.get("evidence_sufficiency", outcome in (VerificationOutcome.VERIFIED, VerificationOutcome.FAILED))

        return cls(
            task_id=task_id,
            step_id=step_id,
            attempt_id=attempt_id,
            outcome=outcome,
            postconditions_satisfied=post_sat,
            evidence_sufficiency=ev_suff,
            evidence_details=evidence if isinstance(evidence, dict) else {"raw": str(evidence)},
            verification_method=verif_details.get("method", "legacy_verifier"),
            failure_classification=None,
            explanation=explanation,
            observation_references=obs_refs if isinstance(obs_refs, list) else [],
            metadata=dict(action_result.get("metadata", {})),
        )


__all__ = [
    "VerificationOutcome",
    "VerificationLevel",
    "ObservationRecord",
    "OUTCOME_TO_STATUS_MAP",
    "STATUS_TO_OUTCOME_MAP",
    "VerificationRequest",
    "VerificationReport",
]
