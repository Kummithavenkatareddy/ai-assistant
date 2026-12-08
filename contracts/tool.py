"""
Runtime-Neutral Tool Interface Contract for Sam V2.
contracts/tool.py

Defines the pure structural contract (`ToolContract` / `BaseToolContract`)
for executable tools without depending on security, capability signing, or
runtime enforcement modules. Concrete runtime enforcement lives in
`execution.tools.base.BaseTool`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, List, Optional, Tuple

from contracts.action_result import ActionResult, VerificationStatus
from contracts.protocols import CancellationTokenProtocol, TaskContextProtocol
from contracts.schemas import IdempotencyMode, PermissionLevel, RetryPolicy, ToolSchema


class ToolContract(ABC):
    """
    Runtime-neutral contract interface for all executable tools in Sam V2.

    Exposes schema, capability/operation identity, availability prerequisites,
    permission metadata, resource scope/lock declarations, timeout, retry,
    idempotency, side-effect, verification, and cancellation attributes alongside
    the abstract `execute` and optional `verify` contract methods.
    """

    def __init__(
        self,
        name: str,
        description: str,
        input_schema: ToolSchema,
        output_schema: Optional[ToolSchema] = None,
        permission_level: PermissionLevel = PermissionLevel.CONFIRMATION_REQUIRED,
        required_resources: Optional[List[str]] = None,
        timeout: float = 30.0,
        retry_policy: Optional[RetryPolicy] = None,
        idempotency_behavior: IdempotencyMode = IdempotencyMode.NON_IDEMPOTENT,
        has_verification: bool = False,
        supports_cancellation: bool = True,
        capability_domain: Optional[str] = None,
        operation_id: Optional[str] = None,
        side_effect_class: Optional[str] = None,
        prerequisites: Optional[List[str]] = None,
        availability_check: Optional[Callable[[], Tuple[bool, str]]] = None,
        resource_scope: Optional[str] = None,
        expected_observations: Optional[List[str]] = None,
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
        parts = str(name or "").split(".", 1)
        self.capability_domain = capability_domain or parts[0]
        self.operation_id = operation_id or (parts[1] if len(parts) > 1 else str(name or ""))
        perm_val = getattr(permission_level, "value", str(permission_level))
        self.side_effect_class = side_effect_class or (
            "read_only" if perm_val == "READ_ONLY"
            else ("privileged" if perm_val in ("CONFIRMATION_REQUIRED", "DANGEROUS", "ADMIN") else "local_write")
        )
        self.prerequisites = list(prerequisites or [])
        self.availability_check = availability_check
        self.resource_scope = resource_scope or (self.required_resources[0] if self.required_resources else "none")
        self.expected_observations = list(expected_observations or [])

    def is_available(self) -> Tuple[bool, str]:
        """Evaluates runtime availability cleanly (fail-closed on availability errors)."""
        if self.availability_check is None:
            return True, "available"
        try:
            res = self.availability_check()
            if isinstance(res, tuple) and len(res) >= 2:
                return bool(res[0]), str(res[1] or ("available" if res[0] else "unavailable"))
            ok = bool(res)
            return ok, "available" if ok else "unavailable"
        except Exception as err:
            return False, f"Availability check error: {err}"

    def to_catalogue_entry(self) -> Dict[str, Any]:
        """Exports compact canonical capability & schema descriptor for agent reasoning."""
        schema = getattr(self, "input_schema", None)
        params: List[str] = []
        param_schemas: Dict[str, Dict[str, Any]] = {}
        if schema and hasattr(schema, "parameters") and isinstance(schema.parameters, dict):
            params = list(schema.parameters.keys())
            for pn, pdef in schema.parameters.items():
                param_schemas[pn] = {
                    "type": getattr(pdef, "type", None) or getattr(pdef, "type_name", "string"),
                    "required": bool(getattr(pdef, "required", False)),
                    "enum_values": list(getattr(pdef, "enum_values", None) or []),
                    "default": getattr(pdef, "default", None),
                }
        perm_raw = getattr(self, "permission_level", PermissionLevel.SAFE_WRITE)
        idem_raw = getattr(self, "idempotency_behavior", IdempotencyMode.NON_IDEMPOTENT)
        avail_ok, avail_reason = self.is_available()
        return {
            "name": self.name,
            "capability_domain": self.capability_domain,
            "operation_id": self.operation_id,
            "description": self.description,
            "parameters": params,
            "parameter_schemas": param_schemas,
            "output_schema": self.output_schema.to_json_schema() if self.output_schema else None,
            "permission_level": getattr(perm_raw, "value", str(perm_raw)),
            "side_effect_class": self.side_effect_class,
            "idempotency_mode": getattr(idem_raw, "value", str(idem_raw)),
            "required_resources": list(self.required_resources),
            "resource_scope": self.resource_scope,
            "has_verification": bool(self.has_verification),
            "expected_observations": list(self.expected_observations),
            "supports_cancellation": bool(self.supports_cancellation),
            "timeout": float(self.timeout),
            "max_retries": int(getattr(self.retry_policy, "max_retries", 0) or 0),
            "prerequisites": list(self.prerequisites),
            "available": avail_ok,
            "availability_reason": avail_reason,
        }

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

    @abstractmethod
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
        """Execute or enforce-and-execute the tool contract and return ActionResult."""
        raise NotImplementedError(f"Tool {self.name} must implement execute()")

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[TaskContextProtocol] = None,
    ) -> ActionResult:
        """
        Optional verification hook to confirm external state modification occurred.
        Default implementation fails closed without claiming empirical verification;
        subclasses declaring empirical verification must override verify() and perform
        independent read-only checks.
        """
        result.verification_status = VerificationStatus.UNAVAILABLE
        result.verified = False
        return result


def check_tool_availability(tool: Any) -> Tuple[bool, str]:
    """
    Safely evaluates tool availability via ``tool.is_available()`` without breaking
    on unconfigured test doubles / mocks whose auto-generated methods do not return
    a ``(bool, str)`` pair.
    """
    checker = getattr(tool, "is_available", None)
    if not callable(checker):
        return True, "available"
    try:
        res = checker()
    except Exception as err:
        return False, f"Availability check error: {err}"
    if isinstance(res, tuple) and len(res) >= 2 and isinstance(res[0], bool):
        return bool(res[0]), str(res[1] or ("available" if res[0] else "unavailable"))
    if isinstance(res, bool):
        return res, "available" if res else "unavailable"
    return True, "available"


BaseToolContract = ToolContract

__all__ = ["ToolContract", "BaseToolContract", "check_tool_availability"]
