"""
Concrete Runtime BaseTool for Sam V2 Execution Layer.
execution/tools/base.py

Implements the authoritative runtime template method enforcing caller
confirmation-flag rejection, ExecutionCapability verification, argument
digest binding, single-use reservation/consumption, and `_do_execute()` dispatch
on top of the neutral `contracts.tool.ToolContract`.
"""

from __future__ import annotations

import inspect
from typing import Any, Dict, Optional

from contracts.action_result import ActionResult
from contracts.protocols import CancellationTokenProtocol, TaskContextProtocol
from contracts.tool import ToolContract, check_tool_availability
from security.approval_manager import (
    SecurityViolationError,
    canonicalize_arguments,
    compute_payload_sha256,
)
from security.capability import (
    MissingExecutionCapabilityError,
    get_capability_signer,
)


_FORBIDDEN_CALLER_FLAGS = frozenset({
    "confirmed",
    "_confirmed",
    "bypass_approval",
    "approved",
    "is_confirmed",
    "is_approved",
    "bypass_permission",
    "skip_confirmation",
    "trusted_override",
    "force_safe",
    "tool_verified",
    "tool_reported_verified",
    "assume_verified",
    "force_verified",
    "trust_execution",
    "skip_verification",
    "bypass_verification",
})


def _find_forbidden_caller_flag(value: Any, prefix: str = "", depth: int = 0) -> Optional[str]:
    """Recursively scans caller parameters for forbidden privilege/verification flags."""
    if depth > 8:
        raise SecurityViolationError(
            f"Security violation: Nested parameter structure at '{prefix or 'root'}' exceeds maximum validation depth (8)."
        )
    if isinstance(value, dict):
        for k, v in value.items():
            key_str = str(k).strip()
            key_lower = key_str.lower()
            full_key = f"{prefix}.{key_str}" if prefix else key_str
            if key_lower in _FORBIDDEN_CALLER_FLAGS:
                return full_key
            nested = _find_forbidden_caller_flag(v, prefix=full_key, depth=depth + 1)
            if nested is not None:
                return nested
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            nested = _find_forbidden_caller_flag(item, prefix=f"{prefix}[{idx}]", depth=depth + 1)
            if nested is not None:
                return nested
    return None


class BaseTool(ToolContract):
    """
    Canonical runtime base class for all executable tools in Sam V2.

    Inherits pure metadata and contract attributes from ToolContract and enforces
    the authoritative template method pattern for capability-gated execution.
    """

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if "execute" in cls.__dict__ and "_do_execute" in cls.__dict__:
            raise TypeError(
                f"{cls.__name__} cannot override both execute() and _do_execute(); implement _do_execute() only."
            )
        # Relocate direct execute overrides to _do_execute so template method gate cannot be bypassed
        if "execute" in cls.__dict__ and "_do_execute" not in cls.__dict__:
            cls._do_execute = cls.__dict__["execute"]
            delattr(cls, "execute")

    def prepare_for_authorization(
        self,
        params: Dict[str, Any],
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> tuple[Dict[str, Any], Optional[ActionResult]]:
        """
        Optional domain-neutral hook run BEFORE permission evaluation and approval creation
        so tools can perform read-only target resolution / composition prior to binding.
        """
        return params, None

    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[TaskContextProtocol] = None,
        cancellation_token: Optional[CancellationTokenProtocol] = None,
        capability: Optional[Any] = None,
        attempt_id: Optional[str] = None,
        operation: Optional[str] = None,
        canonical_resource_id: Optional[str] = None,
        **kwargs: Any,
    ) -> ActionResult:
        """
        Authoritative template method enforcing capability validation for sensitive tools.
        Delegates execution to _do_execute().
        """
        # 1. Reject untrusted caller-supplied confirmation/verification flags recursively (fail closed)
        if isinstance(params, dict):
            forbidden_flag = _find_forbidden_caller_flag(params)
            if forbidden_flag is not None:
                raise SecurityViolationError(
                    f"Security violation: Untrusted caller confirmation flag '{forbidden_flag}' supplied to tool '{self.name}'."
                )

        # 1.5 Check capability availability prerequisite before sensitive checks/execution
        avail_ok, avail_reason = check_tool_availability(self)
        if not avail_ok:
            res = ActionResult.execution_failure(
                action=self.name,
                error=f"Tool '{self.name}' is currently unavailable: {avail_reason}",
                error_type="CapabilityUnavailableError",
                tool_name=self.name,
            )
            res.error_code = "CAPABILITY_UNAVAILABLE"
            return res

        # 2. Inspect subclass _do_execute signature for optional runtime parameters
        sig = inspect.signature(self._do_execute)
        subclass_handles_capability = "capability" in sig.parameters

        sensitive = self.is_sensitive(params)
        if sensitive:
            if capability is None:
                if context is not None:
                    if hasattr(context, "capability"):
                        capability = context.capability
                    elif isinstance(context, dict):
                        capability = context.get("capability") or context.get("_capability")
                if capability is None and isinstance(params, dict):
                    capability = params.get("_capability") or params.get("capability")

            if capability is None:
                raise MissingExecutionCapabilityError(
                    f"Operation '{self.name}' requires trusted authorization capability. Direct invocation or caller bypass rejected."
                )

            signer = getattr(self, "signer", None)
            if signer is None and context is not None:
                signer = (
                    context.get("capability_signer")
                    if isinstance(context, dict)
                    else getattr(context, "capability_signer", None)
                )
            if signer is None:
                signer = get_capability_signer()

            clean_params = {k: v for k, v in params.items() if k not in ("_capability", "capability", "attempt_id")}
            canonical_args = canonicalize_arguments(clean_params)
            arg_digest = compute_payload_sha256(canonical_args)

            default_sub_op = None
            if subclass_handles_capability:
                op_param = sig.parameters.get("operation")
                if op_param is not None and op_param.default is not inspect.Parameter.empty:
                    default_sub_op = op_param.default

            eff_attempt_id = attempt_id or capability.attempt_id
            eff_operation = (
                operation
                or params.get("operation")
                or default_sub_op
                or (self.name.split(".", 1)[1] if "." in self.name else self.name)
            )
            eff_resource_id = canonical_resource_id or capability.canonical_resource_id

            signer.verify_capability(
                capability=capability,
                attempt_id=eff_attempt_id,
                tool_name=self.name,
                operation=eff_operation,
                canonical_resource_id=eff_resource_id,
                canonical_arg_digest=arg_digest,
                consume=(not subclass_handles_capability),
                reserve=subclass_handles_capability,
            )

        # 3. Safe or verified execution
        call_kwargs: Dict[str, Any] = {}
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        candidate_kwargs: Dict[str, Any] = {
            "context": context,
            "cancellation_token": cancellation_token,
        }
        if capability is not None or subclass_handles_capability:
            candidate_kwargs["capability"] = capability
        if attempt_id is not None:
            candidate_kwargs["attempt_id"] = attempt_id
        if operation is not None:
            candidate_kwargs["operation"] = operation
        if canonical_resource_id is not None:
            candidate_kwargs["canonical_resource_id"] = canonical_resource_id
        candidate_kwargs.update(kwargs)

        for k, v in candidate_kwargs.items():
            if has_varkw or k in sig.parameters:
                call_kwargs[k] = v

        # 4. Deterministic safety dispatch gate (emergency stop / physical user takeover)
        try:
            safety_ctrl = None
            if context is not None:
                safety_ctrl = (
                    context.get("safety_controller")
                    if isinstance(context, dict)
                    else getattr(context, "safety_controller", None)
                )
            if safety_ctrl is None:
                from security.safety_controller import get_safety_controller
                safety_ctrl = get_safety_controller()
            grp = str(getattr(self, "tool_group", "") or "").lower()
            tname = str(getattr(self, "name", "") or "").lower()
            res_ids = [str(r).lower() for r in (getattr(self, "required_resources", None) or ())]
            is_native_gui = grp == "desktop" or tname.startswith(("desktop.", "mouse", "keyboard", "send_input"))
            is_fg_gui = (
                is_native_gui
                or grp in ("browser", "spotify", "whatsapp", "vscode")
                or any(r.startswith(("desktop", "browser", "window", "ui", "foreground", "spotify", "whatsapp")) for r in res_ids)
            )
            task_ref = (
                context.get("task_id", "")
                if isinstance(context, dict)
                else str(getattr(context, "task_id", "") or "")
            )
            lease_ref = (
                context.get("safety_lease_id", "")
                if isinstance(context, dict)
                else str(getattr(context, "safety_lease_id", "") or "")
            )
            exp_gen_raw = (
                context.get("expected_safety_generation")
                if isinstance(context, dict)
                else (
                    getattr(context, "expected_safety_generation", None)
                    or (
                        context.metadata.get("expected_safety_generation")
                        if isinstance(getattr(context, "metadata", None), dict)
                        else None
                    )
                )
            )
            exp_gen = int(exp_gen_raw) if exp_gen_raw is not None else None
            auth = safety_ctrl.authorize_dispatch(
                task_id=task_ref,
                is_foreground_gui=is_fg_gui,
                is_native_gui=is_native_gui,
                lease_id=lease_ref,
                expected_safety_generation=exp_gen,
            )
            if not auth.allowed:
                res = ActionResult.execution_failure(
                    action=self.name,
                    error=auth.reason or "Execution blocked by safety controller",
                    error_type="SafetyStoppedError" if auth.is_emergency_stop else "UserTakeoverError",
                    tool_name=self.name,
                )
                res.error_code = auth.error_code or "SAFETY_BLOCKED"
                res["retryable"] = False
                res["safety_state"] = auth.state.value
                res["safety_generation"] = auth.safety_generation
                return res
        except ImportError:
            pass

        try:
            return self._do_execute(params, **call_kwargs)
        finally:
            if sensitive and capability is not None:
                signer = getattr(self, "signer", None)
                if signer is None:
                    signer = get_capability_signer()
                if hasattr(signer, "consume_capability"):
                    signer.consume_capability(capability.capability_id)
                else:
                    with signer._lock:
                        signer._consumed_capability_ids.add(capability.capability_id)

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
    ) -> ActionResult:
        """
        Execute the tool action given validated input parameters.
        Must check cancellation_token periodically during long-running tasks.
        Must return a structured ActionResult.
        """
        raise NotImplementedError(f"Tool {self.name} must implement _do_execute()")


__all__ = ["BaseTool"]
