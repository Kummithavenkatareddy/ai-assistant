"""
Antigravity Environment Tool Adapter for Sam V2.
Migrated to execution/adapters/antigravity.py during Phase E7.
"""

import os
import platform
import shutil
import sys
from typing import Dict, Any, Optional

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from execution.tools.base import BaseTool
from contracts.schemas import (
    ToolSchema,
    PermissionLevel,
    IdempotencyMode,
    RetryPolicy,
)


class AntigravityStatusTool(BaseTool):
    """Tool for checking local environment health and workspace diagnostics."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="antigravity.status",
            description="Query local system resources, OS version, and assistant diagnostics.",
            parameters={},
        )
        super().__init__(
            name="antigravity.status",
            description="Query environment status.",
            input_schema=schema,
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=["system.diagnostics"],
            timeout=5.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=False,
            supports_cancellation=False,
        )

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        # Check if antigravity / agy cli is available
        agy_cli = shutil.which("agy") or shutil.which("antigravity")
        if not agy_cli:
            return ActionResult.execution_failure(
                action="antigravity.status",
                error="Antigravity CLI is not yet available in the system PATH.",
                error_type="IntegrationUnavailableError",
            )

        info = {
            "platform": platform.platform(),
            "python_version": sys.version,
            "cli_path": agy_cli,
            "status": "ready",
        }
        return ActionResult.execution_success(
            action="antigravity.status",
            message="Retrieved Antigravity system environment diagnostics.",
            data=info,
        )


__all__ = ["AntigravityStatusTool"]
