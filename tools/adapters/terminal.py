"""
Terminal Execution Tool Adapter for Sam V2.
Wraps existing actions.terminal_actions and enforces strict security and risk evaluation.
"""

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
from actions.terminal_actions import evaluate_risk, execute_command, RiskLevel


class TerminalExecuteTool(BaseTool):
    """
    Tool for executing terminal commands with strict risk gating, denylist filtering,
    and shell escape protections.
    """

    def __init__(self) -> None:
        schema = ToolSchema(
            name="terminal.execute",
            description="Execute a shell command with security sandboxing and output capture.",
            parameters={
                "command": ToolParameter(
                    name="command",
                    type_name="string",
                    description="The shell command string to execute (e.g., 'git status', 'dir').",
                    required=True,
                ),
                "timeout": ToolParameter(
                    name="timeout",
                    type_name="integer",
                    description="Execution timeout in seconds.",
                    required=False,
                    default=30,
                ),
            },
        )
        super().__init__(
            name="terminal.execute",
            description="Execute a safe shell command.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["terminal"],
            timeout=35.0,
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.NON_IDEMPOTENT,
            has_verification=False,
            supports_cancellation=True,
        )

    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ActionResult:
        command = params.get("command", "").strip()
        timeout = int(params.get("timeout", 30))

        if not command:
            return ActionResult.execution_failure(
                action=self.name,
                error="Parameter 'command' cannot be empty.",
                error_type="InvalidArgumentsError",
            )

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Command execution cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        # 1. Evaluate command security and denylist
        is_allowed, risk, reason = evaluate_risk(command)
        if not is_allowed:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Command execution blocked by security policy: {reason}",
                error_type="SecurityPermissionDenied",
            )

        # 2. Execute via existing terminal subsystem
        try:
            success, output = execute_command(command, timeout=timeout)
            if success:
                return ActionResult.execution_success(
                    action=self.name,
                    message=f"Command '{command}' executed successfully.",
                    data={"command": command, "output": output, "risk_level": risk.name},
                )
            else:
                return ActionResult.execution_failure(
                    action=self.name,
                    error=output or f"Command '{command}' exited with non-zero status.",
                    error_type="CommandExecutionError",
                )

        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Terminal execution error: {str(exc)}",
                error_type=type(exc).__name__,
            )
