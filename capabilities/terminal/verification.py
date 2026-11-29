"""Canonical Terminal Verification Logic (Phase 9R-C8 / 9R-C9 hardened).

Distinguishes verified process completion, external postcondition validation,
failed exit status, contradictory/malformed results, and unavailable verification
so output presence alone or untrusted metadata never produces false verified success.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from execution.verification.base import BaseVerifier

_FORGED_VERIFICATION_KEYS = frozenset({
    "tool_reported_verified",
    "bypass_verification",
    "skip_verification",
    "assume_verified",
    "force_verified",
    "trust_execution",
})


def _parse_int_code(raw: Any) -> tuple[bool, Optional[int]]:
    if raw is None:
        return True, None
    if isinstance(raw, bool):
        return False, None
    if isinstance(raw, int):
        return True, raw
    if isinstance(raw, str) and raw.strip().lstrip("+-").isdigit():
        return True, int(raw.strip())
    return False, None


class TerminalVerifier(BaseVerifier):
    """Deterministic fail-closed verifier for terminal command execution outcomes."""

    def verify(
        self,
        action_result: ActionResult,
        context: Optional[Dict[str, Any]] = None,
    ) -> ActionResult:
        ctx = dict(context or {})
        raw_data = action_result.data
        raw_meta = getattr(action_result, "metadata", None) or {}

        # Reject forged/untrusted verification override flags in data or metadata.
        for mapping in (raw_data if isinstance(raw_data, dict) else {}, raw_meta if isinstance(raw_meta, dict) else {}):
            for k, v in mapping.items():
                if str(k).lower() in _FORGED_VERIFICATION_KEYS and bool(v):
                    action_result.verified = False
                    action_result.verification_status = VerificationStatus.FAILED.value
                    action_result.verification_details = {"reason": "forged_verification_metadata", "key": str(k)}
                    return action_result

        exec_status = str(getattr(action_result, "execution_status", "") or "").upper().strip()
        err_text = str(getattr(action_result, "error", "") or "").lower()
        err_type = str(getattr(action_result, "error_type", "") or "").lower()

        if exec_status in (
            ExecutionStatus.CANCELLED.value,
            ExecutionStatus.TIMEOUT.value if hasattr(ExecutionStatus, "TIMEOUT") else "TIMEOUT",
            "TIMED_OUT",
            ExecutionStatus.OUTCOME_UNKNOWN.value,
        ) or "cancel" in err_type or "timeout" in err_type or "timed out" in err_text or "cancelled" in err_text:
            action_result.verified = False
            action_result.verification_status = VerificationStatus.UNAVAILABLE.value
            action_result.verification_details = {
                "reason": "process_incomplete_or_interrupted",
                "execution_status": exec_status or "INTERRUPTED",
            }
            return action_result

        if not action_result.is_success or exec_status == ExecutionStatus.FAILED.value:
            action_result.verified = False
            action_result.verification_status = VerificationStatus.FAILED.value
            action_result.verification_details = {"reason": "execution_not_successful"}
            return action_result

        if not isinstance(raw_data, dict):
            action_result.verified = False
            action_result.verification_status = VerificationStatus.FAILED.value
            action_result.verification_details = {"reason": "malformed_process_result"}
            return action_result

        data = dict(raw_data)
        ok_ec, exit_code = _parse_int_code(data.get("exit_code"))
        ok_rc, returncode = _parse_int_code(data.get("returncode"))
        if not ok_ec or not ok_rc:
            action_result.verified = False
            action_result.verification_status = VerificationStatus.FAILED.value
            action_result.verification_details = {"reason": "malformed_process_result"}
            return action_result

        if exit_code is not None and returncode is not None and exit_code != returncode:
            action_result.verified = False
            action_result.verification_status = VerificationStatus.FAILED.value
            action_result.verification_details = {
                "reason": "conflicting_exit_codes",
                "exit_code": exit_code,
                "returncode": returncode,
            }
            return action_result

        effective_code = exit_code if exit_code is not None else returncode
        if effective_code is None:
            # Captured stdout/output alone is NOT proof of successful process completion.
            action_result.verified = False
            action_result.verification_status = VerificationStatus.UNAVAILABLE.value
            action_result.verification_details = {
                "reason": "missing_completion_evidence",
                "output_captured": bool("stdout" in data or "output" in data),
            }
            return action_result

        if data.get("completed") is False:
            action_result.verified = False
            action_result.verification_status = VerificationStatus.UNAVAILABLE.value
            action_result.verification_details = {
                "reason": "process_not_completed",
                "exit_code": effective_code,
            }
            return action_result

        if effective_code != 0:
            action_result.verified = False
            action_result.verification_status = VerificationStatus.FAILED.value
            action_result.verification_details = {"reason": "nonzero_exit_code", "exit_code": effective_code}
            return action_result

        # Process exited with 0: verify any required external postcondition if supplied.
        if ctx.get("postcondition_verified") is False:
            action_result.verified = False
            action_result.verification_status = VerificationStatus.FAILED.value
            action_result.verification_details = {
                "reason": "postcondition_failed",
                "exit_code": 0,
            }
            return action_result

        post_fn = ctx.get("postcondition_check")
        if callable(post_fn):
            try:
                if not bool(post_fn(action_result, ctx)):
                    action_result.verified = False
                    action_result.verification_status = VerificationStatus.FAILED.value
                    action_result.verification_details = {
                        "reason": "postcondition_failed",
                        "exit_code": 0,
                    }
                    return action_result
            except Exception as exc:
                action_result.verified = False
                action_result.verification_status = VerificationStatus.UNAVAILABLE.value
                action_result.verification_details = {"reason": f"postcondition_error:{type(exc).__name__}", "exit_code": 0}
                return action_result

        action_result.verified = True
        action_result.verification_status = VerificationStatus.VERIFIED.value
        action_result.verification_details = {"exit_code": 0, "completed": True}
        return action_result


__all__ = ["TerminalVerifier"]
