"""
File Management Tool Adapters for Sam V2.
execution/adapters/files.py

Provides hardened, sandboxed, deterministic filesystem interaction tools:
- files.list: Scoped directory listing with size and type detection.
- files.read: Scoped text reading with size bounds and binary file protection.
- files.write: Safe atomic writing with staged commit, rollback, and approval binding.
- files.create: Explicit new-file creation enforcing non-overwrite semantics.
- files.move: Scoped source and destination path validation and atomic move.
- files.delete: Recoverable deletion to .sam_trash requiring trusted approval.
"""

from __future__ import annotations
import os
import shutil
import hashlib
from pathlib import Path
from typing import Dict, Any, Optional, List, Union

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from execution.tools.base import BaseTool
from contracts.schemas import (
    ToolSchema,
    ToolParameter,
    PermissionLevel,
    IdempotencyMode,
    RetryPolicy,
)
from capabilities.filesystem.path_sanitizer import (
    assert_no_reparse_chain,
    get_path_sanitizer,
    is_reparse_point,
    verify_handle_path_on_windows,
    PathTraversalError,
    ForbiddenPathError,
)
from security.filesystem_policy import (
    get_filesystem_policy,
    FilePermissionScope,
    ForbiddenResourceError,
    PermissionDeniedError,
)
from capabilities.filesystem.safe_writer import get_safe_file_writer


class FileListTool(BaseTool):
    """Tool for listing directory contents within authorized scope."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="files.list",
            description="List files and directories within an authorized directory path.",
            parameters={
                "directory_path": ToolParameter(
                    name="directory_path",
                    type_name="string",
                    description="The absolute or relative directory path to list.",
                    required=True,
                ),
            },
        )
        super().__init__(
            name="files.list",
            description="List directory contents.",
            input_schema=schema,
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=["filesystem"],
            timeout=10.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=False,
            supports_cancellation=True,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        raw_path = params.get("directory_path", "").strip()
        if not raw_path:
            return ActionResult.execution_failure(
                action="files.list",
                error="Parameter 'directory_path' must not be empty.",
                error_type="InvalidParameterError",
            )

        sanitizer = get_path_sanitizer()
        policy = get_filesystem_policy()
        session_id = getattr(context, "session_id", "default_session") if context else "default_session"

        try:
            canonical = sanitizer.sanitize_path(raw_path)
            # If scoped policy has active grants for this session, enforce scoped check
            if policy._grants.get(session_id):
                policy.assert_permission(canonical, FilePermissionScope.LIST, session_id=session_id)
        except Exception as e:
            return ActionResult.execution_failure(
                action="files.list",
                error=f"Security violation: {e}",
                error_type=type(e).__name__,
            )

        if not canonical.exists():
            return ActionResult.execution_failure(
                action="files.list",
                error=f"Directory does not exist: {canonical}",
                error_type="FileNotFoundError",
            )

        if not canonical.is_dir():
            return ActionResult.execution_failure(
                action="files.list",
                error=f"Path is a file, not a directory: {canonical}",
                error_type="NotADirectoryError",
            )

        try:
            items = []
            entries = os.listdir(canonical)
            # Cap at 500 entries to prevent memory exhaustion
            for entry in entries[:500]:
                full_p = canonical / entry
                # Ignore symlinks / NTFS reparse points cleanly
                try:
                    if is_reparse_point(full_p):
                        continue
                    is_dir = full_p.is_dir()
                    size_bytes = full_p.stat().st_size if not is_dir else 0
                    items.append({
                        "name": entry,
                        "is_directory": is_dir,
                        "size_bytes": size_bytes,
                        "extension": full_p.suffix.lower() if not is_dir else "",
                    })
                except Exception:
                    continue

            return ActionResult.execution_success(
                action="files.list",
                message=f"Found {len(items)} items in {canonical}",
                data={
                    "path": str(canonical),
                    "items": items,
                    "count": len(items),
                    "total_entries": len(entries),
                    "truncated": len(entries) > 500,
                },
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action="files.list",
                error=f"Failed to list directory: {exc}",
                error_type=type(exc).__name__,
            )


class FileReadTool(BaseTool):
    """Tool for reading file contents safely."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="files.read",
            description="Read text content safely from an authorized file path.",
            parameters={
                "file_path": ToolParameter(
                    name="file_path",
                    type_name="string",
                    description="The path of the file to read.",
                    required=True,
                ),
                "max_bytes": ToolParameter(
                    name="max_bytes",
                    type_name="integer",
                    description="Maximum bytes to read (default: 65536, max: 10MB).",
                    required=False,
                    default=65536,
                ),
            },
        )
        super().__init__(
            name="files.read",
            description="Read file contents.",
            input_schema=schema,
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=["filesystem"],
            timeout=10.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=False,
            supports_cancellation=True,
        )

    @staticmethod
    def is_binary_file(filepath: Path) -> bool:
        """Inspects initial chunk to detect binary content (null bytes)."""
        try:
            with open(filepath, "rb") as f:
                chunk = f.read(1024)
                return b"\x00" in chunk
        except Exception:
            return False

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        raw_path = params.get("file_path", "").strip()
        max_bytes = min(int(params.get("max_bytes") or 65536), 10 * 1024 * 1024)

        if not raw_path:
            return ActionResult.execution_failure(
                action="files.read",
                error="Parameter 'file_path' must not be empty.",
                error_type="InvalidParameterError",
            )

        sanitizer = get_path_sanitizer()
        policy = get_filesystem_policy()
        session_id = getattr(context, "session_id", "default_session") if context else "default_session"

        try:
            canonical = sanitizer.sanitize_path(raw_path)
            if policy._grants.get(session_id):
                policy.assert_permission(canonical, FilePermissionScope.READ, session_id=session_id)
        except Exception as e:
            return ActionResult.execution_failure(
                action="files.read",
                error=f"Security violation: {e}",
                error_type=type(e).__name__,
            )

        if not canonical.exists():
            return ActionResult.execution_failure(
                action="files.read",
                error=f"File not found: {canonical}",
                error_type="FileNotFoundError",
            )

        if canonical.is_dir():
            return ActionResult.execution_failure(
                action="files.read",
                error=f"Path is a directory, not a file: {canonical}",
                error_type="IsADirectoryError",
            )

        open_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
        fd: Optional[int] = None
        try:
            fd = os.open(str(canonical), open_flags)
            handle_ok, handle_err, _ = verify_handle_path_on_windows(
                fd, canonical, sanitizer.allowed_roots
            )
            if not handle_ok:
                os.close(fd)
                fd = None
                return ActionResult.execution_failure(
                    action="files.read",
                    error=f"Security violation: {handle_err}",
                    error_type="SecurityViolationError",
                )

            with os.fdopen(fd, "rb") as f:
                fd = None  # Owned by os.fdopen
                file_size = os.fstat(f.fileno()).st_size
                sniff_len = min(1024, max_bytes)
                head_chunk = f.read(sniff_len)
                if b"\x00" in head_chunk:
                    return ActionResult.execution_failure(
                        action="files.read",
                        error=f"File '{canonical.name}' is a binary file ({file_size} bytes). Text reading rejected.",
                        error_type="BinaryFileError",
                        data={
                            "is_binary": True,
                            "file_path": str(canonical),
                            "size_bytes": file_size,
                        },
                    )
                remaining = max(0, max_bytes - len(head_chunk))
                raw_data = head_chunk + (f.read(remaining) if remaining else b"")

            # Safe decoding with fallback
            try:
                content = raw_data.decode("utf-8")
            except UnicodeDecodeError:
                content = raw_data.decode("cp1252", errors="replace")

            sha256_hash = hashlib.sha256(raw_data).hexdigest()

            return ActionResult.execution_success(
                action="files.read",
                message=f"Successfully read {len(content)} characters from {canonical.name}",
                output=content,
                data={
                    "file_path": str(canonical),
                    "content": content,
                    "size": len(content),
                    "total_file_size": file_size,
                    "truncated": file_size > max_bytes,
                    "sha256": sha256_hash,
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
                action="files.read",
                error=f"Error reading file '{canonical}': {exc}",
                error_type=type(exc).__name__,
            )


class FileWriteTool(BaseTool):
    """Tool for safely creating or modifying files using atomic staged replacement."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="files.write",
            description="Write text content to a destination file path safely.",
            parameters={
                "file_path": ToolParameter(
                    name="file_path",
                    type_name="string",
                    description="The destination file path to write to.",
                    required=True,
                ),
                "content": ToolParameter(
                    name="content",
                    type_name="string",
                    description="Text content to write into the file.",
                    required=True,
                ),
                "overwrite": ToolParameter(
                    name="overwrite",
                    type_name="boolean",
                    description="Whether to overwrite existing files (default: False).",
                    required=False,
                    default=False,
                ),
            },
        )
        super().__init__(
            name="files.write",
            description="Write text content to a file.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["filesystem"],
            timeout=15.0,
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.NON_IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def evaluate_dynamic_risk(self, params: Dict[str, Any]) -> Any:
        """
        Escalates risk to CONFIRMATION_REQUIRED when modifying an existing file
        or explicitly requesting overwrite.
        """
        file_path = (params.get("file_path") or "").strip()
        if file_path:
            try:
                sanitized = str(get_path_sanitizer().sanitize_path(file_path))
                if os.path.exists(sanitized):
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
        raw_path = params.get("file_path", "").strip()
        content = params.get("content", "")
        overwrite = params.get("overwrite", False)

        if not raw_path:
            return ActionResult.execution_failure(
                action="files.write",
                error="Parameter 'file_path' must not be empty.",
                error_type="InvalidParameterError",
            )

        sanitizer = get_path_sanitizer()
        policy = get_filesystem_policy()
        session_id = getattr(context, "session_id", "default_session") if context else "default_session"

        try:
            canonical = sanitizer.sanitize_path(raw_path)
            if policy._grants.get(session_id):
                policy.assert_permission(canonical, FilePermissionScope.WRITE, session_id=session_id)
        except Exception as e:
            return ActionResult.execution_failure(
                action="files.write",
                error=f"Security violation: {e}",
                error_type=type(e).__name__,
            )

        if canonical.exists() and not overwrite:
            return ActionResult.execution_failure(
                action="files.write",
                error=f"File already exists and overwrite=False: {canonical}",
                error_type="FileExistsError",
            )

        writer = get_safe_file_writer()
        write_res = writer.write_atomic(
            target_path=canonical,
            content=content,
            session_id=session_id,
            create_backup=True,
        )

        if not write_res.success:
            return ActionResult.execution_failure(
                action="files.write",
                error=write_res.error or "Safe write failed",
                error_type="SafeWriteError",
            )

        return ActionResult.execution_success(
            action="files.write",
            message=f"Successfully wrote {write_res.bytes_written} bytes to {canonical.name}",
            data={
                "file_path": str(canonical),
                "bytes_written": write_res.bytes_written,
                "content_sha256": write_res.content_sha256,
                "is_overwrite": write_res.is_overwrite,
                "backup_path": str(write_res.backup_path) if write_res.backup_path else None,
            },
        )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        raw_path = params.get("file_path", "").strip()
        try:
            canonical = get_path_sanitizer().sanitize_path(raw_path)
            if canonical.exists():
                result.verification_status = VerificationStatus.VERIFIED.value
                result.verified = True
            else:
                result.verification_status = VerificationStatus.FAILED.value
                result.verified = False
        except Exception:
            result.verification_status = VerificationStatus.FAILED.value
            result.verified = False
        return result


class FileCreateTool(BaseTool):
    """Tool explicitly for creating new files (fails if file already exists)."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="files.create",
            description="Create a new file with content. Fails if the file already exists.",
            parameters={
                "file_path": ToolParameter(
                    name="file_path",
                    type_name="string",
                    description="The destination file path to create.",
                    required=True,
                ),
                "content": ToolParameter(
                    name="content",
                    type_name="string",
                    description="Initial text content for the new file.",
                    required=True,
                ),
            },
        )
        super().__init__(
            name="files.create",
            description="Create a new file.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["filesystem"],
            timeout=15.0,
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.NON_IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        raw_path = params.get("file_path", "").strip()
        content = params.get("content", "")

        if not raw_path:
            return ActionResult.execution_failure(
                action="files.create",
                error="Parameter 'file_path' must not be empty.",
                error_type="InvalidParameterError",
            )

        sanitizer = get_path_sanitizer()
        policy = get_filesystem_policy()
        session_id = getattr(context, "session_id", "default_session") if context else "default_session"

        try:
            canonical = sanitizer.sanitize_path(raw_path)
            if policy._grants.get(session_id):
                policy.assert_permission(canonical, FilePermissionScope.WRITE, session_id=session_id)
        except Exception as e:
            return ActionResult.execution_failure(
                action="files.create",
                error=f"Security violation: {e}",
                error_type=type(e).__name__,
            )

        if canonical.exists():
            return ActionResult.execution_failure(
                action="files.create",
                error=f"File already exists: {canonical}. Use files.write with overwrite=True to modify existing files.",
                error_type="FileExistsError",
            )

        writer = get_safe_file_writer()
        write_res = writer.create_new_atomic(
            target_path=canonical,
            content=content,
            session_id=session_id,
        )

        if not write_res.success:
            return ActionResult.execution_failure(
                action="files.create",
                error=write_res.error or "Failed to create file",
                error_type="SafeWriteError",
            )

        return ActionResult.execution_success(
            action="files.create",
            message=f"Successfully created file {canonical.name} ({write_res.bytes_written} bytes)",
            data={
                "file_path": str(canonical),
                "bytes_written": write_res.bytes_written,
                "content_sha256": write_res.content_sha256,
            },
        )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        raw_path = params.get("file_path", "").strip()
        try:
            canonical = get_path_sanitizer().sanitize_path(raw_path)
            result.verified = canonical.exists() and canonical.is_file()
            result.verification_status = VerificationStatus.VERIFIED.value if result.verified else VerificationStatus.FAILED.value
        except Exception:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED.value
        return result


class FileMoveTool(BaseTool):
    """Tool for moving or renaming files with source and destination validation."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="files.move",
            description="Move or rename a file or directory from source to destination.",
            parameters={
                "source_path": ToolParameter(
                    name="source_path",
                    type_name="string",
                    description="The source file or directory path.",
                    required=True,
                ),
                "destination_path": ToolParameter(
                    name="destination_path",
                    type_name="string",
                    description="The destination path.",
                    required=True,
                ),
                "overwrite": ToolParameter(
                    name="overwrite",
                    type_name="boolean",
                    description="Whether to overwrite existing destination (default: False).",
                    required=False,
                    default=False,
                ),
            },
        )
        super().__init__(
            name="files.move",
            description="Move or rename a file or directory.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["filesystem"],
            timeout=15.0,
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.NON_IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def evaluate_dynamic_risk(self, params: Dict[str, Any]) -> Any:
        """Escalates to confirmation required if destination already exists."""
        dest = (params.get("destination_path") or "").strip()
        if dest:
            try:
                sanitized = str(get_path_sanitizer().sanitize_path(dest))
                if os.path.exists(sanitized):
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
        raw_src = params.get("source_path", "").strip()
        raw_dest = params.get("destination_path", "").strip()
        overwrite = params.get("overwrite", False)

        if not raw_src or not raw_dest:
            return ActionResult.execution_failure(
                action="files.move",
                error="Both 'source_path' and 'destination_path' are required.",
                error_type="InvalidParameterError",
            )

        sanitizer = get_path_sanitizer()
        policy = get_filesystem_policy()
        session_id = getattr(context, "session_id", "default_session") if context else "default_session"

        try:
            can_src = sanitizer.sanitize_path(raw_src)
            can_dest = sanitizer.sanitize_path(raw_dest)

            if policy._grants.get(session_id):
                policy.assert_permission(can_src, FilePermissionScope.READ, session_id=session_id)
                policy.assert_permission(can_src, FilePermissionScope.DELETE, session_id=session_id)
                policy.assert_permission(can_dest, FilePermissionScope.WRITE, session_id=session_id)
        except Exception as e:
            return ActionResult.execution_failure(
                action="files.move",
                error=f"Security violation: {e}",
                error_type=type(e).__name__,
            )

        if not can_src.exists():
            return ActionResult.execution_failure(
                action="files.move",
                error=f"Source path does not exist: {can_src}",
                error_type="FileNotFoundError",
            )

        # Prevent moving a directory into its own descendant
        if can_src.is_dir():
            try:
                if can_dest == can_src or can_dest.is_relative_to(can_src):
                    return ActionResult.execution_failure(
                        action="files.move",
                        error=f"Cannot move directory '{can_src}' into its own descendant '{can_dest}'.",
                        error_type="CircularMoveError",
                    )
            except (AttributeError, ValueError):
                pass

        if can_dest.exists() and not overwrite:
            return ActionResult.execution_failure(
                action="files.move",
                error=f"Destination already exists and overwrite=False: {can_dest}",
                error_type="FileExistsError",
            )

        try:
            assert_no_reparse_chain(raw_src, can_src, sanitizer.allowed_roots)
            assert_no_reparse_chain(raw_dest, can_dest, sanitizer.allowed_roots)
            if os.path.lexists(can_src) and is_reparse_point(can_src):
                return ActionResult.execution_failure(
                    action="files.move",
                    error=f"Security violation: Source became a symlink/reparse point before move: '{can_src}'.",
                    error_type="SecurityViolationError",
                )
            if os.path.lexists(can_dest) and is_reparse_point(can_dest):
                return ActionResult.execution_failure(
                    action="files.move",
                    error=f"Security violation: Destination is a symlink/reparse point: '{can_dest}'.",
                    error_type="SecurityViolationError",
                )
            can_dest.parent.mkdir(parents=True, exist_ok=True)
            assert_no_reparse_chain(can_dest.parent, can_dest.parent.resolve(), sanitizer.allowed_roots)
            if can_dest.exists() and overwrite:
                # Remove destination safely first
                if can_dest.is_dir():
                    shutil.rmtree(can_dest)
                else:
                    os.remove(can_dest)

            shutil.move(str(can_src), str(can_dest))

            return ActionResult.execution_success(
                action="files.move",
                message=f"Successfully moved '{can_src.name}' to '{can_dest}'",
                data={"source_path": str(can_src), "destination_path": str(can_dest)},
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action="files.move",
                error=f"Error moving path: {exc}",
                error_type=type(exc).__name__,
            )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        raw_dest = params.get("destination_path", "").strip()
        try:
            can_dest = get_path_sanitizer().sanitize_path(raw_dest)
            result.verified = can_dest.exists()
            result.verification_status = VerificationStatus.VERIFIED.value if result.verified else VerificationStatus.FAILED.value
        except Exception:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED.value
        return result


class FileDeleteTool(BaseTool):
    """Tool for deleting files with recoverable trash destination."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="files.delete",
            description="Delete a file or directory at the specified path (moves to recoverable trash).",
            parameters={
                "path": ToolParameter(
                    name="path",
                    type_name="string",
                    description="The file or directory path to delete.",
                    required=True,
                ),
                "recursive": ToolParameter(
                    name="recursive",
                    type_name="boolean",
                    description="Recursively delete non-empty directories (default: False).",
                    required=False,
                    default=False,
                ),
            },
        )
        super().__init__(
            name="files.delete",
            description="Delete a file or directory.",
            input_schema=schema,
            permission_level=PermissionLevel.CONFIRMATION_REQUIRED,
            required_resources=["filesystem"],
            timeout=15.0,
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.NON_IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        raw_path = (params.get("path") or params.get("file_path") or "").strip()
        recursive = params.get("recursive", False)

        if not raw_path:
            return ActionResult.execution_failure(
                action="files.delete",
                error="Parameter 'path' must not be empty.",
                error_type="InvalidParameterError",
            )

        sanitizer = get_path_sanitizer()
        policy = get_filesystem_policy()
        session_id = getattr(context, "session_id", "default_session") if context else "default_session"

        try:
            canonical = sanitizer.sanitize_path(raw_path)
            if policy._grants.get(session_id):
                policy.assert_permission(canonical, FilePermissionScope.DELETE, session_id=session_id)
        except Exception as e:
            return ActionResult.execution_failure(
                action="files.delete",
                error=f"Security violation: {e}",
                error_type=type(e).__name__,
            )

        if not canonical.exists():
            return ActionResult.execution_failure(
                action="files.delete",
                error=f"Path does not exist: {canonical}",
                error_type="FileNotFoundError",
            )

        writer = get_safe_file_writer()
        success, msg, trash_path = writer.safe_delete(
            target_path=canonical,
            recursive=recursive,
            session_id=session_id,
        )

        if not success:
            return ActionResult.execution_failure(
                action="files.delete",
                error=msg,
                error_type="DeleteFailedError",
            )

        return ActionResult.execution_success(
            action="files.delete",
            message=f"Successfully deleted {canonical.name} (recoverable in trash)",
            data={
                "deleted_path": str(canonical),
                "trash_destination": str(trash_path) if trash_path else None,
                "recoverable": True,
            },
        )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        raw_path = (params.get("path") or params.get("file_path") or "").strip()
        try:
            canonical = get_path_sanitizer().sanitize_path(raw_path)
            result.verified = not canonical.exists()
            result.verification_status = VerificationStatus.VERIFIED.value if result.verified else VerificationStatus.FAILED.value
        except Exception:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED.value
        return result


class FileDiscoverProjectTool(BaseTool):
    """Read-only contextual Git project discovery without hardcoded paths."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="files.discover_project",
            description="Discover a local Git project by natural-language name using bounded dev-root search.",
            parameters={
                "query": ToolParameter(
                    name="query",
                    type_name="string",
                    description="Project name or natural-language phrase (e.g., 'AI Assistant').",
                    required=True,
                ),
                "workspace_hint": ToolParameter(
                    name="workspace_hint",
                    type_name="string",
                    description="Optional current workspace directory hint.",
                    required=False,
                    default="",
                ),
            },
        )
        super().__init__(
            name="files.discover_project",
            description="Discover a local Git project safely.",
            input_schema=schema,
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=["filesystem"],
            timeout=10.0,
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=False,
            supports_cancellation=True,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        from capabilities.filesystem.project_discovery import discover_project

        query = (params.get("query") or "").strip()
        if not query:
            return ActionResult.execution_failure(
                action=self.name,
                error="Parameter 'query' must not be empty.",
                error_type="InvalidParameterError",
            )
        session_id = getattr(context, "session_id", "default_session") if context else "default_session"
        hint = (params.get("workspace_hint") or "").strip() or None
        roots = params.get("roots")
        res = discover_project(
            query,
            workspace_hint=hint,
            roots=roots if isinstance(roots, list) else None,
            session_id=session_id,
        )
        if res.status == "RESOLVED" and res.selected is not None:
            return ActionResult.execution_success(
                action=self.name,
                message=f"Found project '{res.selected.name}' at {res.selected.path}",
                data=res.to_dict(),
                verified=True,
                verification_status=VerificationStatus.VERIFIED.value,
            )
        if res.status == "AMBIGUOUS":
            return ActionResult(
                success=False,
                action=self.name,
                message=res.clarification_question or f"Multiple repositories matched '{query}'.",
                error_type="AMBIGUOUS_PROJECT",
                status="AMBIGUOUS_PROJECT",
                execution_status=ExecutionStatus.WAITING_FOR_CONFIRMATION.value,
                verification_status=VerificationStatus.UNAVAILABLE.value,
                data=res.to_dict(),
            )
        return ActionResult.execution_failure(
            action=self.name,
            error=f"No matching Git project found for '{query}'.",
            error_type="ProjectNotFoundError",
            data=res.to_dict(),
        )


__all__ = [
    "FileListTool",
    "FileReadTool",
    "FileWriteTool",
    "FileCreateTool",
    "FileMoveTool",
    "FileDeleteTool",
    "FileDiscoverProjectTool",
]
