"""
Antigravity Integration Tool Adapter for Sam V2.
Encapsulates real environment inspection with explicit fallback when integration is not yet available.
"""

import shutil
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


class AntigravityStatusTool(BaseTool):
    """
    Tool for querying Antigravity agent or CLI status.
    Explicitly reports 'integration not yet available' if agy CLI is not configured on the host.
    """

    def __init__(self) -> None:
        schema = ToolSchema(
            name="antigravity.status",
            description="Query local Antigravity environment and workspace agent status.",
            parameters={},
        )
        super().__init__(
            name="antigravity.status",
            description="Query Antigravity status.",
            input_schema=schema,
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=["antigravity.workspace"],
            timeout=10.0,
            retry_policy=RetryPolicy(max_retries=0),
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
        # Check if agy CLI is installed on the host
        agy_path = shutil.which("agy")
        if not agy_path:
            return ActionResult.execution_failure(
                action=self.name,
                error="Antigravity integration not yet available: 'agy' CLI is not found on host system PATH.",
                error_type="IntegrationUnavailableError",
            )

        try:
            res = subprocess.run(
                [agy_path, "status"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if res.returncode == 0:
                return ActionResult.execution_success(
                    action=self.name,
                    message="Antigravity status retrieved successfully.",
                    data={"output": res.stdout.strip()},
                )
            else:
                return ActionResult.execution_failure(
                    action=self.name,
                    error=res.stderr.strip() or "agy status returned non-zero exit code.",
                    error_type="AntigravityCLIError",
                )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Failed to execute agy status: {str(exc)}",
                error_type=type(exc).__name__,
            )
