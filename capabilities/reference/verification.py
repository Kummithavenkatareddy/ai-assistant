"""Read-only verifier for the Phase 13 modular reference capability."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Dict, Optional

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from execution.verification.base import BaseVerifier
from capabilities.filesystem.path_sanitizer import (
    get_path_sanitizer,
    verify_handle_path_on_windows,
)


class ReferenceVerifier(BaseVerifier):
    """
    Independent read-only verifier for ``reference.inspect`` and ``reference.record``.

    Checks actual disk state through a handle-verified read-only descriptor
    and compares SHA-256 digests without mutating or re-executing the tool.
    """

    def verify(
        self,
        action_result: ActionResult,
        context: Optional[Dict[str, Any]] = None,
    ) -> ActionResult:
        if action_result.execution_status != ExecutionStatus.SUCCESS.value:
            action_result.verified = False
            action_result.verification_status = VerificationStatus.FAILED.value
            action_result.verification_details = {
                "verifier": "ReferenceVerifier",
                "reason": "Action execution did not succeed.",
                "execution_status": action_result.execution_status,
            }
            return action_result

        data = action_result.data if isinstance(action_result.data, dict) else {}
        raw_path = str(data.get("artifact_path") or "").strip()
        expected_sha = data.get("content_sha256")
        if not raw_path:
            action_result.verified = False
            action_result.verification_status = VerificationStatus.UNAVAILABLE.value
            action_result.verification_details = {
                "verifier": "ReferenceVerifier",
                "reason": "Missing artifact_path evidence in ActionResult.",
            }
            return action_result

        try:
            sanitizer = get_path_sanitizer()
            canonical = sanitizer.sanitize_path(raw_path, check_exists=True)
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
            fd = os.open(str(canonical), flags)
            try:
                ok, err_msg, _ = verify_handle_path_on_windows(fd, canonical, sanitizer.allowed_roots)
                if not ok:
                    action_result.verified = False
                    action_result.verification_status = VerificationStatus.FAILED.value
                    action_result.verification_details = {
                        "verifier": "ReferenceVerifier",
                        "reason": err_msg,
                    }
                    return action_result
                with os.fdopen(fd, "rb") as handle:
                    fd = -1
                    actual_bytes = handle.read()
            finally:
                if fd >= 0:
                    try:
                        os.close(fd)
                    except Exception:
                        pass

            actual_sha = hashlib.sha256(actual_bytes).hexdigest()
            if expected_sha and actual_sha != expected_sha:
                action_result.verified = False
                action_result.verification_status = VerificationStatus.FAILED.value
                action_result.verification_details = {
                    "verifier": "ReferenceVerifier",
                    "reason": "Artifact SHA-256 mismatch on disk.",
                    "expected_sha256": expected_sha,
                    "actual_sha256": actual_sha,
                }
                return action_result

            action_result.verified = True
            action_result.verification_status = VerificationStatus.VERIFIED.value
            action_result.verification_details = {
                "verifier": "ReferenceVerifier",
                "artifact_path": str(canonical),
                "content_sha256": actual_sha,
                "size_bytes": len(actual_bytes),
                "handle_verified": True,
            }
            return action_result
        except Exception as exc:
            action_result.verified = False
            action_result.verification_status = VerificationStatus.FAILED.value
            action_result.verification_details = {
                "verifier": "ReferenceVerifier",
                "reason": f"Verification exception: {exc}",
            }
            return action_result


__all__ = ["ReferenceVerifier"]
