"""Read-only payload verifier for deterministic utility and diagnostic tools (Phase 13)."""

from __future__ import annotations

import time
from typing import Any, Dict, Optional

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from execution.verification.base import BaseVerifier


class ReadOnlyPayloadVerifier(BaseVerifier):
    """
    Side-effect-free payload verifier for read-only utility/diagnostic queries
    (e.g., ``weather.query``, ``antigravity.status``, ``vscode.get_status``).

    Explicitly marks evidence as ``LEVEL_1_PAYLOAD_ONLY`` (``independent_observation=False``)
    because it inspects structured result payloads, identity, freshness, and resource scope
    without probing an external OS or network oracle.
    """

    def verify(
        self,
        action_result: ActionResult,
        context: Optional[Dict[str, Any]] = None,
    ) -> ActionResult:
        ctx = context or {}
        if action_result.execution_status != ExecutionStatus.SUCCESS.value:
            action_result.verified = False
            action_result.verification_status = VerificationStatus.FAILED.value
            action_result.verification_details = {
                "verifier": "ReadOnlyPayloadVerifier",
                "evidence_level": "LEVEL_1_PAYLOAD_ONLY",
                "independent_observation": False,
                "reason": "Action execution did not succeed.",
                "execution_status": action_result.execution_status,
            }
            return action_result

        action_name = str(action_result.action or action_result.tool_name or "").strip().lower()
        expected_tool = str(ctx.get("expected_tool") or "").strip().lower()
        if expected_tool and action_name and expected_tool != action_name:
            action_result.verified = False
            action_result.verification_status = VerificationStatus.FAILED.value
            action_result.verification_details = {
                "verifier": "ReadOnlyPayloadVerifier",
                "evidence_level": "LEVEL_1_PAYLOAD_ONLY",
                "independent_observation": False,
                "reason": f"Payload action mismatch: got '{action_name}', expected '{expected_tool}'.",
            }
            return action_result

        data = action_result.data if isinstance(action_result.data, dict) else {}
        message = str(action_result.message or "").strip()

        max_age = ctx.get("max_age_seconds")
        ts_val = data.get("timestamp") or action_result.get("timestamp")
        if max_age is not None and ts_val is not None:
            try:
                if (time.time() - float(ts_val)) > float(max_age):
                    action_result.verified = False
                    action_result.verification_status = VerificationStatus.FAILED.value
                    action_result.verification_details = {
                        "verifier": "ReadOnlyPayloadVerifier",
                        "evidence_level": "LEVEL_1_PAYLOAD_ONLY",
                        "independent_observation": False,
                        "reason": "Stale payload evidence exceeded max_age_seconds.",
                    }
                    return action_result
            except (TypeError, ValueError):
                pass

        if action_name == "weather.query":
            loc = data.get("location")
            expected_loc = str(
                ctx.get("expected_location")
                or ((ctx.get("parameters") or {}).get("location") if isinstance(ctx.get("parameters"), dict) else "")
                or ""
            ).strip()
            if expected_loc and loc and str(loc).strip().lower() != expected_loc.lower():
                action_result.verified = False
                action_result.verification_status = VerificationStatus.FAILED.value
                action_result.verification_details = {
                    "verifier": "ReadOnlyPayloadVerifier",
                    "evidence_level": "LEVEL_1_PAYLOAD_ONLY",
                    "independent_observation": False,
                    "reason": f"Location resource mismatch: got '{loc}', expected '{expected_loc}'.",
                }
                return action_result

            has_metric = ("temperature" in data) or ("temp" in data) or ("condition" in data)
            if loc and has_metric:
                action_result.verified = True
                action_result.verification_status = VerificationStatus.VERIFIED.value
                action_result.verification_details = {
                    "verifier": "ReadOnlyPayloadVerifier",
                    "evidence_level": "LEVEL_1_PAYLOAD_ONLY",
                    "independent_observation": False,
                    "verification_scope": "payload_validation_only",
                    "action": action_name,
                    "observed_location": str(loc),
                    "explanation": "Payload schema and location scope validated (LEVEL_1_PAYLOAD_ONLY; no external oracle probe).",
                }
            else:
                action_result.verified = False
                action_result.verification_status = VerificationStatus.FAILED.value
                action_result.verification_details = {
                    "verifier": "ReadOnlyPayloadVerifier",
                    "evidence_level": "LEVEL_1_PAYLOAD_ONLY",
                    "independent_observation": False,
                    "action": action_name,
                    "reason": "Missing required weather payload fields.",
                }
            return action_result

        if data or message:
            action_result.verified = True
            action_result.verification_status = VerificationStatus.VERIFIED.value
            action_result.verification_details = {
                "verifier": "ReadOnlyPayloadVerifier",
                "evidence_level": "LEVEL_1_PAYLOAD_ONLY",
                "independent_observation": False,
                "verification_scope": "payload_validation_only",
                "action": action_name or "read_only_query",
                "payload_keys": sorted(str(k) for k in data.keys()),
                "explanation": "Diagnostic response payload validated (LEVEL_1_PAYLOAD_ONLY; no external probe).",
            }
        else:
            action_result.verified = False
            action_result.verification_status = VerificationStatus.UNAVAILABLE.value
            action_result.verification_details = {
                "verifier": "ReadOnlyPayloadVerifier",
                "evidence_level": "LEVEL_1_PAYLOAD_ONLY",
                "independent_observation": False,
                "reason": "No observable diagnostic payload returned.",
            }
        return action_result


__all__ = ["ReadOnlyPayloadVerifier"]
