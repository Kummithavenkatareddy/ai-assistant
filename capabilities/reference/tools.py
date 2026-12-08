"""Reference domain tools demonstrating modular contract-compliant registration (Phase 13 WP7)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from contracts.action_result import ActionResult
from contracts.schemas import (
    IdempotencyMode,
    PermissionLevel,
    RetryPolicy,
    ToolParameter,
    ToolSchema,
)
from execution.tools.base import BaseTool
from capabilities.filesystem.path_sanitizer import (
    assert_no_reparse_chain,
    get_path_sanitizer,
    verify_handle_path_on_windows,
)
from capabilities.filesystem.safe_writer import get_safe_file_writer
from security.filesystem_policy import FilePermissionScope, get_filesystem_policy


def _resolve_workspace_target(
    raw_path: str,
    workspace_root: Optional[Path] = None,
) -> Path:
    sanitizer = get_path_sanitizer()
    if workspace_root is not None:
        return sanitizer.sanitize_path(raw_path, allowed_roots=[workspace_root])
    return sanitizer.sanitize_path(raw_path)


class ReferenceInspectTool(BaseTool):
    """Read-only tool inspecting an isolated workspace artifact via verified handle."""

    def __init__(
        self,
        *,
        workspace_root: Optional[Path] = None,
        availability_check: Optional[Callable[[], Tuple[bool, str]]] = None,
    ) -> None:
        self._workspace_root = Path(workspace_root).resolve() if workspace_root else None
        schema = ToolSchema(
            name="reference.inspect",
            description="Inspect a workspace-scoped artifact and return its contents and SHA-256 digest.",
            parameters={
                "artifact_path": ToolParameter(
                    name="artifact_path",
                    type_name="string",
                    description="Workspace path of the artifact to inspect.",
                    required=True,
                ),
            },
        )
        super().__init__(
            name="reference.inspect",
            description="Read-only inspection of a workspace-scoped artifact.",
            input_schema=schema,
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=["reference.workspace"],
            timeout=10.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
            capability_domain="reference",
            operation_id="reference.inspect",
            side_effect_class="read_only",
            prerequisites=["Workspace artifact path must exist inside authorized root"],
            availability_check=availability_check,
            resource_scope="workspace_file",
            expected_observations=[
                "Artifact exists on disk inside authorized workspace",
                "Returned SHA-256 digest matches on-disk artifact bytes",
            ],
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
            res = ActionResult.execution_failure(
                action=self.name,
                error=f"Cancelled before inspect: {getattr(cancellation_token, 'cancellation_reason', '')}",
                error_type="CancelledError",
            )
            res.error_code = "CANCELLED"
            return res

        raw_path = str(params.get("artifact_path") or "").strip()
        if not raw_path:
            return ActionResult.execution_failure(
                action=self.name,
                error="Parameter 'artifact_path' must not be empty.",
                error_type="MalformedArgumentsError",
            )

        sanitizer = get_path_sanitizer()
        policy = get_filesystem_policy()
        session_id = getattr(context, "session_id", "default_session") if context else "default_session"
        allowed = [self._workspace_root] if self._workspace_root else sanitizer.allowed_roots

        try:
            canonical = _resolve_workspace_target(raw_path, self._workspace_root)
            if policy._grants.get(session_id):
                policy.assert_permission(canonical, FilePermissionScope.READ, session_id=session_id)
        except Exception as exc:
            res = ActionResult.execution_failure(
                action=self.name,
                error=f"Security violation: {exc}",
                error_type=type(exc).__name__,
            )
            res.error_code = "PATH_SANDBOX_VIOLATION"
            return res

        if not canonical.exists():
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Artifact not found: {canonical}",
                error_type="FileNotFoundError",
            )

        fd: Optional[int] = None
        try:
            fd = os.open(str(canonical), os.O_RDONLY | getattr(os, "O_BINARY", 0))
            ok, err_msg, _ = verify_handle_path_on_windows(fd, canonical, allowed)
            if not ok:
                os.close(fd)
                fd = None
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"Security violation: {err_msg}",
                    error_type="SecurityViolationError",
                )
            with os.fdopen(fd, "rb") as handle:
                fd = None
                raw_bytes = handle.read(1024 * 1024)
            digest = hashlib.sha256(raw_bytes).hexdigest()
            text = raw_bytes.decode("utf-8", errors="replace")
            return ActionResult.execution_success(
                action=self.name,
                message=f"Inspected artifact '{canonical.name}' ({len(raw_bytes)} bytes).",
                output=text,
                data={
                    "artifact_path": str(canonical),
                    "content": text,
                    "bytes_read": len(raw_bytes),
                    "content_sha256": digest,
                    "handle_verified": True,
                },
            )
        except Exception as exc:
            if fd is not None:
                try:
                    os.close(fd)
                except Exception:
                    pass
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Inspect error: {exc}",
                error_type=type(exc).__name__,
            )


class ReferenceRecordTool(BaseTool):
    """
    State-mutating modular tool recording an isolated workspace artifact.

    - New artifact write: SAFE_WRITE (exclusive O_CREAT|O_EXCL).
    - Existing artifact overwrite: dynamic risk escalates to CONFIRMATION_REQUIRED.
    """

    def __init__(
        self,
        *,
        workspace_root: Optional[Path] = None,
        availability_check: Optional[Callable[[], Tuple[bool, str]]] = None,
    ) -> None:
        self._workspace_root = Path(workspace_root).resolve() if workspace_root else None
        schema = ToolSchema(
            name="reference.record",
            description="Write structured text to a workspace-scoped artifact safely.",
            parameters={
                "artifact_path": ToolParameter(
                    name="artifact_path",
                    type_name="string",
                    description="Destination workspace path for the artifact.",
                    required=True,
                ),
                "content": ToolParameter(
                    name="content",
                    type_name="string",
                    description="Text content to record in the artifact.",
                    required=True,
                ),
                "overwrite": ToolParameter(
                    name="overwrite",
                    type_name="boolean",
                    description="Allow overwriting an existing artifact (requires confirmation).",
                    required=False,
                    default=False,
                ),
            },
        )
        super().__init__(
            name="reference.record",
            description="Record a structured artifact safely inside the workspace.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["reference.workspace"],
            timeout=10.0,
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.NON_IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
            capability_domain="reference",
            operation_id="reference.record",
            side_effect_class="filesystem_write",
            prerequisites=["Authorized workspace root and write permission"],
            availability_check=availability_check,
            resource_scope="workspace_file",
            expected_observations=[
                "Artifact created or updated atomically within workspace",
                "On-disk SHA-256 matches recorded content_sha256",
            ],
        )

    def evaluate_dynamic_risk(self, params: Dict[str, Any]) -> Any:
        raw_path = str(params.get("artifact_path") or "").strip()
        if raw_path:
            try:
                canonical = _resolve_workspace_target(raw_path, self._workspace_root)
                if canonical.exists():
                    return PermissionLevel.CONFIRMATION_REQUIRED
            except Exception:
                pass
        return PermissionLevel.SAFE_WRITE

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
            res = ActionResult.execution_failure(
                action=self.name,
                error=f"Cancelled before record: {getattr(cancellation_token, 'cancellation_reason', '')}",
                error_type="CancelledError",
            )
            res.error_code = "CANCELLED"
            return res

        raw_path = str(params.get("artifact_path") or "").strip()
        content = params.get("content", "")
        overwrite = bool(params.get("overwrite", False))

        if not raw_path:
            return ActionResult.execution_failure(
                action=self.name,
                error="Parameter 'artifact_path' must not be empty.",
                error_type="MalformedArgumentsError",
            )

        sanitizer = get_path_sanitizer()
        policy = get_filesystem_policy()
        session_id = getattr(context, "session_id", "default_session") if context else "default_session"
        allowed = [self._workspace_root] if self._workspace_root else sanitizer.allowed_roots

        try:
            canonical = _resolve_workspace_target(raw_path, self._workspace_root)
            assert_no_reparse_chain(raw_path, canonical, allowed)
            if policy._grants.get(session_id):
                policy.assert_permission(canonical, FilePermissionScope.WRITE, session_id=session_id)
        except Exception as exc:
            res = ActionResult.execution_failure(
                action=self.name,
                error=f"Security violation: {exc}",
                error_type=type(exc).__name__,
            )
            res.error_code = "PATH_SANDBOX_VIOLATION"
            return res

        writer = get_safe_file_writer()
        if canonical.exists() and not overwrite:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Artifact already exists and overwrite=False: {canonical}",
                error_type="FileExistsError",
            )

        if canonical.exists():
            write_res = writer.write_atomic(
                target_path=canonical,
                content=str(content),
                session_id=session_id,
                create_backup=True,
            )
        else:
            write_res = writer.create_new_atomic(
                target_path=canonical,
                content=str(content),
                session_id=session_id,
            )

        if not write_res.success:
            return ActionResult.execution_failure(
                action=self.name,
                error=write_res.error or "Reference artifact write failed.",
                error_type="SafeWriteError",
            )

        return ActionResult.execution_success(
            action=self.name,
            message=f"Recorded {write_res.bytes_written} bytes to artifact '{canonical.name}'.",
            output=str(canonical),
            data={
                "artifact_path": str(canonical),
                "bytes_written": write_res.bytes_written,
                "content_sha256": write_res.content_sha256,
                "is_overwrite": write_res.is_overwrite,
            },
        )


__all__ = ["ReferenceInspectTool", "ReferenceRecordTool"]
