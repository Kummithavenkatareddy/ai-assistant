"""
Executor Agent Execution Contracts and Outcome Invariants for Sam V2 Multi-Agent Architecture.
contracts/agents/execution.py

Defines:
1. StepExecutionRequest: bounded execution input dispatched to the Executor Agent.
2. StepExecutionReport: structured outcome report with explicit distinction between
   SUCCEEDED, FAILED, and OUTCOME_UNKNOWN.
3. Bidirectional compatibility with contracts.action_schema.ToolCallRequest and contracts.action_result.ActionResult.
4. Security Invariant: Execution parameters derived by the Executor must still pass through
   AgentHarness -> ToolCallingLayer -> ApprovalManager before invoking OS tools.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, field_validator, model_validator

from contracts.action_result import ActionResult, ExecutionStatus
from contracts.action_schema import ToolCallRequest
from contracts.task_state import FailureClassification


class ExecutionOutcome(str, Enum):
    """
    Explicit execution outcome states.
    CRITICAL: OUTCOME_UNKNOWN must NEVER be collapsed into FAILED or SUCCEEDED,
    and WAITING_FOR_CONFIRMATION must NEVER be collapsed into FAILED.
    """
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"
    WAITING_FOR_CONFIRMATION = "WAITING_FOR_CONFIRMATION"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


_FORBIDDEN_CALLER_FLAGS = frozenset({
    "bypass_approval",
    "confirmed",
    "_confirmed",
    "approved",
    "is_confirmed",
    "is_approved",
    "bypass_permission",
    "skip_confirmation",
    "trusted_override",
    "force_safe",
    "_resolved_identity",
    "pre_resolved_identity",
    "_recipient_validated",
})

_FORBIDDEN_META_FLAGS = _FORBIDDEN_CALLER_FLAGS | frozenset({
    "tool_verified",
    "tool_reported_verified",
    "assume_verified",
    "force_verified",
    "trust_execution",
    "skip_verification",
    "bypass_verification",
})


def _find_forbidden_key(obj: Any, forbidden: frozenset[str], depth: int = 6) -> Optional[str]:
    if depth <= 0:
        raise ValueError("Security violation: Nested mapping exceeds security validation depth")
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in forbidden and (bool(v) or kl in (
                "bypass_approval", "confirmed", "_confirmed", "approved",
                "is_confirmed", "tool_verified", "tool_reported_verified",
            )):
                return str(k)
            if isinstance(v, (dict, list, tuple)):
                hit = _find_forbidden_key(v, forbidden, depth - 1)
                if hit:
                    return hit
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            if isinstance(item, (dict, list, tuple)):
                hit = _find_forbidden_key(item, forbidden, depth - 1)
                if hit:
                    return hit
    return None


class StepExecutionRequest(BaseModel):
    """
    Bounded step execution specification assigned to the Executor Agent.
    """
    task_id: str = Field(..., description="Canonical task identifier")
    step_id: str = Field(..., description="Target step identifier within the plan")
    attempt_id: str = Field(default_factory=lambda: f"exec_{uuid.uuid4().hex[:8]}", description="Execution attempt ID")
    plan_id: str = Field(default="plan_default", description="Associated plan identifier")
    plan_version: str = Field(default="1.0.0", description="Associated plan version")
    tool_name: str = Field(..., description="Authoritative tool identifier to invoke")
    parameters: Dict[str, Any] = Field(default_factory=dict, description="Derived tool arguments")
    prerequisite_outputs: Dict[str, Any] = Field(
        default_factory=dict,
        description="Outputs from prior dependent steps for parameter resolution"
    )
    context_boundaries: Dict[str, Any] = Field(
        default_factory=dict,
        description="Scoped execution context (e.g. timeout, active tab, working directory)"
    )
    required_permission: Optional[str] = Field(default=None, description="Required permission level")
    required_resources: List[str] = Field(default_factory=list, description="Required resource identifiers")
    observation_ref: Optional[str] = Field(default=None, description="Relevant observation reference")
    timeout_seconds: float = Field(default=30.0, ge=1.0, description="Execution timeout in seconds")
    cancellation_deadline: Optional[float] = Field(default=None, description="Absolute epoch timestamp deadline")
    session_id: str = Field(default="default_session", description="Session identifier")
    correlation_id: str = Field(default_factory=lambda: f"corr_{uuid.uuid4().hex[:10]}", description="Tracing ID")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Execution metadata")

    model_config = {
        "extra": "forbid",
        "frozen": False,
        "populate_by_name": True,
    }

    @field_validator("parameters")
    @classmethod
    def reject_untrusted_caller_flags(cls, v: Dict[str, Any]) -> Dict[str, Any]:
        """SECURITY INVARIANT: Reject any caller-supplied approval, provenance, or verification bypass flags (including nested)."""
        hit = _find_forbidden_key(v, _FORBIDDEN_META_FLAGS)
        if hit:
            raise ValueError(
                f"Security violation: Caller supplied forbidden parameter '{hit}'. "
                "Approvals must be issued solely by ApprovalManager."
            )
        return v

    @field_validator("metadata")
    @classmethod
    def reject_untrusted_verification_metadata(cls, v: Dict[str, Any]) -> Dict[str, Any]:
        """SECURITY INVARIANT: Reject caller-forged verification/approval claims inside metadata (including nested)."""
        hit = _find_forbidden_key(v, _FORBIDDEN_META_FLAGS)
        if hit:
            raise ValueError(
                f"Security violation: Caller supplied forbidden metadata key '{hit}'. "
                "Verification and approval status cannot be asserted by request metadata."
            )
        return v

    def to_tool_call_request(self) -> ToolCallRequest:
        """Adapts StepExecutionRequest to the canonical ToolCallRequest for ToolCallingLayer."""
        self.reject_untrusted_caller_flags(self.parameters)
        self.reject_untrusted_verification_metadata(self.metadata)
        idem_key = self.metadata.get("idempotency_key") or f"idem_{self.task_id}_{self.step_id}_{self.attempt_id}"
        return ToolCallRequest(
            call_id=f"call_{self.step_id}_{self.attempt_id}",
            tool_name=self.tool_name,
            arguments=dict(self.parameters),
            task_id=self.task_id,
            session_id=self.session_id,
            turn_id=self.metadata.get("turn_id"),
            idempotency_key=idem_key,
            timeout=self.timeout_seconds,
            requested_by="ExecutorAgent",
            correlation_id=self.correlation_id,
            metadata={
                "step_id": self.step_id,
                "attempt_id": self.attempt_id,
                "plan_id": self.plan_id,
                "plan_version": self.plan_version,
                "required_resources": self.required_resources,
                "observation_ref": self.observation_ref,
                **self.metadata,
            },
        )


class StepExecutionReport(BaseModel):
    """
    Authoritative report produced after an execution attempt.
    """
    task_id: str = Field(..., description="Canonical task identifier")
    step_id: str = Field(..., description="Step identifier")
    attempt_id: str = Field(..., description="Attempt identifier")
    tool_name: str = Field(..., description="Invoked tool identifier")
    outcome: ExecutionOutcome = Field(..., description="Explicit outcome (SUCCEEDED, FAILED, OUTCOME_UNKNOWN)")
    result_data: Optional[Dict[str, Any]] = Field(default=None, description="Sanitized result payload")
    error_message: Optional[str] = Field(default=None, description="Diagnostic error message if failed")
    error_code: Optional[str] = Field(default=None, description="Standardized error code")
    error_classification: Optional[FailureClassification] = Field(
        default=None,
        description="Taxonomy classification of failure (TRANSIENT, RECOVERABLE, etc.)"
    )
    started_at_utc: str = Field(default_factory=_utc_now_iso, description="UTC ISO start time")
    completed_at_utc: str = Field(default_factory=_utc_now_iso, description="UTC ISO completion time")
    duration_seconds: float = Field(default=0.0, ge=0.0, description="Duration in seconds")
    evidence_references: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="References to observation logs, screenshots, or execution hashes"
    )
    tool_reported_verified: bool = Field(
        default=False,
        description="Typed self-reported verification signal from the tool; VerifierAgent remains authoritative"
    )
    tool_summary: Optional[str] = Field(
        default=None,
        description="Typed tool execution summary message"
    )
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Report metadata")

    model_config = {
        "extra": "forbid",
        "frozen": False,
        "populate_by_name": True,
    }

    @property
    def is_success(self) -> bool:
        return self.outcome == ExecutionOutcome.SUCCEEDED

    @property
    def is_failure(self) -> bool:
        return self.outcome == ExecutionOutcome.FAILED

    @property
    def is_outcome_unknown(self) -> bool:
        return self.outcome == ExecutionOutcome.OUTCOME_UNKNOWN

    def to_dict(self) -> Dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=False)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> StepExecutionReport:
        return cls.model_validate(data)

    def to_action_result(self) -> ActionResult:
        """Adapts StepExecutionReport to the legacy ActionResult dictionary format."""
        if self.outcome == ExecutionOutcome.SUCCEEDED:
            status = ExecutionStatus.SUCCESS
            success = True
            verif_status = ""
        elif self.outcome == ExecutionOutcome.WAITING_FOR_CONFIRMATION:
            status = ExecutionStatus.WAITING_FOR_CONFIRMATION
            success = False
            verif_status = "CONFIRMATION_REQUIRED"
        elif self.outcome == ExecutionOutcome.OUTCOME_UNKNOWN:
            status = ExecutionStatus.OUTCOME_UNKNOWN
            success = False
            verif_status = ""
        else:
            status = ExecutionStatus.FAILURE
            success = False
            verif_status = ""

        eff_error_type = (self.metadata or {}).get("error_type") or self.error_code
        eff_retryable = (self.metadata or {}).get("retryable", True)
        res = ActionResult(
            success=success,
            verified=bool(self.tool_reported_verified) if self.outcome == ExecutionOutcome.SUCCEEDED else False,
            action=self.tool_name,
            message=self.error_message or (
                "Awaiting human approval"
                if self.outcome == ExecutionOutcome.WAITING_FOR_CONFIRMATION
                else (self.tool_summary or f"Step {self.step_id} {self.outcome.value}")
            ),
            data=self.result_data or {},
            error=self.error_message if self.outcome != ExecutionOutcome.SUCCEEDED else None,
            error_type=eff_error_type if self.outcome != ExecutionOutcome.SUCCEEDED else None,
            retryable=eff_retryable if self.outcome != ExecutionOutcome.SUCCEEDED else True,
            execution_status=status,
            verification_status=verif_status,
            error_code=self.error_code,
            duration_ms=self.duration_seconds * 1000.0,
            metadata={
                "task_id": self.task_id,
                "step_id": self.step_id,
                "attempt_id": self.attempt_id,
                "error_classification": self.error_classification.value if self.error_classification else None,
                "evidence_references": self.evidence_references,
                **self.metadata,
            },
        )
        return res

    @classmethod
    def from_action_result(
        cls,
        action_result: ActionResult,
        task_id: str,
        step_id: str,
        attempt_id: str,
        duration_seconds: float = 0.0,
    ) -> StepExecutionReport:
        """Adapts an ActionResult to StepExecutionReport, preserving OUTCOME_UNKNOWN and WAITING_FOR_CONFIRMATION."""
        raw_status = action_result.get("execution_status")
        if hasattr(raw_status, "value"):
            raw_status = raw_status.value
        raw_status_str = str(raw_status or "").upper()
        alt_status = action_result.get("status")
        if hasattr(alt_status, "value"):
            alt_status = alt_status.value
        alt_status_str = str(alt_status or "").upper()
        err_code_raw = str(action_result.get("error_code") or "").upper()

        is_waiting = (
            raw_status_str in (ExecutionStatus.WAITING_FOR_CONFIRMATION.value, "WAITING_USER")
            or alt_status_str in (ExecutionStatus.WAITING_FOR_CONFIRMATION.value, "WAITING_USER")
            or err_code_raw == "CONFIRMATION_REQUIRED"
        )

        # Support both property and method forms of ActionResult
        is_unknown_prop = getattr(action_result, "is_outcome_unknown", False)
        is_unknown = (
            raw_status == ExecutionStatus.OUTCOME_UNKNOWN
            or raw_status_str == ExecutionStatus.OUTCOME_UNKNOWN.value
            or (is_unknown_prop() if callable(is_unknown_prop) else bool(is_unknown_prop))
        )

        is_succ_prop = getattr(action_result, "is_success", False)
        is_succ = (is_succ_prop() if callable(is_succ_prop) else bool(is_succ_prop)) and not is_waiting and not is_unknown

        if is_waiting:
            outcome = ExecutionOutcome.WAITING_FOR_CONFIRMATION
        elif is_unknown:
            outcome = ExecutionOutcome.OUTCOME_UNKNOWN
        elif is_succ:
            outcome = ExecutionOutcome.SUCCEEDED
        else:
            outcome = ExecutionOutcome.FAILED

        err_class = None
        raw_err_class = action_result.get("metadata", {}).get("error_classification")
        if raw_err_class:
            try:
                err_class = FailureClassification(raw_err_class)
            except ValueError:
                pass

        act_type = getattr(action_result, "action_type", None)
        resolved_tool_name = act_type() if callable(act_type) else (act_type or action_result.get("action") or action_result.get("tool_name") or "")

        err_msg_prop = getattr(action_result, "error_message", None)
        if outcome == ExecutionOutcome.SUCCEEDED:
            resolved_err_msg = action_result.get("error")
        else:
            resolved_err_msg = err_msg_prop() if callable(err_msg_prop) else (err_msg_prop or action_result.get("error") or action_result.get("message"))

        err_cd_prop = getattr(action_result, "error_code", None)
        resolved_err_cd = err_cd_prop() if callable(err_cd_prop) else (err_cd_prop or action_result.get("error_code"))
        if is_waiting and not resolved_err_cd:
            resolved_err_cd = "CONFIRMATION_REQUIRED"

        meta_out = {
            k: v
            for k, v in dict(action_result.get("metadata", {})).items()
            if k not in ("tool_verified", "tool_reported_verified", "tool_message")
        }
        raw_message = action_result.get("message")

        return cls(
            task_id=task_id,
            step_id=step_id,
            attempt_id=attempt_id,
            tool_name=str(resolved_tool_name),
            outcome=outcome,
            result_data=dict(action_result.get("data", {})) if action_result.get("data") else None,
            error_message=str(resolved_err_msg) if resolved_err_msg else None,
            error_code=str(resolved_err_cd) if resolved_err_cd else None,
            error_classification=err_class,
            duration_seconds=max(0.0, float(duration_seconds or (action_result.get("duration_ms", 0.0) / 1000.0))),
            evidence_references=list(action_result.get("metadata", {}).get("evidence_references", [])),
            tool_reported_verified=bool(action_result.get("verified", False)) if outcome == ExecutionOutcome.SUCCEEDED else False,
            tool_summary=str(raw_message) if raw_message else None,
            metadata=meta_out,
        )


__all__ = [
    "ExecutionOutcome",
    "StepExecutionRequest",
    "StepExecutionReport",
]
