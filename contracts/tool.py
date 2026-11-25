"""
Base Tool Contract for Sam V2.
Consolidated into contracts/ during Phase E2.
Preserves 100% backward compatibility with tools.contracts.tool.
"""

from __future__ import annotations
from abc import ABC, abstractmethod
from typing import Dict, Any, List, Optional, TYPE_CHECKING

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from contracts.schemas import ToolSchema, PermissionLevel, IdempotencyMode, RetryPolicy

if TYPE_CHECKING:
    from core.cancellation.token import CancellationToken
    from core.session.context import TaskContext


class BaseTool(ABC):
    """
    Canonical interface for all executable tools in Sam V2.
    
    Exposes complete metadata for deterministic scheduling, static permission evaluation,
    resource lock reservation, verification, and cooperative cancellation.
    Enforces the authoritative template method pattern for capability-gated execution.
    """

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        # Relocate direct execute overrides to _do_execute so template method gate cannot be bypassed
        if "execute" in cls.__dict__ and "_do_execute" not in cls.__dict__:
            cls._do_execute = cls.__dict__["execute"]
            delattr(cls, "execute")

    def __init__(
        self,
        name: str,
        description: str,
        input_schema: ToolSchema,
        output_schema: Optional[ToolSchema] = None,
        permission_level: PermissionLevel = PermissionLevel.SAFE_WRITE,
        required_resources: Optional[List[str]] = None,
        timeout: float = 30.0,
        retry_policy: Optional[RetryPolicy] = None,
        idempotency_behavior: IdempotencyMode = IdempotencyMode.NON_IDEMPOTENT,
        has_verification: bool = False,
        supports_cancellation: bool = True,
    ) -> None:
        self.name = name
        self.description = description
        self.input_schema = input_schema
        self.output_schema = output_schema
        self.permission_level = permission_level
        self.required_resources = sorted(required_resources or [])
        self.timeout = timeout
        self.retry_policy = retry_policy or RetryPolicy()
        self.idempotency_behavior = idempotency_behavior
        self.has_verification = has_verification
        self.supports_cancellation = supports_cancellation

    def is_sensitive(self, params: Optional[Dict[str, Any]] = None) -> bool:
        """Determines whether this tool requires trusted authorization for execution."""
        perm = getattr(self, "permission_level", PermissionLevel.SAFE_WRITE)
        if perm in (
            PermissionLevel.CONFIRMATION_REQUIRED,
            PermissionLevel.DANGEROUS,
            PermissionLevel.ADMIN,
        ) or perm in ("CONFIRMATION_REQUIRED", "DANGEROUS", "ADMIN"):
            return True
        if params is not None:
            dyn_risk = self.evaluate_dynamic_risk(params)
            if dyn_risk in (
                PermissionLevel.CONFIRMATION_REQUIRED,
                PermissionLevel.DANGEROUS,
                PermissionLevel.ADMIN,
                "CONFIRMATION_REQUIRED",
                "DANGEROUS",
                "ADMIN",
            ):
                return True
        return False

    def evaluate_dynamic_risk(self, params: Dict[str, Any]) -> Any:
        """Subclasses can override to evaluate dynamic risk based on input parameters."""
        return getattr(self, "permission_level", PermissionLevel.SAFE_WRITE)

    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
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
        # 1. Reject untrusted caller-supplied confirmation flags (fail closed)
        if "confirmed" in params or "_confirmed" in params:
            from security.approval_manager import SecurityViolationError
            raise SecurityViolationError(
                f"Security violation: Untrusted caller confirmation flag supplied to tool '{self.name}'."
            )

        # 2. Check if sensitive
        import inspect
        sig = inspect.signature(self._do_execute)
        subclass_handles_capability = "capability" in sig.parameters

        if self.is_sensitive(params):
            if capability is None:
                if context is not None:
                    if hasattr(context, "capability"):
                        capability = context.capability
                    elif isinstance(context, dict):
                        capability = context.get("capability") or context.get("_capability")
                if capability is None and isinstance(params, dict):
                    capability = params.get("_capability") or params.get("capability")

            if capability is None:
                from security.capability import MissingExecutionCapabilityError
                raise MissingExecutionCapabilityError(
                    f"Operation '{self.name}' requires trusted authorization capability. Direct invocation or caller bypass rejected."
                )

            signer = getattr(self, "signer", None)
            if signer is None:
                from security.capability import get_capability_signer
                signer = get_capability_signer()

            from security.approval_manager import canonicalize_arguments, compute_payload_sha256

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
        call_kwargs = {}
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        candidate_kwargs = {"context": context, "cancellation_token": cancellation_token}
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
        try:
            return self._do_execute(params, **call_kwargs)
        finally:
            if self.is_sensitive(params) and capability is not None:
                signer = getattr(self, "signer", None)
                if signer is None:
                    from security.capability import get_capability_signer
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


    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[Any] = None,
    ) -> ActionResult:
        """
        Optional verification probe to confirm external state modification occurred.
        Default implementation returns verification unavailable without failing execution.
        """
        if not self.has_verification:
            result.verification_status = VerificationStatus.UNAVAILABLE
            return result
        
        # Override in tools supporting active verification
        result.verification_status = VerificationStatus.VERIFIED
        result.verified = True
        return result


__all__ = ["BaseTool"]
