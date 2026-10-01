"""
Canonical Tool Calling Layer for Sam V2.
Migrated to execution/tools/calling_layer.py during Phase E7.
Acts as the authoritative, deterministic boundary between agents/scheduler and tool implementations.
"""

from __future__ import annotations

import time
import traceback
import logging
import threading
from typing import Dict, Any, Optional

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from contracts.tool import BaseTool
from contracts.schemas import PermissionLevel
from contracts.execution_identity import ExecutionIdentity
from core.session.context import TaskContext
from core.cancellation.token import CancellationToken
from execution.tools.registry import ToolRegistry, ToolNotFoundError
from execution.tools.request import ToolCallRequest
from security.permission_manager import PermissionManager, RiskLevel

logger = logging.getLogger(__name__)


class ToolCallingLayer:
    """
    Executes tool requests through the ToolRegistry with schema validation,
    permission checking, cancellation evaluation, shadow-mode dry-run simulation,
    and standardized ActionResult output.
    
    IMPORTANT: This layer is a strict contract boundary — it NEVER schedules DAG nodes,
    does NOT perform LLM reasoning, and does NOT directly invoke OS drivers.
    """

    def __init__(
        self,
        registry: ToolRegistry,
        permission_manager: Optional[PermissionManager] = None,
        is_shadow_mode: bool = False,
    ) -> None:
        self.registry = registry
        self.permission_manager = permission_manager or PermissionManager()
        self.is_shadow_mode = is_shadow_mode
        self._cache_lock = threading.RLock()
        self._idempotency_cache: Dict[str, ActionResult] = {}
        self._request_cache: Dict[str, ActionResult] = {}

    def execute(
        self,
        request: ToolCallRequest,
        context: Optional[TaskContext] = None,
    ) -> ActionResult:
        """Alias for execute_call."""
        return self.execute_call(request, context)

    def execute_call(
        self,
        request: ToolCallRequest,
        context: Optional[TaskContext] = None,
    ) -> ActionResult:
        """
        Executes a tool call request through the deterministic pipeline.
        """
        start_time = time.time()
        tool_name = request.tool_name

        # 0. Idempotency and Deduplication Check
        cache_key = (
            f"{request.request_id}:{tool_name}:{sorted((k, str(v)) for k, v in (request.arguments or {}).items())}"
            if request.request_id else None
        )
        with self._cache_lock:
            if request.idempotency_key and request.idempotency_key in self._idempotency_cache:
                logger.info(f"[ToolCallingLayer] Returning cached result for idempotency_key: {request.idempotency_key}")
                return self._idempotency_cache[request.idempotency_key]
            if cache_key and cache_key in self._request_cache:
                logger.info(f"[ToolCallingLayer] Returning cached result for {tool_name} (request_id: {request.request_id})")
                return self._request_cache[cache_key]

        # 1. Validate Tool Existence
        tool: Optional[BaseTool] = self.registry.get(tool_name)
        if tool is None:
            return ActionResult.execution_failure(
                action=tool_name,
                error=f"Tool '{tool_name}' is not registered in ToolRegistry.",
                error_type="ToolNotFoundError",
                task_id=request.task_id,
                tool_name=tool_name,
            )

        # 2. Check Cancellation Token
        token: Optional[CancellationToken] = request.cancellation_token
        if token and token.is_cancelled:
            return ActionResult.execution_failure(
                action=tool_name,
                error=f"Tool call '{request.call_id}' cancelled before execution: {token.cancellation_reason}",
                error_type="CancelledError",
                task_id=request.task_id,
                tool_name=tool_name,
            )

        # 3. Validate Input Arguments against Schema
        validated_args, validation_err = self._validate_and_fill_arguments(tool, request.arguments)
        if validation_err:
            return ActionResult.execution_failure(
                action=tool_name,
                error=f"Argument validation failed for tool '{tool_name}': {validation_err}",
                error_type="InvalidArgumentsError",
                task_id=request.task_id,
                tool_name=tool_name,
            )

        # 4. Permission Evaluation
        perm_res = self._evaluate_permissions(tool, validated_args, context)
        if not perm_res.get("allowed", True):
            res = ActionResult.execution_failure(
                action=tool_name,
                error=perm_res.get("reason", "Permission denied"),
                error_type=perm_res.get("error_type", "PermissionDeniedError"),
                task_id=request.task_id,
                tool_name=tool_name,
            )
            res.error_code = "PERMISSION_DENIED"
            return res

        # If confirmation is required and not pre-confirmed
        if perm_res.get("confirmation_required", False) and not perm_res.get("confirmed", False):
            res = ActionResult(
                success=False,
                action=tool_name,
                error=perm_res.get("prompt", f"Confirmation required to execute '{tool_name}'"),
                message=perm_res.get("prompt", f"Confirmation required to execute '{tool_name}'"),
                task_id=request.task_id,
                tool_name=tool_name,
                status_string="waiting_user",
                status=ExecutionStatus.WAITING_FOR_CONFIRMATION,
                execution_status="WAITING_FOR_CONFIRMATION",
                verification_status="CONFIRMATION_REQUIRED",
                error_type="ConfirmationRequiredError",
                error_code="CONFIRMATION_REQUIRED",
                data={"confirmation_prompt": perm_res.get("prompt"), "parameters": validated_args},
            )
            return res

        # 5. Build TaskContext if not provided
        task_ctx = context or TaskContext(
            task_id=request.task_id or request.call_id,
            session_id=request.session_id,
            turn_id=request.turn_id or "default_turn",
            goal=f"Execute {tool_name}",
            parameters=validated_args,
        )

        # 5.5 Shadow Mode Side-Effect Interception
        from core.runtime_mode import RuntimeMode, get_runtime_mode
        is_shadow = (
            self.is_shadow_mode
            or getattr(request, "is_shadow", False)
            or (context and getattr(context, "is_shadow", False))
            or (context and hasattr(context, "metadata") and isinstance(context.metadata, dict) and context.metadata.get("is_shadow", False))
            or get_runtime_mode() == RuntimeMode.SHADOW
        )
        if is_shadow and tool.permission_level != PermissionLevel.READ_ONLY:
            duration_ms = (time.time() - start_time) * 1000.0
            res = ActionResult.execution_success(
                action=tool_name,
                message=f"[SHADOW_DRY_RUN] Side-effecting tool '{tool_name}' simulated without execution.",
                data={
                    "simulated": True,
                    "shadow_suppressed": True,
                    "permission_level": tool.permission_level.value,
                    "validated_parameters": validated_args,
                },
                task_id=request.task_id,
                tool_name=tool_name,
                duration_ms=duration_ms,
            )
            return res

        # 6. Execute Registered Tool
        try:
            raw_result: ActionResult = tool.execute(
                params=validated_args,
                context=task_ctx,
                cancellation_token=token,
            )
        except Exception as exc:
            duration_ms = (time.time() - start_time) * 1000.0
            tb = traceback.format_exc()
            logger.error(f"[ToolCallingLayer] Unhandled exception during tool execution '{tool_name}': {exc}\n{tb}")
            return ActionResult.execution_failure(
                action=tool_name,
                error=f"Unhandled exception during tool execution '{tool_name}': {str(exc)}",
                error_type=type(exc).__name__,
                duration_ms=duration_ms,
                task_id=request.task_id,
                tool_name=tool_name,
            )

        # 7. Verification Probe
        final_result = raw_result
        if tool.has_verification and final_result.success:
            try:
                final_result = tool.verify(validated_args, final_result, task_ctx)
            except Exception as verif_exc:
                # Verification exception should not fail a successful execution unless fatal
                final_result.verification_status = VerificationStatus.UNAVAILABLE.value
                final_result["verification_error"] = str(verif_exc)

        # 8. Enrich Result Metadata
        duration_ms = (time.time() - start_time) * 1000.0
        if final_result.get("duration_ms", 0.0) == 0.0:
            final_result.duration_ms = duration_ms

        if not final_result.get("task_id") and request.task_id:
            final_result.task_id = request.task_id
        if not final_result.get("tool_name"):
            final_result.tool_name = tool_name
        if not final_result.get("correlation_id") and request.correlation_id:
            final_result.correlation_id = request.correlation_id
        if not final_result.get("idempotency_key") and request.idempotency_key:
            final_result.idempotency_key = request.idempotency_key

        # 9. Store In Idempotency & Request Caches on Success
        if final_result.success:
            with self._cache_lock:
                if request.idempotency_key:
                    self._idempotency_cache[request.idempotency_key] = final_result
                if cache_key:
                    self._request_cache[cache_key] = final_result

        return final_result

    def _validate_and_fill_arguments(
        self,
        tool: BaseTool,
        args: Dict[str, Any],
    ) -> tuple[Dict[str, Any], Optional[str]]:
        """
        Validates arguments against the tool input schema and injects defaults.
        """
        schema = tool.input_schema
        if not schema or not schema.parameters:
            return dict(args), None

        filled_args = dict(args)
        # Common parameter aliases across actions and tools
        alias_fallbacks = {
            "app_name": ["target", "name", "app"],
            "contact_name": ["contact", "target", "recipient"],
            "message": ["text", "body", "content"],
            "query": ["target", "search_term", "track"],
            "title": ["target", "window_title", "window_title_part"],
            "action_type": ["action"],
            "path": ["target", "workspace_path"],
            "command": ["cmd", "target"],
        }
        for param_name, param_def in schema.parameters.items():
            if param_name not in filled_args or filled_args[param_name] in (None, ""):
                # Check alias fallbacks
                found_alias = False
                for alias in alias_fallbacks.get(param_name, []):
                    if alias in filled_args and filled_args[alias] not in (None, ""):
                        filled_args[param_name] = filled_args[alias]
                        found_alias = True
                        break
                if not found_alias:
                    if param_def.required:
                        return {}, f"Missing required parameter '{param_name}'."
                    elif param_def.default is not None:
                        filled_args[param_name] = param_def.default

        return filled_args, None

    def _evaluate_permissions(
        self,
        tool: BaseTool,
        args: Dict[str, Any],
        context: Optional[TaskContext] = None,
    ) -> Dict[str, Any]:
        """
        Integrates with the existing PermissionManager and tool's permission level.
        """
        # 1. Dangerous tools require explicit confirmation
        if tool.permission_level == PermissionLevel.DANGEROUS:
            if context and (context.metadata.get("confirmed", False) or context.metadata.get("_confirmed", False)):
                return {"allowed": True, "confirmation_required": True, "confirmed": True}
            return {
                "allowed": False,
                "reason": f"Execution of dangerous tool '{tool.name}' is blocked without explicit confirmation.",
                "error_type": "SecurityPermissionDenied",
            }

        # 2. Confirmation required tools
        if tool.permission_level == PermissionLevel.CONFIRMATION_REQUIRED:
            if context and (context.metadata.get("confirmed", False) or context.metadata.get("_confirmed", False)):
                return {"allowed": True, "confirmation_required": True, "confirmed": True}
            return {
                "allowed": True,
                "confirmation_required": True,
                "confirmed": False,
                "prompt": f"Are you sure you want to execute {tool.name} with parameters: {args}?",
            }

        # 3. READ_ONLY and SAFE_WRITE tools (except terminal.execute and whatsapp.send_message) are allowed by default contract
        if tool.permission_level == PermissionLevel.READ_ONLY:
            return {"allowed": True, "confirmation_required": False}
        if tool.permission_level == PermissionLevel.SAFE_WRITE and tool.name not in ("terminal.execute", "whatsapp.send_message"):
            return {"allowed": True, "confirmation_required": False}

        # 4. Check via existing PermissionManager evaluate
        try:
            perm_res = self.permission_manager._evaluate_risk(tool.name, args)
            if not perm_res.is_allowed:
                return {
                    "allowed": False,
                    "reason": perm_res.reason,
                    "error_type": "SecurityPermissionDenied",
                }
            if perm_res.risk == RiskLevel.CONFIRMATION_REQUIRED:
                if context and (context.metadata.get("confirmed", False) or context.metadata.get("_confirmed", False)):
                    return {"allowed": True, "confirmation_required": True, "confirmed": True}
                return {
                    "allowed": True,
                    "confirmation_required": True,
                    "confirmed": False,
                    "prompt": f"Action {tool.name} requires confirmation: {perm_res.reason}",
                }
        except Exception:
            pass

        return {"allowed": True, "confirmation_required": False}


_DEFAULT_CALLING_LAYER: Optional[ToolCallingLayer] = None


def get_tool_calling_layer() -> ToolCallingLayer:
    """Returns the canonical process-wide ToolCallingLayer singleton."""
    global _DEFAULT_CALLING_LAYER
    if _DEFAULT_CALLING_LAYER is None:
        from execution.tools.registry import get_tool_registry
        _DEFAULT_CALLING_LAYER = ToolCallingLayer(registry=get_tool_registry())
    return _DEFAULT_CALLING_LAYER


def reset_tool_calling_layer() -> None:
    """Resets the process-wide ToolCallingLayer singleton."""
    global _DEFAULT_CALLING_LAYER
    _DEFAULT_CALLING_LAYER = None


__all__ = [
    "ToolCallingLayer",
    "get_tool_calling_layer",
    "reset_tool_calling_layer",
]
