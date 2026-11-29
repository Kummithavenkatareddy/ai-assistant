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
from typing import Any, Dict, List, Optional

from contracts.action_result import ActionResult, VerificationStatus
from contracts.protocols import CancellationTokenProtocol, TaskContextProtocol
from contracts.schemas import IdempotencyMode, PermissionLevel, RetryPolicy, ToolSchema


class ToolContract(ABC):
    """
    Runtime-neutral contract interface for all executable tools in Sam V2.

    Exposes schema, permission metadata, resource lock declarations, timeout,
    retry, idempotency, verification, and cancellation attributes alongside
    the abstract `execute` and optional `verify` contract methods.
    """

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


BaseToolContract = ToolContract

__all__ = ["ToolContract", "BaseToolContract"]
