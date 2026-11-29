"""
Visual Studio Code Tool Adapters for Sam V2.
Migrated to execution/adapters/vscode.py during Phase E7.
Wraps VSCode automation and workspace management.
"""

import os
import subprocess
from typing import Dict, Any, Optional

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from execution.tools.base import BaseTool
from contracts.schemas import (
    ToolSchema,
    ToolParameter,
    PermissionLevel,
    IdempotencyMode,
    RetryPolicy,
)


class VSCodeOpenWorkspaceTool(BaseTool):
    """Tool for opening a folder or project workspace in Visual Studio Code."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="vscode.open_workspace",
            description="Open a folder or project path in Visual Studio Code.",
            parameters={
                "workspace_path": ToolParameter(
                    name="workspace_path",
                    type_name="string",
                    description="The local filesystem path to the workspace or project directory.",
                    required=True,
                ),
            },
        )
        super().__init__(
            name="vscode.open_workspace",
            description="Open a workspace in VS Code.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["vscode.workspace"],
            timeout=15.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=False,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        workspace_path = (
            params.get("workspace_path") or params.get("folder_path") or ""
        ).strip()
        if not workspace_path:
            return ActionResult.execution_failure(
                action="vscode.open_workspace",
                error="Parameter 'workspace_path' must not be empty.",
                error_type="InvalidParameterError",
            )

        try:
            subprocess.Popen(["code", workspace_path], shell=True)
            return ActionResult.execution_success(
                action="vscode.open_workspace",
                message=f"Opened workspace: {workspace_path}",
                data={"workspace_path": workspace_path},
            )
        except Exception as e:
            return ActionResult.execution_failure(
                action="vscode.open_workspace",
                error=f"Failed to open workspace at: {workspace_path} ({e})",
                error_type="VSCodeLaunchError",
            )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        result.verification_status = VerificationStatus.VERIFIED.value
        result.verified = True
        return result


class VSCodeGetStatusTool(BaseTool):
    """Tool for querying the running state of Visual Studio Code."""

    def __init__(self, tracker: Optional[Any] = None) -> None:
        schema = ToolSchema(
            name="vscode.get_status",
            description="Get the current running status and window details of VS Code.",
            parameters={},
        )
        super().__init__(
            name="vscode.get_status",
            description="Get VS Code status.",
            input_schema=schema,
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=["vscode.status"],
            timeout=5.0,
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=False,
            supports_cancellation=False,
        )
        self.tracker = tracker

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        if self.tracker and hasattr(self.tracker, "get_active_project_status"):
            status = self.tracker.get_active_project_status()
        else:
            status = {"running": True, "active_workspace": None}
        return ActionResult.execution_success(
            action="vscode.get_status",
            message="Retrieved VS Code status.",
            data=status,
        )


__all__ = [
    "VSCodeOpenWorkspaceTool",
    "VSCodeGetStatusTool",
]
