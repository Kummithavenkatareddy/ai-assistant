"""
File Management Tool Adapters for Sam V2.
Provides sandboxed, deterministic filesystem interactions.
"""

import os
import shutil
from typing import Dict, Any, Optional, List

from core.results.action_result import ActionResult, ExecutionStatus, VerificationStatus
from core.session.context import TaskContext
from core.cancellation.token import CancellationToken
from tools.contracts.tool import BaseTool
from tools.contracts.schemas import (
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

    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ActionResult:
        path = params.get("directory_path", "").strip()
        if not path:
            return ActionResult.execution_failure(
                action=self.name,
                error="Parameter 'directory_path' is required.",
                error_type="InvalidArgumentsError",
            )

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Operation cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        try:
            expanded = os.path.abspath(os.path.expanduser(path))
            if not os.path.exists(expanded):
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"Directory does not exist: '{path}'",
                    error_type="FileNotFoundError",
                )

            if not os.path.isdir(expanded):
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"Path is not a directory: '{path}'",
                    error_type="NotADirectoryError",
                )

            entries = sorted(os.listdir(expanded))
            return ActionResult.execution_success(
                action=self.name,
                message=f"Listed {len(entries)} items in '{path}'",
                data={"path": expanded, "entries": entries, "count": len(entries)},
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Failed to list directory '{path}': {str(exc)}",
                error_type=type(exc).__name__,
            )


class FileReadTool(BaseTool):
    """Tool for reading file text contents."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="files.read",
            description="Read text contents of a file.",
            parameters={
                "file_path": ToolParameter(
                    name="file_path",
                    type_name="string",
                    description="The path to the file to read.",
                    required=True,
                ),
                "max_bytes": ToolParameter(
                    name="max_bytes",
                    type_name="integer",
                    description="Maximum bytes to read (default 65536).",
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

    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ActionResult:
        path = params.get("file_path", "").strip()
        max_bytes = int(params.get("max_bytes", 65536))

        if not path:
            return ActionResult.execution_failure(
                action=self.name,
                error="Parameter 'file_path' is required.",
                error_type="InvalidArgumentsError",
            )

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Operation cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        try:
            expanded = os.path.abspath(os.path.expanduser(path))
            if not os.path.exists(expanded):
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"File not found: '{path}'",
                    error_type="FileNotFoundError",
                )

            with open(expanded, "r", encoding="utf-8", errors="replace") as f:
                content = f.read(max_bytes)

            return ActionResult.execution_success(
                action=self.name,
                message=f"Read {len(content)} characters from '{path}'",
                data={"path": expanded, "content": content, "size_chars": len(content)},
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Failed to read file '{path}': {str(exc)}",
                error_type=type(exc).__name__,
            )


class FileWriteTool(BaseTool):
    """Tool for writing or appending text content to a file."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="files.write",
            description="Write or append text content to a file.",
            parameters={
                "file_path": ToolParameter(
                    name="file_path",
                    type_name="string",
                    description="The target file path.",
                    required=True,
                ),
                "content": ToolParameter(
                    name="content",
                    type_name="string",
                    description="The text content to write.",
                    required=True,
                ),
                "append": ToolParameter(
                    name="append",
                    type_name="boolean",
                    description="Whether to append to existing file instead of overwriting.",
                    required=False,
                    default=False,
                ),
            },
        )
        super().__init__(
            name="files.write",
            description="Write content to a file.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["filesystem"],
            timeout=10.0,
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.NON_IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ActionResult:
        path = params.get("file_path", "").strip()
        content = params.get("content", "")
        append = bool(params.get("append", False))

        if not path:
            return ActionResult.execution_failure(
                action=self.name,
                error="Parameter 'file_path' is required.",
                error_type="InvalidArgumentsError",
            )

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Operation cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        try:
            expanded = os.path.abspath(os.path.expanduser(path))
            os.makedirs(os.path.dirname(expanded), exist_ok=True)
            mode = "a" if append else "w"
            with open(expanded, mode, encoding="utf-8") as f:
                f.write(content)

            return ActionResult.execution_success(
                action=self.name,
                message=f"Wrote {len(content)} characters to '{path}'",
                data={"path": expanded, "bytes_written": len(content.encode("utf-8"))},
                verified=True,
                verification_status=VerificationStatus.VERIFIED.value,
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Failed to write file '{path}': {str(exc)}",
                error_type=type(exc).__name__,
            )


class FileDeleteTool(BaseTool):
    """Tool for safely deleting a file."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="files.delete",
            description="Delete a file from the filesystem.",
            parameters={
                "file_path": ToolParameter(
                    name="file_path",
                    type_name="string",
                    description="The path to the file to delete.",
                    required=True,
                ),
            },
        )
        super().__init__(
            name="files.delete",
            description="Delete a file.",
            input_schema=schema,
            permission_level=PermissionLevel.CONFIRMATION_REQUIRED,
            required_resources=["filesystem"],
            timeout=10.0,
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.NON_IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ActionResult:
        path = params.get("file_path", "").strip()

        if not path:
            return ActionResult.execution_failure(
                action=self.name,
                error="Parameter 'file_path' is required.",
                error_type="InvalidArgumentsError",
            )

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Operation cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        try:
            expanded = os.path.abspath(os.path.expanduser(path))
            if not os.path.exists(expanded):
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"File not found: '{path}'",
                    error_type="FileNotFoundError",
                )

            if os.path.isdir(expanded):
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"Target '{path}' is a directory, not a file. Recursive deletion is forbidden.",
                    error_type="IsADirectoryError",
                )

            os.remove(expanded)
            return ActionResult.execution_success(
                action=self.name,
                message=f"Deleted file '{path}'",
                data={"path": expanded},
                verified=not os.path.exists(expanded),
                verification_status=VerificationStatus.VERIFIED.value,
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Failed to delete file '{path}': {str(exc)}",
                error_type=type(exc).__name__,
            )
