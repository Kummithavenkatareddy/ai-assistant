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

import time
import traceback
import logging
import threading
import hashlib
from typing import Dict, Any, Optional, List, Union

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from contracts.tool import BaseTool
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
from core.session.context import TaskContext
from core.cancellation.token import CancellationToken
from core.resources.resource_manager import ResourceManager
from core.resources.errors import ResourceTimeoutError
from core.resources.desktop_focus import DesktopFocusManager, get_desktop_focus_manager
from execution.tools.registry import ToolRegistry, ToolNotFoundError
from execution.tools.request import ToolCallRequest
from security.permission_manager import PermissionManager, RiskLevel

logger = logging.getLogger(__name__)



FORBIDDEN_CALLER_FLAGS = frozenset({
    "confirmed",
    "_confirmed",
    "approved",
    "is_confirmed",
    "bypass_approval",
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
    ) -> None:
        self.registry = registry
        self.permission_manager = permission_manager or PermissionManager()
        self.resource_manager = resource_manager or ResourceManager.get_instance()
        self.desktop_focus_manager = desktop_focus_manager or get_desktop_focus_manager()
        self.is_shadow_mode = is_shadow_mode
        self._cache_lock = threading.RLock()
        self._idempotency_cache: Dict[str, ActionResult] = {}
        self._request_cache: Dict[str, ActionResult] = {}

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

        # Idempotency and Deduplication Check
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

        # Convert ToolCallRequest to StructuredAction
        structured_action = StructuredAction(
            tool=request.tool_name,
            operation="",
            arguments=dict(request.arguments or {}),
            task_id=request.task_id or (context.task_id if context else ""),
            observation_ref=getattr(request, "observation_ref", None),
        )

        res = self.execute_action(
            action=structured_action,
            context=context,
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

        # Cache on success
        if res.success:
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
        if action.observation_ref and active_observation_id:
            if action.observation_ref != active_observation_id:
                err_msg = (
                    f"Stale observation reference: Action references '{action.observation_ref}', "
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

        # Step 5: Permission Evaluation (Reject actions violating permissions)
        perm_res = self._evaluate_permissions(tool, validated_args, context, action=action)
        # Also check declared risk_level on action
        if action.risk_level == ActionRiskLevel.DANGEROUS.value:
            is_confirmed = False
            task_id = (context.task_id if context else None) or (action.task_id if action else None)
            try:
                from core.confirmation_manager import get_confirmation_manager
                cm = get_confirmation_manager()
                if task_id and cm.is_action_confirmed(task_id, tool.name, validated_args):
                    is_confirmed = True
            except Exception:
                pass
            if not is_confirmed and context is not None and getattr(context, "capability", None) is not None:
                is_confirmed = True
            if not is_confirmed:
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
            try:
                from core.confirmation_manager import get_confirmation_manager
                cm = get_confirmation_manager()
                task_id = (context.task_id if context else None) or (action.task_id if action else None) or "default_task"
                cm.register_confirmation(
                    goal_id=task_id,
                    action_name=tool.name,
                    prompt_text=prompt,
                    parameters=validated_args,
                )
            except Exception as conf_err:
                logger.warning(f"[ToolCallingLayer] Failed to register pending confirmation: {conf_err}")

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
                data={"confirmation_prompt": prompt, "parameters": validated_args},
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

                # Check if tool requires execution capability
                is_sensitive = tool.is_sensitive(validated_args)
                if is_sensitive:
                    if context is not None and getattr(context, "capability", None):
                        cap = context.capability
                    elif isinstance(validated_args, dict) and validated_args.get("capability"):
                        cap = validated_args.get("capability")

                    # If no capability yet, attempt authoritative claim from ApprovalManager
                    if cap is None:
                        try:
                            from core.confirmation_manager import get_confirmation_manager
                            from security.approval_manager import (
                                get_approval_manager,
                                canonicalize_arguments,
                                compute_payload_sha256,
                            )
                            from security.capability import get_capability_signer
                            from core.task_state_store import TaskStateStore
                            import uuid

                            cm = get_confirmation_manager()
                            approval_id = cm.get_approval_id(effective_owner, tool.name)
                            if approval_id:
                                signer = getattr(tool, "signer", None) or get_capability_signer()
                                proc_id = signer.process_instance_id
                                store = TaskStateStore.get_instance()

                                clean_params = {
                                    k: v for k, v in validated_args.items()
                                    if not str(k).startswith("_") and k not in ("capability", "attempt_id")
                                }
                                canonical_args = canonicalize_arguments(clean_params)
                                arg_digest = compute_payload_sha256(canonical_args)
                                eff_op = action.operation or (tool.name.split(".", 1)[1] if "." in tool.name else tool.name)
                                eff_resource_id = str(clean_params.get("path") or clean_params.get("file_path") or tool.name)
                                lease_id = f"lease-{uuid.uuid4().hex[:8]}"

                                attempt_id = store.create_execution_attempt(
                                    task_id=effective_owner,
                                    tool_name=tool.name,
                                    operation=eff_op,
                                    canonical_resource_id=eff_resource_id,
                                    canonical_arg_digest=arg_digest,
                                    lease_id=lease_id,
                                    status="PREPARING",
                                    process_instance_id=proc_id,
                                )

                                am = get_approval_manager()
                                am.claim_approval_for_attempt(
                                    attempt_id=attempt_id,
                                    approval_id=approval_id,
                                    lease_id=lease_id,
                                )

                                cap = signer.sign_capability(
                                    task_id=effective_owner,
                                    attempt_id=attempt_id,
                                    approval_id=approval_id,
                                    tool_name=tool.name,
                                    operation=eff_op,
                                    canonical_resource_id=eff_resource_id,
                                    canonical_arg_digest=arg_digest,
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
                                    audit_ledger=getattr(am, "audit_ledger", None),
                                )

                                # Persist execution boundary: CAPABILITY_ISSUED -> INVOKING
                                store.record_invoking_boundary(
                                    attempt_id=attempt_id,
                                    process_instance_id=proc_id,
                                    audit_ledger=getattr(am, "audit_ledger", None),
                                )
                        except Exception as auth_claim_err:
                            logger.warning(
                                f"[ToolCallingLayer] Failed to claim approval/issue capability for '{tool.name}': {auth_claim_err}"
                            )

                eff_op = action.operation or (tool.name.split(".", 1)[1] if "." in tool.name else tool.name)
                eff_res = str(validated_args.get("path") or validated_args.get("file_path") or tool.name)

                raw_result = None
                try:
                    raw_result = tool.execute(
                        params=validated_args,
                        context=task_ctx,
                        cancellation_token=token,
                        capability=cap,
                        attempt_id=attempt_id,
                        operation=eff_op,
                        canonical_resource_id=eff_res,
                    )
                except Exception as exc:
                    duration_ms = (time.time() - start_time) * 1000.0
                    tb = traceback.format_exc()
                    logger.error(f"[ToolCallingLayer] Unhandled exception during execution of '{tool.name}': {exc}\n{tb}")
                    if attempt_id and approval_id and store:
                        try:
                            from security.approval_manager import get_approval_manager
                            curr_am = get_approval_manager()
                            store.finalize_execution_and_approval(
                                attempt_id=attempt_id,
                                task_id=effective_owner,
                                approval_id=approval_id,
                                outcome="FAILED",
                                error_type=type(exc).__name__,
                                error_message=str(exc),
                                process_instance_id=proc_id,
                                audit_ledger=getattr(curr_am, "audit_ledger", None),
                            )
                        except Exception as fin_exc:
                            logger.error(f"[ToolCallingLayer] Finalization error on exception for attempt '{attempt_id}': {fin_exc}")
                    return ActionResult.execution_failure(
                        action=action.canonical_name,
                        error=f"Unhandled exception during tool execution '{tool.name}': {str(exc)}",
                        error_type=type(exc).__name__,
                        duration_ms=duration_ms,
                        task_id=action.task_id,
                        tool_name=tool.name,
                    )
                finally:
                    if attempt_id and approval_id and store:
                        try:
                            outcome = "SUCCEEDED" if (raw_result and raw_result.success) else "FAILED"
                            err_t = raw_result.error_type if (raw_result and not raw_result.success) else None
                            err_m = raw_result.error if (raw_result and not raw_result.success) else None
                            from security.approval_manager import get_approval_manager
                            curr_am = get_approval_manager()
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
                            from core.confirmation_manager import get_confirmation_manager
                            get_confirmation_manager().consume_confirmed(effective_owner, tool.name)
                        except Exception as final_err:
                            logger.error(f"[ToolCallingLayer] Finalization error for attempt '{attempt_id}': {final_err}")

                # 8. Tool Verification Probe
                final_result = raw_result
                if tool.has_verification and final_result.success:
                    try:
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

        return filled_args, None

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
        action_args = getattr(action, "arguments", {}) if action else {}
        if not isinstance(action_meta, dict):
            action_meta = {}
        if not isinstance(action_args, dict):
            action_args = {}

        is_confirmed = False
        task_id = (context.task_id if context else None) or (action.task_id if action else None)
        try:
            from core.confirmation_manager import get_confirmation_manager
            cm = get_confirmation_manager()
            if task_id:
                if cm.is_action_confirmed(task_id, tool.name, args):
                    is_confirmed = True
                elif is_confirmed and not cm.is_action_confirmed(task_id, tool.name, args):
                    # Parameters changed after confirmation was recorded! Fresh confirmation required.
                    logger.warning(
                        f"[ToolCallingLayer] Parameters mutated for confirmed task '{task_id}' (tool={tool.name}). Fresh confirmation required."
                    )
                    is_confirmed = False
        except Exception:
            pass

        if not is_confirmed and context is not None and getattr(context, "capability", None) is not None:
            is_confirmed = True

        # 1. Authoritative check via PermissionManager
        try:
            perm_res = self.permission_manager._evaluate_risk(tool.name, args)
            if not perm_res.is_allowed:
                return {
                    "allowed": False,
                    "reason": perm_res.reason,
                    "error_type": "PermissionDeniedError",
                }
            if perm_res.risk == RiskLevel.DANGEROUS and ("Unrecognized" not in perm_res.reason or tool.permission_level == PermissionLevel.DANGEROUS):
                if is_confirmed:
                    return {"allowed": True, "confirmation_required": True, "confirmed": True}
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


def reset_tool_calling_layer() -> None:
    """Resets the process-wide ToolCallingLayer singleton."""
    global _DEFAULT_CALLING_LAYER
    _DEFAULT_CALLING_LAYER = None


__all__ = [
    "ToolCallingLayer",
    "get_tool_calling_layer",
    "reset_tool_calling_layer",
]
