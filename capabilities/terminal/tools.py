"""
Terminal Execution Tool Adapter for Sam V2.
Migrated to execution/adapters/terminal.py during Phase E7.
Wraps actions.terminal_actions and enforces strict security and risk evaluation.
"""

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
from capabilities.terminal.driver import evaluate_risk, execute_command, RiskLevel
from capabilities.terminal.verification import TerminalVerifier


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
            has_verification=True,
            supports_cancellation=True,
        )

    def evaluate_dynamic_risk(self, params: Dict[str, Any]) -> PermissionLevel:
        """Evaluates shell command risk dynamically using terminal security rules."""
        command = params.get("command", "").strip()
        if not command:
            return self.permission_level
        is_allowed, risk_level, reason = evaluate_risk(command)
        if not is_allowed or risk_level == RiskLevel.DANGEROUS:
            return PermissionLevel.DANGEROUS
        elif risk_level == RiskLevel.MODERATE:
            return PermissionLevel.CONFIRMATION_REQUIRED
        return PermissionLevel.SAFE_WRITE

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        command = params.get("command", "").strip()
        timeout = params.get("timeout", 30)

        if not command:
            return ActionResult.execution_failure(
                action="terminal.execute",
                error="Parameter 'command' must not be empty.",
                error_type="InvalidParameterError",
            )

        # 1. Evaluate command security risk
        is_allowed, risk_level, reason = evaluate_risk(command)
        if not is_allowed:
            return ActionResult.execution_failure(
                action="terminal.execute",
                error=f"Command execution blocked: {reason}",
                error_type="SecurityPermissionDenied",
                data={"command": command, "risk_level": risk_level.name},
            )

        # 2. Check for cancellation
        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action="terminal.execute",
                error=f"Command '{command}' cancelled before execution.",
                error_type="CancelledError",
            )

        # 3. Execute command synchronously via terminal_actions
        ok, output = execute_command(command, timeout=timeout, cancellation_token=cancellation_token)
        if ok:
            return ActionResult.execution_success(
                action="terminal.execute",
                message=f"Command executed successfully: {command}",
                output=output,
                data={
                    "command": command,
                    "stdout": output,
                    "output": output,
                    "exit_code": 0,
                    "returncode": 0,
                    "completed": True,
                },
            )
        else:
            lower_out = str(output or "").lower()
            is_cancelled = (
                (cancellation_token and getattr(cancellation_token, "is_cancelled", False))
                or "cancelled" in lower_out
            )
            is_timed_out = "timed out" in lower_out
            err_type = "CancelledError" if is_cancelled else ("TimeoutError" if is_timed_out else "CommandExecutionError")
            res = ActionResult.execution_failure(
                action="terminal.execute",
                error=f"Command failed or returned non-zero exit code: {output}",
                error_type=err_type,
                output=output,
                data={
                    "command": command,
                    "stderr": output,
                    "completed": not (is_cancelled or is_timed_out),
                    **(
                        {"exit_code": 1, "returncode": 1}
                        if not (is_cancelled or is_timed_out)
                        else {}
                    ),
                },
            )
            if is_cancelled:
                res["execution_status"] = ExecutionStatus.CANCELLED.value
            elif is_timed_out:
                res["execution_status"] = ExecutionStatus.TIMEOUT.value
            return res

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        """Delegate read-only exit-code and postcondition verification to canonical TerminalVerifier."""
        verif_ctx: Dict[str, Any] = {}
        if isinstance(context, dict):
            verif_ctx.update(context)
        elif context is not None and hasattr(context, "metadata") and isinstance(context.metadata, dict):
            verif_ctx.update(context.metadata)
        verif_ctx.setdefault("command", params.get("command", ""))
        return TerminalVerifier().verify(result, context=verif_ctx)


__all__ = ["TerminalExecuteTool"]
