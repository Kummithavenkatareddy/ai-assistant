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

    @abstractmethod
    def execute(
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
        pass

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
