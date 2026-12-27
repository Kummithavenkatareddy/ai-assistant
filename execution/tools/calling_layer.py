"""
Canonical Tool Calling Layer for Sam V2.
execution/tools/calling_layer.py

Phase 7: Hardened Tool Calling and Execution.
Acts as the authoritative, deterministic boundary between agents/scheduler and tool implementations.
All agent actions flow through:
Agent Harness
→ ToolCallingLayer
→ Schema Validation
→ PermissionManager
→ Resource Lock
→ Tool Execution
→ Verification
→ Task State Update

The LLM must never directly invoke Python/system functionality.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
import traceback
import uuid
from typing import Dict, Any, Optional, List, Union

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from execution.tools.base import BaseTool
from contracts.schemas import PermissionLevel
from contracts.execution_identity import ExecutionIdentity
from contracts.action_schema import (
    StructuredAction,
    ActionRiskLevel,
    UnknownToolError,
    UnknownOperationError,
    MalformedArgumentsError,
    StaleObservationError,
    TaskMismatchError,
    PermissionDeniedError,
    ResourceLockTimeoutError,
)
from interaction.sessions.context import TaskContext
from core.cancellation.token import CancellationToken
from execution.resources.resource_manager import ResourceManager
from execution.resources.errors import ResourceTimeoutError
from execution.resources.desktop_focus import DesktopFocusManager, get_desktop_focus_manager
from execution.tools.registry import ToolRegistry, ToolNotFoundError
from contracts.action_schema import ToolCallRequest
from security.permission_manager import PermissionManager, RiskLevel

logger = logging.getLogger(__name__)



FORBIDDEN_CALLER_FLAGS = frozenset({
    "confirmed",
    "_confirmed",
    "approved",
    "is_confirmed",
    "is_approved",
    "bypass_approval",
    "bypass_permission",
    "skip_recipient_check",
    "force_safe",
    "trusted_override",
    "skip_confirmation",
    "skip_verification",
    "bypass_verification",
    "tool_verified",
    "tool_reported_verified",
    "assume_verified",
    "force_verified",
    "trust_execution",
})


def _scan_for_forbidden_flags(data: Any, max_depth: int = 5) -> Optional[str]:
    """
    Recursively scans nested dictionaries / structures for forbidden authorization flags.
    Returns the name of the forbidden flag if found, else None.
    
    Protects against caller-supplied authorization bypasses while ensuring
    legitimate business data (e.g. text containing 'confirmed') is not rejected.
    """
    if max_depth <= 0 and isinstance(data, (dict, list, tuple)) and data:
        from security.approval_manager import SecurityViolationError
        raise SecurityViolationError("Caller metadata exceeds security validation depth")
    if data is None:
        return None
    if isinstance(data, dict):
        for k, v in data.items():
            if str(k).lower() in FORBIDDEN_CALLER_FLAGS:
                if bool(v):
                    return str(k)
            if isinstance(v, (dict, list, tuple)):
                found = _scan_for_forbidden_flags(v, max_depth - 1)
                if found:
                    return found
    elif isinstance(data, (list, tuple)):
        for item in data:
            if isinstance(item, (dict, list, tuple)):
                found = _scan_for_forbidden_flags(item, max_depth - 1)
                if found:
                    return found
    return None


def validate_caller_security(
    arguments: Optional[Dict[str, Any]] = None,
    action_metadata: Optional[Dict[str, Any]] = None,
    context_metadata: Optional[Dict[str, Any]] = None,
) -> None:
    """
    Validates that caller did not supply unauthorized confirmation/approval flags.
    Raises SecurityViolationError if any forbidden flag is detected.
    """
    from security.approval_manager import SecurityViolationError
    flag = (
        _scan_for_forbidden_flags(arguments)
        or _scan_for_forbidden_flags(action_metadata)
        or _scan_for_forbidden_flags(context_metadata)
    )
    if flag:
        raise SecurityViolationError(
            f"Security violation: Caller-supplied authorization flag '{flag}' is strictly forbidden."
        )


class ToolCallingLayer:
    """
    Executes tool requests through the ToolRegistry with schema validation,
    permission checking, resource locks, cancellation evaluation, shadow-mode dry-run simulation,
    and standardized ActionResult output.
    
    IMPORTANT: This layer is a strict contract boundary — it NEVER schedules DAG nodes,
    does NOT perform LLM reasoning, and does NOT directly invoke OS drivers.
    """

    def __init__(
        self,
        registry: ToolRegistry,
        permission_manager: Optional[PermissionManager] = None,
        resource_manager: Optional[ResourceManager] = None,
        desktop_focus_manager: Optional[DesktopFocusManager] = None,
        is_shadow_mode: bool = False,
        approval_manager: Optional[Any] = None,
        capability_signer: Optional[Any] = None,
        task_store: Optional[Any] = None,
    ) -> None:
        self.registry = registry
        self.permission_manager = permission_manager or PermissionManager()
        self.resource_manager = resource_manager or ResourceManager.get_instance()
        self.desktop_focus_manager = desktop_focus_manager or get_desktop_focus_manager()
        self.is_shadow_mode = is_shadow_mode
        self._approval_manager = approval_manager
        self._capability_signer = capability_signer
        self._task_store = task_store
        self._cache_lock = threading.RLock()
        self._idempotency_cache: Dict[str, ActionResult] = {}
        self._request_cache: Dict[str, ActionResult] = {}
        self._test_barrier_hook: Optional[Any] = None
        self._inflight_lock = threading.RLock()
        self._in_flight_parent_counts: Dict[str, int] = {}

    def set_test_barrier_hook(self, hook: Optional[Any]) -> None:
        """Optional test-only deterministic synchronization barrier callback `(stage, info)`."""
        self._test_barrier_hook = hook

    def _fire_barrier(self, stage: str, info: Optional[Dict[str, Any]] = None) -> None:
        hook = self._test_barrier_hook
        if callable(hook):
            hook(stage, dict(info or {}))

    def has_in_flight_for_parent(self, parent_task_id: str) -> bool:
        if not parent_task_id:
            return False
        with self._inflight_lock:
            return self._in_flight_parent_counts.get(parent_task_id, 0) > 0

    def _get_approval_manager(self) -> Any:
        if self._approval_manager is not None:
            return self._approval_manager
        from security.approval_manager import get_approval_manager
        return get_approval_manager()

    def _get_capability_signer(self) -> Any:
        if self._capability_signer is not None:
            return self._capability_signer
        from security.capability import get_capability_signer
        return get_capability_signer()

    def _get_task_store(self) -> Any:
        if self._task_store is not None:
            return self._task_store
        from persistence.task_state_store import TaskStateStore
        return TaskStateStore.get_instance()

    def execute(
        self,
        request_or_action: Any,
        context: Optional[TaskContext] = None,
        active_observation_id: Optional[str] = None,
    ) -> ActionResult:
        """
        Unified entry point supporting StepExecutionRequest, ToolCallRequest, and StructuredAction.
        """
        if hasattr(request_or_action, "to_tool_call_request"):
            return self.execute_call(
                request=request_or_action.to_tool_call_request(),
                context=context,
                active_observation_id=active_observation_id,
            )
        if isinstance(request_or_action, StructuredAction):
            return self.execute_action(
                action=request_or_action,
                context=context,
                active_observation_id=active_observation_id,
            )
        return self.execute_call(
            request=request_or_action,
            context=context,
            active_observation_id=active_observation_id,
        )

    def execute_call(
        self,
        request: ToolCallRequest,
        context: Optional[TaskContext] = None,
        active_observation_id: Optional[str] = None,
    ) -> ActionResult:
        """
        Executes a ToolCallRequest through the hardened deterministic pipeline.
        """
        tool_name = request.tool_name

        # Fail-closed caller-supplied security flag validation BEFORE any cache lookup
        from security.approval_manager import SecurityViolationError
        try:
            validate_caller_security(
                arguments=request.arguments,
                action_metadata=getattr(request, "metadata", None),
                context_metadata=getattr(context, "metadata", None) if context else None,
            )
        except SecurityViolationError as sec_err:
            logger.error("[ToolCallingLayer] %s", sec_err)
            res = ActionResult.execution_failure(
                action=tool_name,
                error=str(sec_err),
                error_type="SecurityViolationError",
                task_id=request.task_id or (context.task_id if context else ""),
                tool_name=tool_name,
            )
            res.error_code = "SECURITY_VIOLATION"
            res["error_type"] = "SecurityViolationError"
            return res

        resolved_tool, _, _, _, _ = self.resolve_tool_and_operation(tool_name, "")
        is_sensitive_call = False
        if resolved_tool is not None:
            try:
                is_sensitive_call = bool(resolved_tool.is_sensitive(request.arguments or {}))
            except Exception:
                is_sensitive_call = True

        # Idempotency and Deduplication Check (NEVER serve cached results for sensitive operations)
        cache_key = (
            f"{request.request_id}:{tool_name}:{sorted((k, str(v)) for k, v in (request.arguments or {}).items())}"
            if request.request_id else None
        )
        if not is_sensitive_call:
            with self._cache_lock:
                if request.idempotency_key and request.idempotency_key in self._idempotency_cache:
                    logger.info(f"[ToolCallingLayer] Returning cached result for idempotency_key: {request.idempotency_key}")
                    return self._idempotency_cache[request.idempotency_key]
                if cache_key and cache_key in self._request_cache:
                    logger.info(f"[ToolCallingLayer] Returning cached result for {tool_name} (request_id: {request.request_id})")
                    return self._request_cache[cache_key]

        # Convert ToolCallRequest to StructuredAction and preserve session/turn/metadata on context
        structured_action = StructuredAction(
            tool=request.tool_name,
            operation="",
            arguments=dict(request.arguments or {}),
            task_id=request.task_id or (context.task_id if context else ""),
            observation_ref=getattr(request, "observation_ref", None),
        )
        req_meta = dict(getattr(request, "metadata", {}) or {})
        if request.request_id and "request_id" not in req_meta:
            req_meta["request_id"] = request.request_id
        setattr(structured_action, "metadata", req_meta)

        eff_context = context
        if eff_context is None:
            eff_context = TaskContext(
                task_id=structured_action.task_id or structured_action.action_id,
                session_id=request.session_id or "default_session",
                turn_id=request.turn_id or "default_turn",
                goal=f"Execute {structured_action.canonical_name}",
                parameters=dict(request.arguments or {}),
            )
            eff_context.metadata = dict(req_meta)
            if request.is_shadow:
                eff_context.is_shadow = True

        res = self.execute_action(
            action=structured_action,
            context=eff_context,
            active_observation_id=active_observation_id,
            cancellation_token=request.cancellation_token,
        )

        # Preserve legacy request correlation fields
        if request.correlation_id and not res.get("correlation_id"):
            res.correlation_id = request.correlation_id
        if request.idempotency_key and not res.get("idempotency_key"):
            res.idempotency_key = request.idempotency_key
        if request.request_id and not res.get("request_id"):
            res.request_id = request.request_id
        attempt_id = getattr(request, "attempt_id", None) or (request.metadata.get("attempt_id") if hasattr(request, "metadata") and isinstance(request.metadata, dict) else None)
        if attempt_id and not res.get("attempt_id"):
            res["attempt_id"] = attempt_id

        # Cache on success (non-sensitive operations only)
        if res.success and not is_sensitive_call:
            with self._cache_lock:
                if request.idempotency_key:
                    self._idempotency_cache[request.idempotency_key] = res
                if cache_key:
                    self._request_cache[cache_key] = res

        return res

    def resolve_tool_and_operation(
        self,
        tool_name: str,
        operation: str = "",
    ) -> tuple[Optional[BaseTool], str, str, Optional[str], Optional[List[str]]]:
        """
        Resolves a tool and operation against the ToolRegistry.
        Distinguishes:
        - Exact tool match
        - Aliased tool match
        - Tool family match with unknown operation (UnknownOperationError)
        - Completely unknown tool (UnknownToolError)

        Returns:
            (tool_instance, canonical_domain, canonical_operation, error_type, supported_operations)
        """
        norm_tool = (tool_name or "").strip().lower()
        norm_op = (operation or "").strip().lower()

        # Handle compound notation (e.g. tool="spotify.search", operation="")
        if "." in norm_tool and not norm_op:
            norm_tool, norm_op = norm_tool.split(".", 1)
        elif "." in norm_tool and norm_op and norm_tool.endswith(f".{norm_op}"):
            norm_tool = norm_tool[:-len(norm_op) - 1]

        # 1. Direct registry lookup
        target_name = f"{norm_tool}.{norm_op}" if norm_op else norm_tool
        direct_tool = self.registry.get(target_name)
        if direct_tool is not None:
            name_parts = direct_tool.name.split(".", 1) if "." in direct_tool.name else (direct_tool.name, norm_op)
            return direct_tool, name_parts[0], name_parts[1] if len(name_parts) > 1 else norm_op, None, None

        # 2. Check alias map
        alias_target = (
            self.registry.ALIAS_MAP.get(target_name)
            or self.registry.ALIAS_MAP.get(norm_op)
            or self.registry.ALIAS_MAP.get(norm_tool)
        )
        if alias_target:
            mapped_tool = self.registry.get(alias_target)
            if mapped_tool:
                name_parts = mapped_tool.name.split(".", 1) if "." in mapped_tool.name else (mapped_tool.name, norm_op)
                return mapped_tool, name_parts[0], name_parts[1] if len(name_parts) > 1 else norm_op, None, None

        # 3. If not found, inspect whether tool domain exists in registry
        all_tools = self.registry.list_tools()
        family_tools = [
            t for t in all_tools
            if t.name == norm_tool or t.name.startswith(f"{norm_tool}.")
        ]
        if family_tools:
            # Tool domain is recognized, but operation is not registered!
            supported_ops = sorted(list(set(
                t.name.split(".", 1)[1] for t in family_tools if "." in t.name
            )))
            return None, norm_tool, norm_op, "UnknownOperationError", supported_ops

        # Neither direct tool nor tool family exists
        return None, norm_tool, norm_op, "UnknownToolError", None

    def execute_action(
        self,
        action: StructuredAction,
        context: Optional[TaskContext] = None,
        active_observation_id: Optional[str] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ActionResult:
        """
        Executes a StructuredAction through the hardened Phase 7 pipeline:
        1. Task match verification
        2. Observation freshness verification
        3. Tool and operation resolution against ToolRegistry
        4. Schema validation on input arguments
        5. Permission evaluation via PermissionManager
        6. Authoritative resource locking (including desktop focus)
        7. Registered tool execution (zero direct OS/Python invocation by LLM)
        8. Tool-level verification probe
        9. Lock release in guaranteed finally block
        10. Return enriched ActionResult
        """
        start_time = time.time()

        # Step 0: Fail-closed caller-controlled authorization flag rejection
        from security.approval_manager import SecurityViolationError
        try:
            validate_caller_security(
                arguments=action.arguments if action else None,
                action_metadata=getattr(action, "metadata", None),
                context_metadata=getattr(context, "metadata", None) if context else None,
            )
        except SecurityViolationError as sec_err:
            logger.error("[ToolCallingLayer] %s", sec_err)
            res = ActionResult.execution_failure(
                action=action.canonical_name if action else "",
                error=str(sec_err),
                error_type="SecurityViolationError",
                task_id=action.task_id if action else "",
                tool_name=action.canonical_name if action else "",
            )
            res.error_code = "SECURITY_VIOLATION"
            res["error_type"] = "SecurityViolationError"
            return res

        # Step 0.5: Reject execution when emergency stop is latched or foreground GUI is yielded
        try:
            _sc = (
                context.get("safety_controller")
                if isinstance(context, dict)
                else getattr(context, "safety_controller", None)
            ) if context is not None else None
            if _sc is None:
                from security.safety_controller import get_safety_controller
                _sc = get_safety_controller()
            _act_name = str(
                getattr(action, "canonical_name", None)
                or getattr(action, "tool_name", None)
                or ""
            )
            _cname = _act_name.lower()
            _is_native = _cname.startswith(("desktop.", "mouse", "keyboard", "send_input"))
            _is_fg = _is_native or _cname.startswith(("browser.", "spotify.", "whatsapp.", "vscode."))
            _exp_gen = None
            for _src_d in (
                getattr(action, "metadata", None),
                context if isinstance(context, dict) else getattr(context, "metadata", None),
            ):
                if isinstance(_src_d, dict) and _src_d.get("expected_safety_generation") is not None:
                    _exp_gen = int(_src_d["expected_safety_generation"])
                    break
            _auth = _sc.authorize_dispatch(
                task_id=str(getattr(action, "task_id", "") or ""),
                is_foreground_gui=_is_fg,
                is_native_gui=_is_native,
                lease_id=(
                    context.get("safety_lease_id", "")
                    if isinstance(context, dict)
                    else str(getattr(context, "safety_lease_id", "") or "")
                ) if context is not None else "",
                expected_safety_generation=_exp_gen,
            )
            if not _auth.allowed:
                res = ActionResult.execution_failure(
                    action=_act_name,
                    error=_auth.reason or "Execution blocked by safety controller",
                    error_type="SafetyStoppedError" if _auth.is_emergency_stop else "UserTakeoverError",
                    task_id=action.task_id,
                    tool_name=_act_name,
                )
                res.error_code = _auth.error_code or "SAFETY_BLOCKED"
                res["retryable"] = False
                return res
        except ImportError:
            pass

        # Step 1: Reject actions targeting another task
        if context and context.task_id and action.task_id:
            if context.task_id != action.task_id:
                err_msg = (
                    f"Task mismatch: Action targets task_id '{action.task_id}', "
                    f"but active harness task is '{context.task_id}'. Cross-task actions are forbidden."
                )
                logger.warning("[ToolCallingLayer] %s", err_msg)
                res = ActionResult.execution_failure(
                    action=action.canonical_name,
                    error=err_msg,
                    error_type="TaskMismatchError",
                    task_id=action.task_id,
                    tool_name=action.canonical_name,
                )
                res.error_code = "TASK_MISMATCH"
                return res

        # Step 2: Reject stale observation references
        action_obs_ref = getattr(action, "observation_ref", None) or (getattr(action, "metadata", None) or {}).get("observation_ref")
        if action_obs_ref and active_observation_id:
            if action_obs_ref != active_observation_id:
                err_msg = (
                    f"Stale observation reference: Action references '{action_obs_ref}', "
                    f"but current grounded observation is '{active_observation_id}'. Action must be replanned."
                )
                logger.warning("[ToolCallingLayer] %s", err_msg)
                res = ActionResult.execution_failure(
                    action=action.canonical_name,
                    error=err_msg,
                    error_type="StaleObservationError",
                    task_id=action.task_id,
                    tool_name=action.canonical_name,
                )
                res.error_code = "STALE_OBSERVATION"
                return res

        # Step 3: Resolve tool and operation (Reject unknown tools and unknown operations)
        tool, tool_domain, op_name, err_type, supported_ops = self.resolve_tool_and_operation(
            action.tool, action.operation
        )
        if err_type == "UnknownToolError":
            err_msg = f"Unknown tool '{action.tool}' is not registered in ToolRegistry."
            logger.warning("[ToolCallingLayer] %s", err_msg)
            res = ActionResult.execution_failure(
                action=action.canonical_name,
                error=err_msg,
                error_type="UnknownToolError",
                task_id=action.task_id,
                tool_name=action.tool,
            )
            res.error_code = "UNKNOWN_TOOL"
            return res

        if err_type == "UnknownOperationError":
            supp_str = f" Supported operations: {supported_ops}" if supported_ops else ""
            err_msg = f"Unknown operation '{action.operation}' for tool '{action.tool}'.{supp_str}"
            logger.warning("[ToolCallingLayer] %s", err_msg)
            res = ActionResult.execution_failure(
                action=action.canonical_name,
                error=err_msg,
                error_type="UnknownOperationError",
                task_id=action.task_id,
                tool_name=action.canonical_name,
            )
            res.error_code = "UNKNOWN_OPERATION"
            return res

        if tool is None:
            err_msg = f"Tool '{action.canonical_name}' could not be resolved."
            res = ActionResult.execution_failure(
                action=action.canonical_name,
                error=err_msg,
                error_type="ToolNotFoundError",
                task_id=action.task_id,
                tool_name=action.canonical_name,
            )
            res.error_code = "TOOL_NOT_FOUND"
            return res

        # Step 3.5: Verifier Read-Only Isolation Enforcement
        caller_identity = (
            getattr(action, "requested_by", None)
            or (action.metadata.get("requested_by") if hasattr(action, "metadata") and isinstance(action.metadata, dict) else None)
            or (context.metadata.get("requested_by") if context and hasattr(context, "metadata") and isinstance(context.metadata, dict) else None)
            or getattr(context, "agent_id", None)
        )
        if caller_identity and str(caller_identity).strip().lower() == "verifieragent":
            if tool.permission_level != PermissionLevel.READ_ONLY:
                err_msg = (
                    f"Verifier isolation violation: VerifierAgent is strictly read-only and is forbidden "
                    f"from invoking state-mutating tool '{tool.name}' (permission_level={tool.permission_level.value})."
                )
                logger.error("[ToolCallingLayer] %s", err_msg)
                res = ActionResult.execution_failure(
                    action=action.canonical_name,
                    error=err_msg,
                    error_type="PermissionDeniedError",
                    task_id=action.task_id,
                    tool_name=tool.name,
                )
                res.error_code = "VERIFIER_MUTATION_FORBIDDEN"
                return res

        # Check Cancellation Token
        token = cancellation_token
        if token and token.is_cancelled:
            res = ActionResult.execution_failure(
                action=action.canonical_name,
                error=f"Action '{action.action_id}' cancelled before execution: {token.cancellation_reason}",
                error_type="CancelledError",
                task_id=action.task_id,
                tool_name=tool.name,
            )
            res.error_code = "CANCELLED"
            return res

        # Step 3.6: Runtime Availability Prerequisite Enforcement
        from contracts.tool import check_tool_availability
        avail_ok, avail_reason = check_tool_availability(tool)
        if not avail_ok:
            err_msg = f"Tool '{tool.name}' is unavailable: {avail_reason}"
            logger.warning("[ToolCallingLayer] %s", err_msg)
            res = ActionResult.execution_failure(
                action=action.canonical_name,
                error=err_msg,
                error_type="CapabilityUnavailableError",
                task_id=action.task_id,
                tool_name=tool.name,
            )
            res.error_code = "CAPABILITY_UNAVAILABLE"
            return res

        # Step 4: Validate Input Arguments against Schema (Reject malformed arguments)
        validated_args, validation_err = self._validate_and_fill_arguments(tool, action.arguments)
        if validation_err:
            err_msg = f"Argument validation failed for tool '{action.canonical_name}': {validation_err}"
            logger.warning("[ToolCallingLayer] %s", err_msg)
            res = ActionResult.execution_failure(
                action=action.canonical_name,
                error=err_msg,
                error_type="MalformedArgumentsError",
                task_id=action.task_id,
                tool_name=tool.name,
            )
            res.error_code = "MALFORMED_ARGUMENTS"
            return res

        # Step 4.5: Optional read-only target resolution / composition BEFORE authorization binding
        if hasattr(tool, "prepare_for_authorization"):
            try:
                prep_args, early_res = tool.prepare_for_authorization(
                    validated_args,
                    context=context,
                    cancellation_token=token,
                )
                if early_res is not None:
                    return early_res
                if isinstance(prep_args, dict):
                    validated_args = prep_args
            except Exception as prep_exc:
                logger.warning("[ToolCallingLayer] prepare_for_authorization failed for %s: %s", tool.name, prep_exc)
                return ActionResult.execution_failure(
                    action=action.canonical_name,
                    error=f"Pre-authorization preparation failed: {prep_exc}",
                    error_type=type(prep_exc).__name__,
                    task_id=action.task_id,
                    tool_name=tool.name,
                )

        # Step 5: Permission Evaluation (Reject actions violating permissions)
        perm_res = self._evaluate_permissions(tool, validated_args, context, action=action)
        # Also check declared risk_level on action
        if action.risk_level == ActionRiskLevel.DANGEROUS.value:
            is_confirmed = bool(perm_res.get("confirmed", False))
            task_id = (context.task_id if context else None) or (action.task_id if action else None)
            if not is_confirmed:
                try:
                    from interaction.pending.confirmation_manager import get_confirmation_manager
                    cm = get_confirmation_manager()
                    if task_id and cm.is_action_confirmed(task_id, tool.name, validated_args):
                        is_confirmed = True
                except Exception:
                    pass
            if not is_confirmed:
                is_confirmed = bool(self._has_valid_durable_approval(tool, validated_args, context, action))
            if not is_confirmed and context is not None and getattr(context, "capability", None) is not None:
                is_confirmed = True
            if not is_confirmed:
                ctx_meta = dict(getattr(context, "metadata", {}) or {}) if context else {}
                act_meta = dict(getattr(action, "metadata", {}) or {}) if action else {}
                is_orchestrated = bool((ctx_meta.get("parent_task_id") or act_meta.get("parent_task_id") or "").strip())
                if is_orchestrated:
                    perm_res = {
                        "allowed": True,
                        "confirmation_required": True,
                        "confirmed": False,
                        "prompt": f"Execution of dangerous action '{action.canonical_name}' requires explicit human approval.",
                    }
                else:
                    perm_res = {
                        "allowed": False,
                        "reason": f"Execution of dangerous action '{action.canonical_name}' is blocked without explicit confirmation.",
                        "error_type": "PermissionDeniedError",
                    }

        if not perm_res.get("allowed", True):
            err_msg = perm_res.get("reason", "Permission denied")
            logger.warning("[ToolCallingLayer] Permission denied for %s: %s", action.canonical_name, err_msg)
            res = ActionResult.execution_failure(
                action=action.canonical_name,
                error=err_msg,
                error_type="PermissionDeniedError",
                task_id=action.task_id,
                tool_name=tool.name,
            )
            res.error_code = "PERMISSION_DENIED"
            return res

        if perm_res.get("confirmation_required", False) and not perm_res.get("confirmed", False):
            prompt = perm_res.get("prompt", f"Confirmation required to execute '{action.canonical_name}'")
            ctx_meta = dict(getattr(context, "metadata", {}) or {}) if context else {}
            act_meta = dict(getattr(action, "metadata", {}) or {}) if action else {}
            merged_meta = {**ctx_meta, **act_meta}
            task_id = (getattr(context, "task_id", None) if context else None) or (action.task_id if action else None) or "default_task"
            session_id = str((getattr(context, "session_id", None) if context else None) or merged_meta.get("session_id") or "default_session")
            turn_id = str((getattr(context, "turn_id", None) if context else None) or merged_meta.get("turn_id") or "turn_0")
            parent_task_id = str(merged_meta.get("parent_task_id") or "")
            step_id = str(merged_meta.get("step_id") or "")
            plan_id = str(merged_meta.get("plan_id") or "")
            plan_version = str(merged_meta.get("plan_version") or "")
            attempt_id = str(getattr(action, "attempt_id", None) or merged_meta.get("attempt_id") or "")
            request_id = str(merged_meta.get("request_id") or merged_meta.get("correlation_id") or "")
            agent_identity = str(merged_meta.get("agent_identity") or "ExecutionAgent")
            eff_op = action.operation or (tool.name.split(".", 1)[1] if "." in tool.name else tool.name)
            clean_params = {
                k: v for k, v in validated_args.items()
                if not str(k).startswith("_") and k not in ("capability", "attempt_id")
            }
            eff_res = self._derive_canonical_resource_id(tool, clean_params)
            risk_lvl = (
                "DANGEROUS"
                if (tool.permission_level == PermissionLevel.DANGEROUS or action.risk_level == ActionRiskLevel.DANGEROUS.value)
                else "CONFIRMATION_REQUIRED"
            )

            approval_id = None
            arg_digest = None
            conf_id = None
            try:
                from security.approval_manager import (
                    canonicalize_arguments,
                    compute_payload_sha256,
                )
                arg_digest = compute_payload_sha256(canonicalize_arguments(clean_params))
                am = self._get_approval_manager()
                approval_id = am.create_pending_approval(
                    task_id=task_id,
                    session_id=session_id,
                    turn_id=turn_id,
                    agent_identity=agent_identity,
                    tool_name=tool.name,
                    operation=eff_op,
                    canonical_resource_id=eff_res,
                    arguments=clean_params,
                    human_preview_text=prompt,
                    risk_level=risk_lvl,
                    parent_task_id=parent_task_id,
                    step_id=step_id,
                    plan_id=plan_id,
                    plan_version=plan_version,
                    attempt_id=attempt_id,
                    request_id=request_id,
                )
            except Exception as am_err:
                logger.warning(f"[ToolCallingLayer] Failed to create durable pending approval: {am_err}")

            try:
                from interaction.pending.confirmation_manager import get_confirmation_manager
                cm = get_confirmation_manager()
                pending_obj = cm.register_confirmation(
                    goal_id=task_id,
                    action_name=tool.name,
                    prompt_text=prompt,
                    parameters=validated_args,
                    existing_approval_id=approval_id,
                    session_id=session_id,
                    parent_task_id=parent_task_id,
                    step_id=step_id,
                    plan_id=plan_id,
                    plan_version=plan_version,
                    attempt_id=attempt_id,
                    risk_level=risk_lvl,
                )
                conf_id = getattr(pending_obj, "confirmation_id", None)
                if not approval_id:
                    approval_id = getattr(pending_obj, "approval_id", None)
            except Exception as conf_err:
                logger.warning(f"[ToolCallingLayer] Failed to register pending confirmation: {conf_err}")

            res_data: Dict[str, Any] = {
                "confirmation_prompt": prompt,
                "parameters": clean_params,
                "approval_id": approval_id,
                "confirmation_id": conf_id,
                "canonical_resource_id": eff_res,
                "canonical_arg_digest": arg_digest,
                "risk_level": risk_lvl,
            }
            res_meta: Dict[str, Any] = {
                "approval_id": approval_id,
                "confirmation_id": conf_id,
                "parent_task_id": parent_task_id,
                "step_id": step_id,
                "plan_id": plan_id,
                "plan_version": plan_version,
                "canonical_resource_id": eff_res,
                "canonical_arg_digest": arg_digest,
                "risk_level": risk_lvl,
            }
            identity_meta = self._extract_preserved_identity_metadata(clean_params, validated_args)
            if identity_meta:
                res_data.update(identity_meta)
                res_meta.update(identity_meta)

            res = ActionResult(
                success=False,
                action=action.canonical_name,
                error=prompt,
                message=prompt,
                task_id=action.task_id,
                tool_name=tool.name,
                status_string="waiting_user",
                status=ExecutionStatus.WAITING_FOR_CONFIRMATION,
                execution_status="WAITING_FOR_CONFIRMATION",
                verification_status="CONFIRMATION_REQUIRED",
                error_type="ConfirmationRequiredError",
                error_code="CONFIRMATION_REQUIRED",
                data=res_data,
                metadata=res_meta,
            )
            return res

        # Build TaskContext if not provided
        task_ctx = context or TaskContext(
            task_id=action.task_id or action.action_id,
            session_id="default_session",
            turn_id="default_turn",
            goal=f"Execute {action.canonical_name}",
            parameters=validated_args,
        )

        # Shadow Mode Side-Effect Interception
        from core.runtime_mode import RuntimeMode, get_runtime_mode
        is_shadow = (
            self.is_shadow_mode
            or (context and getattr(context, "is_shadow", False))
            or (context and hasattr(context, "metadata") and isinstance(context.metadata, dict) and context.metadata.get("is_shadow", False))
            or get_runtime_mode() == RuntimeMode.SHADOW
        )
        if is_shadow and tool.permission_level != PermissionLevel.READ_ONLY:
            duration_ms = (time.time() - start_time) * 1000.0
            return ActionResult.execution_success(
                action=action.canonical_name,
                message=f"[SHADOW_DRY_RUN] Side-effecting tool '{tool.name}' simulated without execution.",
                data={
                    "simulated": True,
                    "shadow_suppressed": True,
                    "permission_level": tool.permission_level.value,
                    "validated_parameters": validated_args,
                },
                task_id=action.task_id,
                tool_name=tool.name,
                duration_ms=duration_ms,
            )

        # Step 6 & 7 & 8: Authoritative Resource Locking -> Tool Execution -> Verification -> Lock Release
        resources_to_acquire = list(dict.fromkeys(r.strip().lower() for r in (tool.required_resources or []) if r and r.strip()))
        if getattr(tool, "name", "").startswith(("files.", "reference.")) and isinstance(validated_args, dict):
            path_keys = ("path", "file_path", "source_path", "destination_path", "directory_path", "artifact_path")
            for pk in path_keys:
                raw_p = str(validated_args.get(pk) or "").strip()
                if not raw_p:
                    continue
                canon_p = raw_p
                try:
                    from capabilities.filesystem.path_sanitizer import get_path_sanitizer
                    canon_p = str(get_path_sanitizer().sanitize_path(raw_p))
                except Exception:
                    canon_p = os.path.abspath(os.path.normpath(raw_p))
                lock_key = f"fs_path:{os.path.normcase(os.path.normpath(canon_p))}"
                if lock_key not in resources_to_acquire:
                    resources_to_acquire.append(lock_key)
        if action.requires_desktop_focus:
            for r in ["desktop_focus", "desktop_input"]:
                if r not in resources_to_acquire:
                    resources_to_acquire.append(r)

        effective_owner = (action.task_id or task_ctx.task_id or "default_task").strip()

        try:
            with self.resource_manager.hold(
                resource_ids=resources_to_acquire,
                owner_id=effective_owner,
                timeout=tool.timeout,
                cancellation_token=token,
            ):
                # 7. Execute Registered Tool (LLM never directly invokes Python/system functionality)
                cap = None
                attempt_id = (
                    getattr(action, "attempt_id", None)
                    or (context.metadata.get("attempt_id") if context and hasattr(context, "metadata") and isinstance(context.metadata, dict) else None)
                )
                approval_id = None
                store = None
                proc_id = None
                invoking_persisted = False
                claimed_approval = False

                eff_op = action.operation or (tool.name.split(".", 1)[1] if "." in tool.name else tool.name)
                eff_res = self._derive_canonical_resource_id(tool, validated_args)

                ctx_meta = dict(getattr(context, "metadata", {}) or {}) if context else {}
                act_meta = dict(getattr(action, "metadata", {}) or {}) if action else {}
                merged_exec_meta = {**ctx_meta, **act_meta}
                exec_parent_id = str(merged_exec_meta.get("parent_task_id") or "").strip()
                exec_plan_id = str(merged_exec_meta.get("plan_id") or "").strip()
                exec_plan_ver = str(merged_exec_meta.get("plan_version") or "").strip()

                def _check_orchestrated_plan_eligible() -> Optional[str]:
                    if not exec_parent_id:
                        return None
                    try:
                        st = self._get_task_store()
                        checker = getattr(st, "is_plan_eligible", None)
                        if callable(checker):
                            elig = checker(
                                exec_parent_id,
                                plan_id=exec_plan_id or None,
                                plan_version=exec_plan_ver or None,
                            )
                            if isinstance(elig, tuple) and len(elig) >= 2 and elig[0] is False:
                                return str(elig[1])
                    except Exception:
                        pass
                    return None

                self._fire_barrier(
                    "initial_eligibility",
                    {
                        "tool_name": tool.name,
                        "task_id": action.task_id,
                        "parent_task_id": exec_parent_id,
                        "plan_id": exec_plan_id,
                        "plan_version": exec_plan_ver,
                    },
                )
                fence_reason = _check_orchestrated_plan_eligible()
                if fence_reason:
                    duration_ms = (time.time() - start_time) * 1000.0
                    logger.warning(
                        "[ToolCallingLayer] Blocking invocation of '%s' for fenced/stale plan (%s).",
                        tool.name,
                        fence_reason,
                    )
                    res = ActionResult.execution_failure(
                        action=action.canonical_name,
                        error=f"Execution fenced by plan supersession or modification: {fence_reason}",
                        error_type="IdentityConsistencyError",
                        duration_ms=duration_ms,
                        task_id=action.task_id,
                        tool_name=tool.name,
                    )
                    res.error_code = "PLAN_FENCED_OR_SUPERSEDED"
                    return res

                # Fail-closed capability & approval enforcement for sensitive operations
                is_sensitive = tool.is_sensitive(validated_args)
                if is_sensitive:
                    from security.approval_manager import (
                        canonicalize_arguments,
                        compute_payload_sha256,
                    )

                    signer = getattr(tool, "signer", None) or self._get_capability_signer()
                    clean_params = {
                        k: v for k, v in validated_args.items()
                        if not str(k).startswith("_") and k not in ("capability", "attempt_id")
                    }
                    canonical_args = canonicalize_arguments(clean_params)
                    arg_digest = compute_payload_sha256(canonical_args)
                    eff_res = self._derive_canonical_resource_id(tool, clean_params)

                    if context is not None and getattr(context, "capability", None) is not None:
                        cap = context.capability
                    elif isinstance(validated_args, dict) and validated_args.get("capability") is not None:
                        cap = validated_args.get("capability")

                    if cap is not None:
                        # Caller supplied a capability directly (e.g. scoped test/internal caller): verify before dispatch
                        try:
                            signer.verify_capability(
                                capability=cap,
                                attempt_id=attempt_id or getattr(cap, "attempt_id", ""),
                                tool_name=tool.name,
                                operation=eff_op,
                                canonical_resource_id=eff_res,
                                canonical_arg_digest=arg_digest,
                                task_id=effective_owner or None,
                                consume=False,
                            )
                        except Exception as cap_err:
                            duration_ms = (time.time() - start_time) * 1000.0
                            logger.error(
                                "[ToolCallingLayer] Pre-invocation capability verification failed closed for '%s': %s",
                                tool.name,
                                type(cap_err).__name__,
                            )
                            res = ActionResult.execution_failure(
                                action=action.canonical_name,
                                error=f"Authorization failed closed: {cap_err}",
                                error_type=type(cap_err).__name__,
                                duration_ms=duration_ms,
                                task_id=action.task_id,
                                tool_name=tool.name,
                            )
                            res.error_code = "AUTHORIZATION_FAILED"
                            return res
                    else:
                        # Authoritative ApprovalManager claim -> CapabilitySigner -> TaskStateStore audit path
                        try:
                            from interaction.pending.confirmation_manager import get_confirmation_manager
                            from persistence.task_state_store import TaskStateStore

                            ctx_meta = dict(getattr(context, "metadata", {}) or {}) if context else {}
                            act_meta = dict(getattr(action, "metadata", {}) or {}) if action else {}
                            merged_meta = {**ctx_meta, **act_meta}
                            parent_task_id = str(merged_meta.get("parent_task_id") or "")
                            step_id = str(merged_meta.get("step_id") or "")
                            plan_id = str(merged_meta.get("plan_id") or "")
                            plan_version = str(merged_meta.get("plan_version") or "")
                            session_id = str((context.session_id if context else None) or merged_meta.get("session_id") or "")

                            am = self._get_approval_manager()
                            audit_ledger = getattr(am, "audit_ledger", None)
                            if audit_ledger is None:
                                raise RuntimeError(
                                    f"Security audit ledger unavailable for sensitive tool '{tool.name}'."
                                )

                            cm = get_confirmation_manager()
                            approval_id = merged_meta.get("approval_id") or cm.get_approval_id(effective_owner, tool.name)
                            # Only treat non-default sessions as strict explicit bindings when comparing against TaskContext
                            explicit_session = session_id if (session_id and session_id != "default_session") else ""
                            if approval_id:
                                rec = am.get_approval(approval_id)
                                if not rec:
                                    approval_id = None
                                elif (
                                    rec.get("canonical_arg_digest") != arg_digest
                                    or rec.get("canonical_resource_id") != eff_res
                                    or rec.get("tool_name") != tool.name
                                    or (rec.get("parent_task_id") and parent_task_id and rec["parent_task_id"] != parent_task_id)
                                    or (rec.get("step_id") and step_id and rec["step_id"] != step_id)
                                    or (rec.get("plan_id") and plan_id and rec["plan_id"] != plan_id)
                                    or (rec.get("plan_version") and plan_version and str(rec["plan_version"]) != str(plan_version))
                                    or (rec.get("session_id") and explicit_session and rec["session_id"] != explicit_session)
                                ):
                                    raise RuntimeError(
                                        f"Approval '{approval_id}' failed canonical binding/payload revalidation for task '{effective_owner}'."
                                    )

                            if not approval_id and hasattr(am, "find_valid_approved_approval"):
                                matched = am.find_valid_approved_approval(
                                    task_id=effective_owner,
                                    tool_name=tool.name,
                                    operation=eff_op,
                                    canonical_resource_id=eff_res,
                                    canonical_arg_digest=arg_digest,
                                    parent_task_id=parent_task_id,
                                    step_id=step_id,
                                    plan_id=plan_id,
                                    plan_version=plan_version,
                                    session_id=explicit_session,
                                )
                                if matched:
                                    approval_id = matched.get("approval_id")

                            if not approval_id:
                                raise RuntimeError(
                                    f"Sensitive tool '{tool.name}' lacks trusted approval_id for task '{effective_owner}'."
                                )

                            try:
                                _sc_pre_claim = (
                                    task_ctx.get("safety_controller")
                                    if isinstance(task_ctx, dict)
                                    else getattr(task_ctx, "safety_controller", None)
                                ) if task_ctx is not None else None
                                if _sc_pre_claim is None:
                                    from security.safety_controller import get_safety_controller
                                    _sc_pre_claim = get_safety_controller()
                                _grp_pc = str(getattr(tool, "tool_group", "") or "").lower()
                                _tn_pc = str(getattr(tool, "name", "") or "").lower()
                                _is_nat_pc = _grp_pc == "desktop" or _tn_pc.startswith(("desktop.", "mouse", "keyboard", "send_input"))
                                _is_fg_pc = _is_nat_pc or _grp_pc in ("browser", "spotify", "whatsapp", "vscode")
                                _exp_sg_pc = None
                                for _src_d in (
                                    getattr(action, "metadata", None),
                                    task_ctx if isinstance(task_ctx, dict) else getattr(task_ctx, "metadata", None),
                                ):
                                    if isinstance(_src_d, dict) and _src_d.get("expected_safety_generation") is not None:
                                        _exp_sg_pc = int(_src_d["expected_safety_generation"])
                                        break
                                _auth_pc = _sc_pre_claim.authorize_dispatch(
                                    task_id=effective_owner,
                                    is_foreground_gui=_is_fg_pc,
                                    is_native_gui=_is_nat_pc,
                                    expected_safety_generation=_exp_sg_pc,
                                )
                                if not _auth_pc.allowed:
                                    raise RuntimeError(f"Execution blocked by safety controller: {_auth_pc.reason}")
                            except ImportError:
                                pass

                            proc_id = signer.process_instance_id
                            store = self._get_task_store()
                            lease_id = f"lease-{uuid.uuid4().hex[:8]}"

                            attempt_id = store.create_execution_attempt(
                                task_id=effective_owner,
                                tool_name=tool.name,
                                operation=eff_op,
                                canonical_resource_id=eff_res,
                                canonical_arg_digest=arg_digest,
                                lease_id=lease_id,
                                status="PREPARING",
                                process_instance_id=proc_id,
                            )

                            self._fire_barrier(
                                "approval_claim",
                                {
                                    "tool_name": tool.name,
                                    "task_id": effective_owner,
                                    "parent_task_id": parent_task_id,
                                    "plan_id": plan_id,
                                    "plan_version": plan_version,
                                    "attempt_id": attempt_id,
                                    "approval_id": approval_id,
                                },
                            )
                            am.claim_approval_for_attempt(
                                attempt_id=attempt_id,
                                approval_id=approval_id,
                                lease_id=lease_id,
                            )
                            claimed_approval = True

                            self._fire_barrier(
                                "capability_reservation",
                                {
                                    "tool_name": tool.name,
                                    "task_id": effective_owner,
                                    "parent_task_id": parent_task_id,
                                    "plan_id": plan_id,
                                    "plan_version": plan_version,
                                    "attempt_id": attempt_id,
                                    "approval_id": approval_id,
                                },
                            )
                            cap = signer.sign_capability(
                                task_id=effective_owner,
                                attempt_id=attempt_id,
                                approval_id=approval_id,
                                tool_name=tool.name,
                                operation=eff_op,
                                canonical_resource_id=eff_res,
                                canonical_arg_digest=arg_digest,
                            )

                            # Verify issued capability before recording or invoking adapter
                            signer.verify_capability(
                                capability=cap,
                                attempt_id=attempt_id,
                                tool_name=tool.name,
                                operation=eff_op,
                                canonical_resource_id=eff_res,
                                canonical_arg_digest=arg_digest,
                                task_id=effective_owner,
                                consume=False,
                            )

                            # Persist capability issuance: PREPARING -> CAPABILITY_ISSUED
                            cap_token_hash = hashlib.sha256(cap.signature.encode("utf-8")).hexdigest()
                            cap_expires_at = time.time() + (cap.valid_until_monotonic - time.monotonic())
                            store.record_capability_issued(
                                attempt_id=attempt_id,
                                capability_id=cap.capability_id,
                                capability_token_hash=cap_token_hash,
                                capability_expires_at_utc=cap_expires_at,
                                process_instance_id=proc_id,
                                audit_ledger=audit_ledger,
                            )

                            self._fire_barrier(
                                "invoking_boundary",
                                {
                                    "tool_name": tool.name,
                                    "task_id": effective_owner,
                                    "parent_task_id": parent_task_id,
                                    "plan_id": plan_id,
                                    "plan_version": plan_version,
                                    "attempt_id": attempt_id,
                                    "approval_id": approval_id,
                                },
                            )
                            # Atomic SQLite BEGIN IMMEDIATE check + INVOKING boundary recording
                            store.record_invoking_boundary(
                                attempt_id=attempt_id,
                                process_instance_id=proc_id,
                                audit_ledger=audit_ledger,
                                parent_task_id=parent_task_id or None,
                                plan_id=plan_id or None,
                                plan_version=plan_version or None,
                            )
                            invoking_persisted = True
                            if parent_task_id:
                                store.persist_lifecycle_event(parent_task_id, "STEP_INVOKING", {
                                    "parent_task_id": parent_task_id,
                                    "child_task_id": effective_owner,
                                    "step_id": step_id,
                                    "plan_id": plan_id,
                                    "plan_version": plan_version,
                                    "attempt_id": attempt_id,
                                    "approval_id": approval_id,
                                })
                        except Exception as auth_claim_err:
                            duration_ms = (time.time() - start_time) * 1000.0
                            logger.error(
                                "[ToolCallingLayer] Pre-invocation security failure (fail closed) for '%s': %s",
                                tool.name,
                                type(auth_claim_err).__name__,
                            )
                            if attempt_id and store:
                                try:
                                    curr_am = self._get_approval_manager()
                                    store.finalize_execution_and_approval(
                                        attempt_id=attempt_id,
                                        task_id=effective_owner,
                                        approval_id=approval_id if claimed_approval else None,
                                        outcome="FAILED",
                                        error_type=type(auth_claim_err).__name__,
                                        error_message=str(auth_claim_err),
                                        process_instance_id=proc_id,
                                        audit_ledger=getattr(curr_am, "audit_ledger", None),
                                    )
                                except Exception as fin_pre_err:
                                    logger.error(
                                        "[ToolCallingLayer] Pre-invocation cleanup failure for attempt '%s': %s",
                                        attempt_id,
                                        type(fin_pre_err).__name__,
                                    )
                            res = ActionResult.execution_failure(
                                action=action.canonical_name,
                                error=f"Sensitive execution denied (fail closed): {auth_claim_err}",
                                error_type=type(auth_claim_err).__name__,
                                duration_ms=duration_ms,
                                task_id=action.task_id,
                                tool_name=tool.name,
                            )
                            res.error_code = "AUTHORIZATION_FAILED"
                            return res

                    if cap is None:
                        duration_ms = (time.time() - start_time) * 1000.0
                        res = ActionResult.execution_failure(
                            action=action.canonical_name,
                            error=f"Sensitive execution denied: missing capability for '{tool.name}'.",
                            error_type="MissingExecutionCapabilityError",
                            duration_ms=duration_ms,
                            task_id=action.task_id,
                            tool_name=tool.name,
                        )
                        res.error_code = "MISSING_CAPABILITY"
                        return res

                if not is_sensitive:
                    self._fire_barrier(
                        "invoking_boundary",
                        {
                            "tool_name": tool.name,
                            "task_id": action.task_id,
                            "parent_task_id": exec_parent_id,
                            "plan_id": exec_plan_id,
                            "plan_version": exec_plan_ver,
                        },
                    )
                pre_exec_fence = _check_orchestrated_plan_eligible()
                if pre_exec_fence and not invoking_persisted:
                    duration_ms = (time.time() - start_time) * 1000.0
                    res = ActionResult.execution_failure(
                        action=action.canonical_name,
                        error=f"Execution blocked immediately before adapter invocation: {pre_exec_fence}",
                        error_type="IdentityConsistencyError",
                        duration_ms=duration_ms,
                        task_id=action.task_id,
                        tool_name=tool.name,
                    )
                    res.error_code = "PLAN_FENCED_OR_SUPERSEDED"
                    return res

                raw_result = None
                _active_sc = None
                _inflight_entered = False
                if is_sensitive and task_ctx is not None and not getattr(task_ctx, "capability_signer", None):
                    try:
                        setattr(task_ctx, "capability_signer", signer)
                    except Exception:
                        pass
                try:
                    _active_sc = (
                        task_ctx.get("safety_controller")
                        if isinstance(task_ctx, dict)
                        else getattr(task_ctx, "safety_controller", None)
                    ) if task_ctx is not None else None
                    if _active_sc is None:
                        from security.safety_controller import get_safety_controller
                        _active_sc = get_safety_controller()
                    _grp_ex = str(getattr(tool, "tool_group", "") or "").lower()
                    _tn_ex = str(getattr(tool, "name", "") or "").lower()
                    _is_nat_ex = _grp_ex == "desktop" or _tn_ex.startswith(("desktop.", "mouse", "keyboard", "send_input"))
                    _is_fg_ex = _is_nat_ex or _grp_ex in ("browser", "spotify", "whatsapp", "vscode")
                    _exp_sg_ex = None
                    for _src_d in (
                        getattr(action, "metadata", None),
                        task_ctx if isinstance(task_ctx, dict) else getattr(task_ctx, "metadata", None),
                    ):
                        if isinstance(_src_d, dict) and _src_d.get("expected_safety_generation") is not None:
                            _exp_sg_ex = int(_src_d["expected_safety_generation"])
                            break
                    _auth_ex = _active_sc.authorize_dispatch(
                        task_id=effective_owner,
                        is_foreground_gui=_is_fg_ex,
                        is_native_gui=_is_nat_ex,
                        expected_safety_generation=_exp_sg_ex,
                    )
                    if not _auth_ex.allowed:
                        if attempt_id and approval_id and store and invoking_persisted:
                            try:
                                curr_am = self._get_approval_manager()
                                store.finalize_execution_and_approval(
                                    attempt_id=attempt_id,
                                    task_id=effective_owner,
                                    approval_id=approval_id,
                                    outcome="FAILED",
                                    error_type="SafetyStoppedError" if _auth_ex.is_emergency_stop else "UserTakeoverError",
                                    error_message=_auth_ex.reason,
                                    process_instance_id=proc_id,
                                    audit_ledger=getattr(curr_am, "audit_ledger", None),
                                )
                            except Exception:
                                pass
                        _act_nm = str(getattr(action, "canonical_name", None) or getattr(action, "tool_name", None) or tool.name)
                        res = ActionResult.execution_failure(
                            action=_act_nm,
                            error=_auth_ex.reason or "Execution blocked immediately before adapter invocation",
                            error_type="SafetyStoppedError" if _auth_ex.is_emergency_stop else "UserTakeoverError",
                            duration_ms=(time.time() - start_time) * 1000.0,
                            task_id=action.task_id,
                            tool_name=tool.name,
                        )
                        res.error_code = _auth_ex.error_code or "SAFETY_BLOCKED"
                        res["retryable"] = False
                        return res
                    _active_sc.enter_in_flight(effective_owner or action.task_id or "tool_call")
                    _inflight_entered = True
                except ImportError:
                    _active_sc = None
                if exec_parent_id:
                    with self._inflight_lock:
                        self._in_flight_parent_counts[exec_parent_id] = self._in_flight_parent_counts.get(exec_parent_id, 0) + 1
                try:
                    self._fire_barrier(
                        "adapter_enter",
                        {
                            "tool_name": tool.name,
                            "task_id": action.task_id,
                            "parent_task_id": exec_parent_id,
                            "plan_id": exec_plan_id,
                            "plan_version": exec_plan_ver,
                            "attempt_id": attempt_id,
                        },
                    )
                    raw_result = tool.execute(
                        params=validated_args,
                        context=task_ctx,
                        cancellation_token=token,
                        capability=cap,
                        attempt_id=attempt_id,
                        operation=eff_op,
                        canonical_resource_id=eff_res,
                    )
                    self._fire_barrier(
                        "result_receipt",
                        {
                            "tool_name": tool.name,
                            "task_id": action.task_id,
                            "parent_task_id": exec_parent_id,
                            "plan_id": exec_plan_id,
                            "plan_version": exec_plan_ver,
                            "attempt_id": attempt_id,
                        },
                    )
                except Exception as exc:
                    duration_ms = (time.time() - start_time) * 1000.0
                    tb = traceback.format_exc()
                    logger.error(f"[ToolCallingLayer] Unhandled exception during execution of '{tool.name}': {exc}\n{tb}")
                    # Failure after entering INVOKING boundary must preserve uncertainty (no blind replay)
                    uncertain = invoking_persisted
                    fin_outcome = "OUTCOME_UNKNOWN" if uncertain else "FAILED"
                    if attempt_id and approval_id and store and invoking_persisted:
                        try:
                            curr_am = self._get_approval_manager()
                            store.finalize_execution_and_approval(
                                attempt_id=attempt_id,
                                task_id=effective_owner,
                                approval_id=approval_id,
                                outcome=fin_outcome,
                                error_type=type(exc).__name__,
                                error_message=str(exc),
                                process_instance_id=proc_id,
                                audit_ledger=getattr(curr_am, "audit_ledger", None),
                            )
                        except Exception as fin_exc:
                            logger.error(f"[ToolCallingLayer] Finalization error on exception for attempt '{attempt_id}': {fin_exc}")
                    res = ActionResult.execution_failure(
                        action=action.canonical_name,
                        error=f"Unhandled exception during tool execution '{tool.name}': {str(exc)}",
                        error_type=type(exc).__name__,
                        duration_ms=duration_ms,
                        task_id=action.task_id,
                        tool_name=tool.name,
                    )
                    if uncertain:
                        res.status = ExecutionStatus.OUTCOME_UNKNOWN
                        res.execution_status = "OUTCOME_UNKNOWN"
                        res.error_code = "OUTCOME_UNKNOWN"
                    return res
                finally:
                    if _inflight_entered and _active_sc is not None:
                        _active_sc.exit_in_flight(effective_owner or action.task_id or "tool_call")
                    if exec_parent_id:
                        with self._inflight_lock:
                            cur_cnt = self._in_flight_parent_counts.get(exec_parent_id, 0) - 1
                            if cur_cnt <= 0:
                                self._in_flight_parent_counts.pop(exec_parent_id, None)
                            else:
                                self._in_flight_parent_counts[exec_parent_id] = cur_cnt
                    if attempt_id and approval_id and store and invoking_persisted:
                        try:
                            raw_status = str(
                                raw_result.get("execution_status") or raw_result.get("status", "")
                            ).upper() if raw_result is not None else "OUTCOME_UNKNOWN"
                            if raw_result is None or "OUTCOME_UNKNOWN" in raw_status or getattr(raw_result, "is_outcome_unknown", False):
                                outcome = "OUTCOME_UNKNOWN"
                            elif raw_result.success:
                                outcome = "SUCCEEDED"
                            else:
                                outcome = "FAILED"
                            err_t = raw_result.error_type if (raw_result and not raw_result.success) else None
                            err_m = raw_result.error if (raw_result and not raw_result.success) else None
                            curr_am = self._get_approval_manager()
                            store.finalize_execution_and_approval(
                                attempt_id=attempt_id,
                                task_id=effective_owner,
                                approval_id=approval_id,
                                outcome=outcome,
                                error_type=err_t,
                                error_message=err_m,
                                process_instance_id=proc_id,
                                audit_ledger=getattr(curr_am, "audit_ledger", None),
                            )
                            from interaction.pending.confirmation_manager import get_confirmation_manager
                            get_confirmation_manager().consume_confirmed(effective_owner, tool.name)
                        except Exception as final_err:
                            logger.error(f"[ToolCallingLayer] Finalization error for attempt '{attempt_id}': {final_err}")

                # 8. Tool Verification Probe
                final_result = raw_result
                if tool.has_verification and final_result.success:
                    try:
                        self._fire_barrier(
                            "verification",
                            {
                                "tool_name": tool.name,
                                "task_id": action.task_id,
                                "parent_task_id": exec_parent_id,
                                "plan_id": exec_plan_id,
                                "plan_version": exec_plan_ver,
                                "attempt_id": attempt_id,
                            },
                        )
                        final_result = tool.verify(validated_args, final_result, task_ctx)
                    except Exception as verif_exc:
                        final_result.verification_status = VerificationStatus.UNAVAILABLE.value
                        final_result["verification_error"] = str(verif_exc)

        except ResourceTimeoutError as r_err:
            duration_ms = (time.time() - start_time) * 1000.0
            logger.warning("[ToolCallingLayer] Resource lock acquisition timed out for %s: %s", effective_owner, r_err)
            res = ActionResult.execution_failure(
                action=action.canonical_name,
                error=f"Resource lock acquisition failed: {str(r_err)}",
                error_type="ResourceLockTimeoutError",
                duration_ms=duration_ms,
                task_id=action.task_id,
                tool_name=tool.name,
            )
            res.error_code = "RESOURCE_LOCK_TIMEOUT"
            return res

        # Step 9: Enrich Result Metadata
        duration_ms = (time.time() - start_time) * 1000.0
        if final_result.get("duration_ms", 0.0) == 0.0:
            final_result.duration_ms = duration_ms

        if not final_result.get("task_id") and action.task_id:
            final_result.task_id = action.task_id
        if not final_result.get("tool_name"):
            final_result.tool_name = tool.name
        if attempt_id:
            final_result["attempt_id"] = attempt_id
        final_result["action_id"] = action.action_id
        final_result["canonical_action"] = action.canonical_name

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

        def _find_unresolved_template(value: Any, path_key: str = "", depth: int = 0) -> Optional[tuple[str, str]]:
            if depth > 8:
                return (path_key or "root", "<exceeds max nesting depth 8>")
            if isinstance(value, str) and "{{" in value and "}}" in value:
                return (path_key, value)
            if isinstance(value, dict):
                for k, v in value.items():
                    sub_key = f"{path_key}.{k}" if path_key else str(k)
                    hit = _find_unresolved_template(v, sub_key, depth + 1)
                    if hit is not None:
                        return hit
            elif isinstance(value, (list, tuple)):
                for idx, item in enumerate(value):
                    hit = _find_unresolved_template(item, f"{path_key}[{idx}]", depth + 1)
                    if hit is not None:
                        return hit
            return None

        unresolved = _find_unresolved_template(filled_args)
        if unresolved is not None:
            bad_key, bad_val = unresolved
            return {}, f"Unresolved dependency template in parameter '{bad_key}': {bad_val!r}."

        for param_name, param_def in schema.parameters.items():
            if param_name not in filled_args or filled_args[param_name] is None:
                continue
            val = filled_args[param_name]
            expected_type = str(
                getattr(param_def, "type", None) or getattr(param_def, "type_name", "") or ""
            ).lower()
            if expected_type in ("string", "str") and not isinstance(val, str):
                return {}, f"Parameter '{param_name}' must be string, got {type(val).__name__}."
            if expected_type in ("integer", "int") and (isinstance(val, bool) or not isinstance(val, int)):
                return {}, f"Parameter '{param_name}' must be int, got {type(val).__name__}."
            if expected_type in ("boolean", "bool") and not isinstance(val, bool):
                return {}, f"Parameter '{param_name}' must be bool, got {type(val).__name__}."
            enum_vals = getattr(param_def, "enum_values", None)
            if enum_vals and val not in enum_vals:
                return {}, f"Parameter '{param_name}'={val!r} not in allowed values {enum_vals}."

        return filled_args, None

    @staticmethod
    def _derive_canonical_resource_id(tool: BaseTool, params: Optional[Dict[str, Any]]) -> str:
        """Single shared helper deriving canonical_resource_id identically across pending creation and invocation claim."""
        clean = params if isinstance(params, dict) else {}

        def _canon_fs_value(raw_val: Any) -> str:
            raw_s = str(raw_val or "").strip()
            if not raw_s:
                return ""
            if getattr(tool, "name", "").startswith(("files.", "reference.")):
                try:
                    from capabilities.filesystem.path_sanitizer import get_path_sanitizer
                    ok, resolved, _err = get_path_sanitizer().sanitize_path(raw_s)
                    if ok and resolved:
                        return str(resolved)
                except Exception:
                    pass
            return raw_s

        if clean.get("source_path") and clean.get("destination_path"):
            src = _canon_fs_value(clean["source_path"])
            dst = _canon_fs_value(clean["destination_path"])
            return f"move:{src}->{dst}"

        fs_target = (
            clean.get("path")
            or clean.get("file_path")
            or clean.get("source_path")
            or clean.get("artifact_path")
        )
        if fs_target:
            return _canon_fs_value(fs_target)

        if getattr(tool, "name", "").startswith("browser."):
            b_target = str(
                clean.get("target")
                or clean.get("url")
                or clean.get("tab_id")
                or tool.name
            )
            doc_or_url = str(clean.get("document_id") or clean.get("url") or "").strip()
            return f"{b_target}@{doc_or_url}" if doc_or_url and doc_or_url != b_target else b_target

        return str(
            clean.get("group_jid")
            or clean.get("target")
            or clean.get("contact")
            or clean.get("contact_name")
            or clean.get("phone")
            or tool.name
        )

    @staticmethod
    def _extract_preserved_identity_metadata(
        clean_params: Dict[str, Any],
        raw_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Preserves authoritative non-secret target/group identity attributes across confirmation gates."""
        raw = raw_params if isinstance(raw_params, dict) else {}
        resolved = raw.get("_resolved_identity") or raw.get("pre_resolved_identity")
        extracted: Dict[str, Any] = {}

        raw_name = getattr(resolved, "name", None) if resolved else None
        contact_name = (
            clean_params.get("contact_name")
            or clean_params.get("contact")
            or (raw_name if isinstance(raw_name, str) else None)
        )
        if isinstance(contact_name, str) and contact_name:
            extracted["contact_name"] = contact_name

        raw_dn = getattr(resolved, "display_name", None) if resolved else None
        display_name = (
            clean_params.get("display_name")
            or (raw_dn if isinstance(raw_dn, str) else None)
            or contact_name
        )
        if isinstance(display_name, str) and display_name:
            extracted["display_name"] = display_name

        raw_rt = getattr(resolved, "recipient_type", None) if resolved else None
        rec_type = clean_params.get("recipient_type") or (raw_rt if isinstance(raw_rt, str) else None)
        raw_ig = getattr(resolved, "is_group", False) if resolved else False
        is_grp = bool(
            (isinstance(clean_params.get("is_group"), bool) and clean_params.get("is_group"))
            or (isinstance(rec_type, str) and str(rec_type).upper().strip() == "GROUP")
            or (isinstance(raw_ig, bool) and raw_ig)
            or (isinstance(raw_rt, str) and str(raw_rt).upper().strip() == "GROUP")
        )
        if is_grp:
            extracted["is_group"] = True
            extracted["recipient_type"] = "GROUP"
        elif isinstance(rec_type, str) and rec_type:
            extracted["recipient_type"] = rec_type
            if isinstance(clean_params.get("is_group"), bool):
                extracted["is_group"] = clean_params["is_group"]

        raw_gj = getattr(resolved, "group_jid", None) if resolved else None
        group_jid = clean_params.get("group_jid") or (raw_gj if isinstance(raw_gj, str) else None)
        if isinstance(group_jid, str) and group_jid:
            extracted["group_jid"] = group_jid

        p_count = clean_params.get("participant_count")
        if p_count is None and resolved is not None:
            p_count = getattr(resolved, "participant_count", None)
        if isinstance(p_count, int) and not isinstance(p_count, bool):
            extracted["participant_count"] = p_count

        return extracted

    def _has_valid_durable_approval(
        self,
        tool: BaseTool,
        args: Dict[str, Any],
        context: Optional[TaskContext] = None,
        action: Optional[ToolCallRequest] = None,
    ) -> bool:
        """Checks whether an unexpired, payload-bound APPROVED record exists in ApprovalManager."""
        task_id = (context.task_id if context else None) or (action.task_id if action else None)
        if not task_id:
            return False
        ctx_meta = dict(getattr(context, "metadata", {}) or {}) if context else {}
        act_meta = dict(getattr(action, "metadata", {}) or {}) if action else {}
        merged_meta = {**ctx_meta, **act_meta}
        eff_op = (getattr(action, "operation", None) if action else None) or (tool.name.split(".", 1)[1] if "." in tool.name else tool.name)
        clean_params = {
            k: v for k, v in (args or {}).items()
            if not str(k).startswith("_") and k not in ("capability", "attempt_id")
        }
        eff_res = self._derive_canonical_resource_id(tool, clean_params)
        try:
            from security.approval_manager import (
                canonicalize_arguments,
                compute_payload_sha256,
            )
            arg_digest = compute_payload_sha256(canonicalize_arguments(clean_params))
            am = self._get_approval_manager()
            explicit_id = merged_meta.get("approval_id")
            if explicit_id:
                rec = am.get_approval(explicit_id)
                if (
                    rec
                    and rec.get("status") == "APPROVED"
                    and rec.get("task_id") == task_id
                    and rec.get("tool_name") == tool.name
                    and rec.get("canonical_resource_id") == eff_res
                    and rec.get("canonical_arg_digest") == arg_digest
                    and rec.get("expires_at_utc", 0.0) >= time.time()
                ):
                    if rec.get("parent_task_id") and merged_meta.get("parent_task_id") and rec["parent_task_id"] != str(merged_meta["parent_task_id"]):
                        return False
                    if rec.get("step_id") and merged_meta.get("step_id") and rec["step_id"] != str(merged_meta["step_id"]):
                        return False
                    if rec.get("plan_id") and merged_meta.get("plan_id") and rec["plan_id"] != str(merged_meta["plan_id"]):
                        return False
                    if rec.get("plan_version") and merged_meta.get("plan_version") and str(rec["plan_version"]) != str(merged_meta["plan_version"]):
                        return False
                    sess = (context.session_id if context else None) or merged_meta.get("session_id")
                    if rec.get("session_id") and sess and str(sess) != "default_session" and rec["session_id"] != str(sess):
                        return False
                    return True
                return False
            if hasattr(am, "find_valid_approved_approval"):
                sess = (context.session_id if context else None) or merged_meta.get("session_id") or ""
                explicit_sess = str(sess) if (sess and str(sess) != "default_session") else ""
                return am.find_valid_approved_approval(
                    task_id=task_id,
                    tool_name=tool.name,
                    operation=eff_op,
                    canonical_resource_id=eff_res,
                    canonical_arg_digest=arg_digest,
                    parent_task_id=str(merged_meta.get("parent_task_id") or ""),
                    step_id=str(merged_meta.get("step_id") or ""),
                    plan_id=str(merged_meta.get("plan_id") or ""),
                    plan_version=str(merged_meta.get("plan_version") or ""),
                    session_id=explicit_sess,
                ) is not None
        except Exception:
            return False
        return False

    def _evaluate_permissions(
        self,
        tool: BaseTool,
        args: Dict[str, Any],
        context: Optional[TaskContext] = None,
        action: Optional[ToolCallRequest] = None,
    ) -> Dict[str, Any]:
        """
        Integrates with the existing PermissionManager and tool's permission level.
        """
        # Determine explicit confirmation status
        action_meta = getattr(action, "metadata", {}) if action else {}
        ctx_meta = getattr(context, "metadata", {}) if context else {}
        action_args = getattr(action, "arguments", {}) if action else {}
        if not isinstance(action_meta, dict):
            action_meta = {}
        if not isinstance(ctx_meta, dict):
            ctx_meta = {}
        if not isinstance(action_args, dict):
            action_args = {}
        is_orchestrated = bool((ctx_meta.get("parent_task_id") or action_meta.get("parent_task_id") or "").strip())

        is_confirmed = False
        task_id = (context.task_id if context else None) or (action.task_id if action else None)
        try:
            from interaction.pending.confirmation_manager import get_confirmation_manager
            cm = get_confirmation_manager()
            if task_id:
                if cm.is_action_confirmed(task_id, tool.name, args):
                    is_confirmed = True
        except Exception:
            pass

        if not is_confirmed:
            is_confirmed = self._has_valid_durable_approval(tool, args, context, action)

        if not is_confirmed and context is not None and getattr(context, "capability", None) is not None:
            is_confirmed = True

        # 1. Authoritative check via PermissionManager (propagate caller/context provenance cleanly)
        try:
            eval_args = dict(args or {})
            for src_key in ("input_source", "source"):
                cand = ctx_meta.get(src_key) or action_meta.get(src_key)
                if cand and str(cand).strip().upper() in {"TOOL", "TOOL_OUTPUT", "WEB", "WEB_CONTENT", "DOCUMENT", "ASSISTANT", "UNTRUSTED", "EXTERNAL"}:
                    eval_args["input_source"] = cand
                    break
            if not eval_args.get("input_source"):
                ctx_src = ctx_meta.get("input_source") or ctx_meta.get("source") or action_meta.get("input_source") or action_meta.get("source")
                if ctx_src:
                    eval_args["input_source"] = ctx_src
            perm_res = self.permission_manager._evaluate_risk(tool.name, eval_args)
            if not perm_res.is_allowed:
                return {
                    "allowed": False,
                    "reason": perm_res.reason,
                    "error_type": "PermissionDeniedError",
                }
            if perm_res.risk == RiskLevel.DANGEROUS and ("Unrecognized" not in perm_res.reason or tool.permission_level == PermissionLevel.DANGEROUS):
                if is_confirmed:
                    return {"allowed": True, "confirmation_required": True, "confirmed": True}
                if is_orchestrated:
                    return {
                        "allowed": True,
                        "confirmation_required": True,
                        "confirmed": False,
                        "prompt": f"Action {tool.name} requires explicit human approval: {perm_res.reason}",
                    }
                return {
                    "allowed": False,
                    "reason": f"Execution of dangerous action '{tool.name}' is blocked without explicit confirmation: {perm_res.reason}",
                    "error_type": "PermissionDeniedError",
                }
            if perm_res.risk == RiskLevel.CONFIRMATION_REQUIRED:
                if is_confirmed:
                    return {"allowed": True, "confirmation_required": True, "confirmed": True}
                return {
                    "allowed": True,
                    "confirmation_required": True,
                    "confirmed": False,
                    "prompt": f"Action {tool.name} requires confirmation: {perm_res.reason}",
                }
        except Exception:
            pass

        # 2. Dangerous tools require explicit confirmation
        if tool.permission_level == PermissionLevel.DANGEROUS:
            if is_confirmed:
                return {"allowed": True, "confirmation_required": True, "confirmed": True}
            if is_orchestrated:
                return {
                    "allowed": True,
                    "confirmation_required": True,
                    "confirmed": False,
                    "prompt": f"Dangerous action '{tool.name}' requires explicit human approval with parameters: {args}",
                }
            return {
                "allowed": False,
                "reason": f"Execution of dangerous tool '{tool.name}' is blocked without explicit confirmation.",
                "error_type": "SecurityPermissionDenied",
            }

        # 3. Confirmation required tools
        if tool.permission_level == PermissionLevel.CONFIRMATION_REQUIRED:
            if is_confirmed:
                return {"allowed": True, "confirmation_required": True, "confirmed": True}
            return {
                "allowed": True,
                "confirmation_required": True,
                "confirmed": False,
                "prompt": f"Are you sure you want to execute {tool.name} with parameters: {args}?",
            }

        # 3b. Dynamic risk sensitivity (e.g. overwriting existing file or parameter escalation)
        if tool.is_sensitive(args):
            if is_confirmed:
                return {"allowed": True, "confirmation_required": True, "confirmed": True}
            return {
                "allowed": True,
                "confirmation_required": True,
                "confirmed": False,
                "prompt": f"Action '{tool.name}' requires confirmation with parameters: {args}",
            }

        # 4. READ_ONLY and SAFE_WRITE tools (except terminal.execute) are allowed by default contract
        if tool.permission_level == PermissionLevel.READ_ONLY:
            return {"allowed": True, "confirmation_required": False}
        if tool.permission_level == PermissionLevel.SAFE_WRITE and tool.name != "terminal.execute":
            return {"allowed": True, "confirmation_required": False}

        return {"allowed": True, "confirmation_required": False}


_DEFAULT_CALLING_LAYER: Optional[ToolCallingLayer] = None


def get_tool_calling_layer() -> ToolCallingLayer:
    """Returns the canonical process-wide ToolCallingLayer singleton."""
    global _DEFAULT_CALLING_LAYER
    if _DEFAULT_CALLING_LAYER is None:
        from execution.tools.registry import get_tool_registry
        _DEFAULT_CALLING_LAYER = ToolCallingLayer(registry=get_tool_registry())
    return _DEFAULT_CALLING_LAYER


def get_bound_tool_calling_layer() -> Optional[ToolCallingLayer]:
    """Returns the currently bound ToolCallingLayer without lazily creating a default."""
    return _DEFAULT_CALLING_LAYER


def set_tool_calling_layer(calling_layer: Optional[ToolCallingLayer]) -> None:
    """Binds or clears the process-wide ToolCallingLayer singleton (used by bootstrap)."""
    global _DEFAULT_CALLING_LAYER
    _DEFAULT_CALLING_LAYER = calling_layer


def reset_tool_calling_layer() -> None:
    """Resets the process-wide ToolCallingLayer singleton."""
    global _DEFAULT_CALLING_LAYER
    _DEFAULT_CALLING_LAYER = None


__all__ = [
    "ToolCallingLayer",
    "get_tool_calling_layer",
    "get_bound_tool_calling_layer",
    "set_tool_calling_layer",
    "reset_tool_calling_layer",
]
