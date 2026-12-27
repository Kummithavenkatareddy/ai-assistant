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
from capabilities.terminal.driver import (
    RiskLevel,
    evaluate_risk,
    execute_argv,
    execute_command,
    inspect_repository,
    run_readonly_git,
)
from capabilities.terminal.verification import TerminalVerifier


class TerminalExecuteTool(BaseTool):
    """
    Tool for executing terminal commands with strict risk gating, denylist filtering,
    structured argv / explicit cwd execution, and shell escape protections.
    """

    def __init__(self) -> None:
        schema = ToolSchema(
            name="terminal.execute",
            description="Execute a shell command or structured argv with security sandboxing and output capture.",
            parameters={
                "command": ToolParameter(
                    name="command",
                    type_name="string",
                    description="The shell command string to execute (e.g., 'git status', 'dir').",
                    required=True,
                ),
                "cwd": ToolParameter(
                    name="cwd",
                    type_name="string",
                    description="Optional explicit working directory for command execution.",
                    required=False,
                    default=None,
                ),
                "argv": ToolParameter(
                    name="argv",
                    type_name="array",
                    description="Optional structured argument array (runs with shell=False).",
                    required=False,
                    default=None,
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
        raw_argv = params.get("argv")
        cwd = params.get("cwd")
        command = (params.get("command") or "").strip()
        if not command and isinstance(raw_argv, list) and raw_argv:
            command = " ".join(str(a) for a in raw_argv).strip()
        timeout = int(params.get("timeout", 30))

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

        # 3. Execute command via structured argv (preferred, shell=False) or shell command
        exit_code = 0
        if isinstance(raw_argv, list) and raw_argv:
            ok, output, exit_code = execute_argv(
                raw_argv, cwd=cwd, timeout=timeout, cancellation_token=cancellation_token
            )
        else:
            ok, output = execute_command(
                command, timeout=timeout, cancellation_token=cancellation_token, cwd=cwd
            )
            exit_code = 0 if ok else 1

        if ok:
            return ActionResult.execution_success(
                action="terminal.execute",
                message=f"Command executed successfully: {command}",
                output=output,
                data={
                    "command": command,
                    "cwd": str(cwd) if cwd else None,
                    "stdout": output,
                    "output": output,
                    "exit_code": 0,
                    "returncode": 0,
                    "completed": True,
                    "untrusted_output": True,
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
                    "cwd": str(cwd) if cwd else None,
                    "stderr": output,
                    "completed": not (is_cancelled or is_timed_out),
                    "untrusted_output": True,
                    **(
                        {"exit_code": exit_code or 1, "returncode": exit_code or 1}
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


class TerminalGitInspectTool(BaseTool):
    """Strictly read-only Git repository inspection tool (structured argv, shell=False)."""

    def __init__(self) -> None:
        schema = ToolSchema(
            name="terminal.git_inspect",
            description="Inspect a Git repository safely (status, branch, recent commits, diff stat, remotes, docs).",
            parameters={
                "repo_path": ToolParameter(
                    name="repo_path",
                    type_name="string",
                    description="Path to the Git repository. Uses verified session project context when omitted.",
                    required=False,
                    default="",
                ),
                "query_kind": ToolParameter(
                    name="query_kind",
                    type_name="string",
                    description="Inspection kind: 'status', 'branch', 'log', 'diff', 'remotes', or 'full'.",
                    required=False,
                    default="full",
                ),
                "timeout": ToolParameter(
                    name="timeout",
                    type_name="integer",
                    description="Execution timeout in seconds.",
                    required=False,
                    default=15,
                ),
            },
        )
        super().__init__(
            name="terminal.git_inspect",
            description="Read-only Git repository inspection.",
            input_schema=schema,
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=["terminal"],
            timeout=20.0,
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def evaluate_dynamic_risk(self, params: Dict[str, Any]) -> PermissionLevel:
        return PermissionLevel.READ_ONLY

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        from capabilities.filesystem.project_discovery import get_project_context_cache

        session_id = getattr(context, "session_id", "default_session") if context else "default_session"
        raw_repo = (params.get("repo_path") or "").strip()
        if raw_repo and any(tok in raw_repo.lower() for tok in ("path/to/", "<repo", "your_project")):
            raw_repo = ""
        if not raw_repo:
            cached = get_project_context_cache().get_active_project(session_id)
            if cached:
                raw_repo = cached["path"]
        if not raw_repo:
            return ActionResult.execution_failure(
                action=self.name,
                error="No repository path provided and no verified project in session context.",
                error_type="MissingRepositoryError",
            )

        timeout = int(params.get("timeout", 15))
        query_kind = str(params.get("query_kind") or "full").strip().lower()
        info = inspect_repository(raw_repo, timeout=timeout, cancellation_token=cancellation_token, query_kind=query_kind)
        if not info.get("ok"):
            return ActionResult.execution_failure(
                action=self.name,
                error=info.get("error") or "Repository inspection failed.",
                error_type="GitInspectError",
                data={"repo_path": raw_repo, "exit_code": info.get("exit_code", 1), "completed": True},
            )

        get_project_context_cache().record_verified(session_id, info["repo_path"], info.get("repo_name", ""))

        if query_kind == "branch":
            summary = f"{info['repo_name']} is on branch '{info['branch']}'."
        elif query_kind == "log":
            summary = f"Latest commit in {info['repo_name']}: {info['latest_commit'] or '(none)'}"
        elif query_kind == "remotes":
            summary = f"Remotes for {info['repo_name']} (local refs only): {info['remotes'] or '(none)'}"
        else:
            state = "clean" if info["is_clean"] else (
                f"{len(info['staged_files'])} staged, {len(info['unstaged_files'])} unstaged, "
                f"{len(info['untracked_files'])} untracked"
            )
            summary = (
                f"{info['repo_name']} ({info['branch']}): {state}. "
                f"Latest commit: {info['latest_commit'] or '(none)'}."
            )

        return ActionResult.execution_success(
            action=self.name,
            message=summary,
            output=summary,
            data={
                **info,
                "query_kind": query_kind,
                "returncode": 0,
                "completed": True,
                "voice_summary": summary,
            },
        )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        verif_ctx: Dict[str, Any] = {}
        if isinstance(context, dict):
            verif_ctx.update(context)
        return TerminalVerifier().verify(result, context=verif_ctx)


__all__ = ["TerminalExecuteTool", "TerminalGitInspectTool"]
