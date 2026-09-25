"""
VS Code Workspace Automation Tool Adapters for Sam V2.
Wraps existing project tracking and workspace launching capabilities.
"""

import os
import subprocess
from typing import Dict, Any, Optional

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
from services.project_tracker import ProjectTracker


class VSCodeOpenWorkspaceTool(BaseTool):
    """
    Tool for opening a project workspace folder in Visual Studio Code.
    """

    def __init__(self) -> None:
        schema = ToolSchema(
            name="vscode.open_workspace",
            description="Open a workspace folder or project directory in Visual Studio Code.",
            parameters={
                "workspace_path": ToolParameter(
                    name="workspace_path",
                    type_name="string",
                    description="The path to the project directory or workspace file.",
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
            supports_cancellation=True,
        )

    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ActionResult:
        raw_path = params.get("workspace_path", "").strip()
        if not raw_path:
            return ActionResult.execution_failure(
                action=self.name,
                error="Parameter 'workspace_path' is required.",
                error_type="InvalidArgumentsError",
            )

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Workspace open cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        try:
            expanded = os.path.abspath(os.path.expanduser(raw_path))
            # Launch via code command line
            subprocess.Popen(f'code "{expanded}"', shell=True)
            return ActionResult.execution_success(
                action=self.name,
                message=f"Launched VS Code for workspace '{expanded}'",
                data={"workspace_path": expanded},
                verified=False,
                verification_status=VerificationStatus.UNAVAILABLE.value,
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Failed to launch VS Code: {str(exc)}",
                error_type=type(exc).__name__,
            )


class VSCodeGetStatusTool(BaseTool):
    """
    Tool for querying active VS Code / project tracker context.
    """

    def __init__(self, tracker: Optional[ProjectTracker] = None) -> None:
        self._tracker = tracker or ProjectTracker()
        schema = ToolSchema(
            name="vscode.get_status",
            description="Get the currently active VS Code project name, objectives, and open tasks.",
            parameters={},
        )
        super().__init__(
            name="vscode.get_status",
            description="Get active VS Code project status.",
            input_schema=schema,
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=["vscode.workspace"],
            timeout=5.0,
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
        try:
            status = self._tracker.get_active_project_status()
            return ActionResult.execution_success(
                action=self.name,
                message=f"Active project: {status.get('name', 'global')}",
                data=status,
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Failed to query project status: {str(exc)}",
                error_type=type(exc).__name__,
            )
