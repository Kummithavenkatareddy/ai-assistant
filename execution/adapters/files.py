"""
File Management Tool Adapters for Sam V2.
Migrated to execution/adapters/files.py during Phase E7.
Provides sandboxed, deterministic filesystem interactions.
"""

import os
import shutil
from typing import Dict, Any, Optional, List

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from contracts.tool import BaseTool
from contracts.schemas import (
    ToolSchema,
    ToolParameter,
    PermissionLevel,
    IdempotencyMode,
    RetryPolicy,
)


class FileListTool(BaseTool):
    """Tool for listing directory contents."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="files.list",
            description="List files and directories within a given directory path.",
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
        path = params.get("directory_path", "").strip()
        if not path:
            return ActionResult.execution_failure(
                action="files.list",
                error="Parameter 'directory_path' must not be empty.",
                error_type="InvalidParameterError",
            )

        try:
            from execution.security.path_sanitizer import get_path_sanitizer
            path = str(get_path_sanitizer().sanitize_path(path))
        except Exception as e:
            return ActionResult.execution_failure(
                action="files.list",
                error=f"Security violation: {e}",
                error_type=type(e).__name__,
            )

        if not os.path.exists(path):
            return ActionResult.execution_failure(
                action="files.list",
                error=f"Directory does not exist: {path}",
                error_type="FileNotFoundError",
            )

        if not os.path.isdir(path):
            return ActionResult.execution_failure(
                action="files.list",
                error=f"Path is a file, not a directory: {path}",
                error_type="NotADirectoryError",
            )

        try:
            entries = os.listdir(path)
            items = []
            for entry in entries:
                full_p = os.path.join(path, entry)
                is_dir = os.path.isdir(full_p)
                size_bytes = os.path.getsize(full_p) if not is_dir else 0
                items.append({
                    "name": entry,
                    "is_directory": is_dir,
                    "size_bytes": size_bytes,
                })

            return ActionResult.execution_success(
                action="files.list",
                message=f"Found {len(items)} items in {path}",
                data={"path": path, "items": items, "entries": entries, "count": len(items)},
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action="files.list",
                error=f"Failed to list directory: {exc}",
                error_type=type(exc).__name__,
            )


class FileReadTool(BaseTool):
    """Tool for reading file contents."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="files.read",
            description="Read text or code contents from a specified file path.",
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
                    description="Maximum bytes to read (default: 65536).",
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

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        file_path = params.get("file_path", "").strip()
        max_bytes = params.get("max_bytes", 65536)

        if not file_path:
            return ActionResult.execution_failure(
                action="files.read",
                error="Parameter 'file_path' must not be empty.",
                error_type="InvalidParameterError",
            )

        try:
            from execution.security.path_sanitizer import get_path_sanitizer
            file_path = str(get_path_sanitizer().sanitize_path(file_path))
        except Exception as e:
            return ActionResult.execution_failure(
                action="files.read",
                error=f"Security violation: {e}",
                error_type=type(e).__name__,
            )

        if not os.path.exists(file_path):
            return ActionResult.execution_failure(
                action="files.read",
                error=f"File not found: {file_path}",
                error_type="FileNotFoundError",
            )

        try:
            with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read(max_bytes)

            return ActionResult.execution_success(
                action="files.read",
                message=f"Successfully read {len(content)} characters from {file_path}",
                output=content,
                data={"file_path": file_path, "content": content, "size": len(content)},
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action="files.read",
                error=f"Error reading file '{file_path}': {exc}",
                error_type=type(exc).__name__,
            )


class FileWriteTool(BaseTool):
    """Tool for creating or overwriting files."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="files.write",
            description="Write text content to a destination file path.",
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

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        file_path = params.get("file_path", "").strip()
        content = params.get("content", "")
        overwrite = params.get("overwrite", False)

        if not file_path:
            return ActionResult.execution_failure(
                action="files.write",
                error="Parameter 'file_path' must not be empty.",
                error_type="InvalidParameterError",
            )

        try:
            from execution.security.path_sanitizer import get_path_sanitizer
            file_path = str(get_path_sanitizer().sanitize_path(file_path))
        except Exception as e:
            return ActionResult.execution_failure(
                action="files.write",
                error=f"Security violation: {e}",
                error_type=type(e).__name__,
            )

        if os.path.exists(file_path) and not overwrite:
            return ActionResult.execution_failure(
                action="files.write",
                error=f"File already exists and overwrite=False: {file_path}",
                error_type="FileExistsError",
            )

        try:
            parent = os.path.dirname(file_path)
            if parent and not os.path.exists(parent):
                os.makedirs(parent, exist_ok=True)

            with open(file_path, "w", encoding="utf-8") as f:
                f.write(content)

            return ActionResult.execution_success(
                action="files.write",
                message=f"Successfully wrote {len(content)} characters to {file_path}",
                data={"file_path": file_path, "bytes_written": len(content)},
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action="files.write",
                error=f"Error writing file '{file_path}': {exc}",
                error_type=type(exc).__name__,
            )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        file_path = params.get("file_path", "").strip()
        if os.path.exists(file_path):
            result.verification_status = VerificationStatus.VERIFIED.value
            result.verified = True
        else:
            result.verification_status = VerificationStatus.FAILED.value
            result.verified = False
        return result


class FileDeleteTool(BaseTool):
    """Tool for deleting files with confirmation required."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="files.delete",
            description="Delete a file or directory at the specified path.",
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
        target_path = (params.get("path") or params.get("file_path") or "").strip()
        recursive = params.get("recursive", False)

        if not target_path:
            return ActionResult.execution_failure(
                action="files.delete",
                error="Parameter 'path' must not be empty.",
                error_type="InvalidParameterError",
            )

        try:
            from execution.security.path_sanitizer import get_path_sanitizer
            target_path = str(get_path_sanitizer().sanitize_path(target_path))
        except Exception as e:
            return ActionResult.execution_failure(
                action="files.delete",
                error=f"Security violation: {e}",
                error_type=type(e).__name__,
            )

        if not os.path.exists(target_path):
            return ActionResult.execution_failure(
                action="files.delete",
                error=f"Path does not exist: {target_path}",
                error_type="FileNotFoundError",
            )

        if os.path.isdir(target_path) and not recursive:
            return ActionResult.execution_failure(
                action="files.delete",
                error=f"Path is a directory: {target_path}",
                error_type="IsADirectoryError",
            )

        try:
            if os.path.isdir(target_path):
                shutil.rmtree(target_path)
            else:
                os.remove(target_path)

            return ActionResult.execution_success(
                action="files.delete",
                message=f"Successfully deleted {target_path}",
                data={"deleted_path": target_path},
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action="files.delete",
                error=f"Error deleting path '{target_path}': {exc}",
                error_type=type(exc).__name__,
            )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        target_path = params.get("path", "").strip()
        if not os.path.exists(target_path):
            result.verification_status = VerificationStatus.VERIFIED.value
            result.verified = True
        else:
            result.verification_status = VerificationStatus.FAILED.value
            result.verified = False
        return result


__all__ = [
    "FileListTool",
    "FileReadTool",
    "FileWriteTool",
    "FileDeleteTool",
]
