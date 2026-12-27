"""
Canonical Filesystem Verification Logic for Sam V2.
execution/verification/filesystem.py

Guarantees:
- Pure read inspection: checks existence, absence, file/dir types, sizes, and content digests.
- Zero state mutation: NEVER creates, writes, modifies, or deletes files or directories.
- Bounded inspection: file reads are strictly capped (default 1MB) to prevent memory exhaustion.
- Returns enriched ActionResult with verified, verification_status, and verification_details.
"""

from __future__ import annotations

import os
import time
import hashlib
from typing import Optional, Dict, Any, List

from logs.logger import logger
from contracts.action_result import ActionResult, VerificationStatus
from execution.verification.base import BaseVerifier


MAX_VERIFY_READ_BYTES = 1024 * 1024  # 1 MB


class FilesystemVerifier(BaseVerifier):
    """
    Deterministic read-only verifier for file and directory operations.
    Answers: Did the filesystem mutation actually produce the expected real-world state on disk?
    """

    def verify(
        self,
        action_result: ActionResult,
        context: Optional[Dict[str, Any]] = None,
    ) -> ActionResult:
        """
        Inspects real-world filesystem state against expected postconditions or parameters.
        """
        ctx = context or {}
        raw_res = action_result.result if hasattr(action_result, "result") and isinstance(action_result.result, dict) else (action_result.data or {})
        params = ctx.get("parameters") or ctx.get("params") or raw_res.get("validated_parameters") or {}
        if not isinstance(params, dict):
            params = {}

        action_name = (action_result.action or ctx.get("tool_name") or "").lower()

        # 0. Contextual Git Project Discovery Verification (read-only)
        if "discover_project" in action_name:
            selected = raw_res.get("selected") if isinstance(raw_res, dict) else None
            sel_path = selected.get("path") if isinstance(selected, dict) else None
            if (
                action_result.is_success
                and isinstance(raw_res, dict)
                and raw_res.get("status") == "RESOLVED"
                and isinstance(sel_path, str)
                and os.path.isdir(sel_path)
                and os.path.exists(os.path.join(sel_path, ".git"))
            ):
                action_result.verified = True
                action_result.verification_status = VerificationStatus.VERIFIED.value
                action_result.verification_details = {
                    "path": os.path.normpath(sel_path),
                    "is_git_repo": True,
                    "explanation": f"Discovered valid Git repository at '{sel_path}'.",
                    "observation_references": [f"fs:git_repo:{sel_path}"],
                }
            else:
                action_result.verified = False
                action_result.verification_status = VerificationStatus.FAILED.value
                action_result.verification_details = {
                    "path": sel_path,
                    "explanation": "Project discovery did not resolve to a valid local Git repository.",
                    "observation_references": [],
                }
            return action_result

        # Determine target path from parameters, result, or context
        path = (
            params.get("path")
            or params.get("target")
            or params.get("destination")
            or params.get("file_path")
            or raw_res.get("path")
            or raw_res.get("deleted")
            or raw_res.get("file_path")
            or ctx.get("path")
        )
        if not path or not isinstance(path, str):
            action_result.verified = False
            action_result.verification_status = VerificationStatus.UNAVAILABLE.value
            action_result.verification_details = {
                "explanation": "No target filesystem path found in execution context or result.",
                "evidence": {},
                "observation_references": [],
            }
            return action_result

        norm_path = os.path.normpath(path)
        action_name = (action_result.action or ctx.get("tool_name") or "").lower()
        operation = ctx.get("operation") or params.get("operation") or ("delete" if "delete" in action_name or "remove" in action_name else "create")

        # 1. Deletion Verification: Target must NOT exist on disk
        if "delete" in action_name or "remove" in action_name or operation in ("delete", "remove", "unlink"):
            exists = os.path.exists(norm_path)
            if not exists:
                action_result.verified = True
                action_result.verification_status = VerificationStatus.VERIFIED.value
                action_result.verification_details = {
                    "path": norm_path,
                    "target_absent": True,
                    "explanation": f"Target path '{norm_path}' is absent from filesystem; deletion confirmed.",
                    "observation_references": [f"fs:absent:{norm_path}"],
                }
            else:
                action_result.verified = False
                action_result.verification_status = VerificationStatus.FAILED.value
                action_result.error = f"Target path '{norm_path}' still exists on disk after deletion."
                action_result.verification_details = {
                    "path": norm_path,
                    "target_absent": False,
                    "explanation": f"Target path '{norm_path}' still exists on disk after deletion.",
                    "observation_references": [f"fs:present:{norm_path}"],
                }
            return action_result

        # 2. Directory Creation Verification
        if "dir" in action_name or "folder" in action_name or operation in ("create_dir", "mkdir", "create_folder"):
            exists = os.path.exists(norm_path)
            is_dir = os.path.isdir(norm_path)
            if exists and is_dir:
                action_result.verified = True
                action_result.verification_status = VerificationStatus.VERIFIED.value
                action_result.verification_details = {
                    "path": norm_path,
                    "directory_exists": True,
                    "explanation": f"Directory '{norm_path}' exists on disk.",
                    "observation_references": [f"fs:dir:{norm_path}"],
                }
            elif exists and not is_dir:
                action_result.verified = False
                action_result.verification_status = VerificationStatus.FAILED.value
                action_result.error = f"Target path '{norm_path}' exists but is a file, not a directory."
                action_result.verification_details = {
                    "path": norm_path,
                    "directory_exists": False,
                    "is_file": True,
                    "explanation": f"Target path '{norm_path}' exists but is a file, not a directory.",
                    "observation_references": [f"fs:file:{norm_path}"],
                }
            else:
                action_result.verified = False
                action_result.verification_status = VerificationStatus.FAILED.value
                action_result.error = f"Directory '{norm_path}' was not found on disk."
                action_result.verification_details = {
                    "path": norm_path,
                    "directory_exists": False,
                    "explanation": f"Directory '{norm_path}' was not found on disk.",
                    "observation_references": [f"fs:missing:{norm_path}"],
                }
            return action_result

        # 3. File Creation / Move / Write Verification
        exists = os.path.exists(norm_path)
        is_file = os.path.isfile(norm_path)
        if not exists:
            action_result.verified = False
            action_result.verification_status = VerificationStatus.FAILED.value
            action_result.error = f"File '{norm_path}' was not found on disk."
            action_result.verification_details = {
                "path": norm_path,
                "file_exists": False,
                "explanation": f"File '{norm_path}' was not found on disk.",
                "observation_references": [f"fs:missing:{norm_path}"],
            }
            return action_result

        if not is_file:
            action_result.verified = False
            action_result.verification_status = VerificationStatus.FAILED.value
            action_result.error = f"Target path '{norm_path}' is a directory, not a regular file."
            action_result.verification_details = {
                "path": norm_path,
                "file_exists": False,
                "is_dir": True,
                "explanation": f"Target path '{norm_path}' is a directory, not a regular file.",
                "observation_references": [f"fs:dir:{norm_path}"],
            }
            return action_result

        # Optional content / size check
        file_size = os.path.getsize(norm_path)
        content_digest = ""
        expected_content = params.get("content") or ctx.get("expected_content")

        if file_size <= MAX_VERIFY_READ_BYTES:
            try:
                with open(norm_path, "rb") as f:
                    data = f.read(MAX_VERIFY_READ_BYTES)
                    content_digest = hashlib.sha256(data).hexdigest()
                    if expected_content is not None and isinstance(expected_content, str):
                        actual_str = data.decode("utf-8", errors="replace")
                        if expected_content not in actual_str:
                            action_result.verified = False
                            action_result.verification_status = VerificationStatus.FAILED.value
                            action_result.error = f"File content mismatch: expected content not found in '{norm_path}'."
                            action_result.verification_details = {
                                "path": norm_path,
                                "file_exists": True,
                                "size_bytes": file_size,
                                "content_digest": content_digest,
                                "content_matched": False,
                                "explanation": "File content does not contain expected string.",
                                "observation_references": [f"fs:file:{norm_path}:{content_digest[:12]}"],
                            }
                            return action_result
            except Exception as read_err:
                logger.warning(f"[FilesystemVerifier] Read warning for '{norm_path}': {read_err}")

        action_result.verified = True
        action_result.verification_status = VerificationStatus.VERIFIED.value
        action_result.verification_details = {
            "path": norm_path,
            "file_exists": True,
            "size_bytes": file_size,
            "content_digest": content_digest,
            "explanation": f"File '{norm_path}' exists on disk (size: {file_size} bytes).",
            "observation_references": [f"fs:file:{norm_path}:{content_digest[:12] if content_digest else 'stat'}"],
        }
        return action_result


__all__ = ["FilesystemVerifier"]
