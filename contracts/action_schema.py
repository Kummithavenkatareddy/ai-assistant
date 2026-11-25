"""
Structured Action Schema and Validation Contracts for Sam V2.
contracts/action_schema.py

Phase 7: Hardened Tool Calling and Execution.
Defines strict structured action schemas, risk classifications,
and authoritative exception taxonomy for execution boundary protection.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Dict, Any, Optional, Union, List, TYPE_CHECKING

from contracts.execution_identity import (
    ExecutionIdentity,
    generate_correlation_id,
    generate_idempotency_key,
)

if TYPE_CHECKING:
    from core.cancellation.token import CancellationToken


class ActionRiskLevel(str, Enum):
    """Authoritative risk tier for structured actions."""
    SAFE = "SAFE"
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"
    DANGEROUS = "DANGEROUS"


# Canonical UI/input operations that require exclusive desktop focus
DESKTOP_INPUT_OPERATIONS: frozenset[str] = frozenset({
    "click",
    "click_element",
    "double_click",
    "right_click",
    "type",
    "type_text",
    "input_text",
    "fill",
    "press_key",
    "key_down",
    "key_up",
    "shortcut",
    "mouse_move",
    "mouse_drag",
    "scroll",
    "open_app",
    "launch_app",
    "focus_window",
})


@dataclass
class StructuredAction:
    """
    Authoritative structured action specification for hardened execution.
    The LLM must never directly invoke Python/system functionality.
    Every agent action must explicitly declare:
    - tool: Registered tool name or domain (e.g., 'spotify', 'browser', 'desktop', 'terminal', 'whatsapp')
    - operation: Operation name within the tool (e.g., 'search', 'play', 'click', 'open', 'execute')
    - arguments: Strongly-typed or dictionary payload for the operation
    - task_id: Authoritative identifier of the owning task
    - expected_state: Explicit assertion/expectation of post-execution state
    - risk_level: Risk classification (SAFE, CONFIRMATION_REQUIRED, DANGEROUS)
    - observation_ref: Grounded observation/version identifier that this action was planned against
    """
    tool: str
    operation: str
    arguments: Dict[str, Any] = field(default_factory=dict)
    task_id: str = ""
    expected_state: Union[str, Dict[str, Any]] = ""
    risk_level: str = "SAFE"
    observation_ref: Optional[str] = None
    requires_desktop_focus: bool = False

    # Execution telemetry
    action_id: str = field(default_factory=lambda: f"act_{uuid.uuid4().hex[:8]}")
    created_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        # Normalize tool and operation
        if self.tool:
            self.tool = self.tool.strip().lower()
        if self.operation:
            self.operation = self.operation.strip().lower()

        # Handle compound notation (e.g., tool="spotify.search", operation="")
        if "." in self.tool and not self.operation:
            parts = self.tool.split(".", 1)
            self.tool = parts[0]
            self.operation = parts[1]

        # Auto-detect desktop focus requirement if operation is an interactive input
        if not self.requires_desktop_focus:
            if self.operation in DESKTOP_INPUT_OPERATIONS or self.tool in ("desktop", "mouse", "keyboard"):
                self.requires_desktop_focus = True

    @property
    def canonical_name(self) -> str:
        """Returns the qualified tool name (e.g. 'spotify.search')."""
        if self.tool and self.operation:
            return f"{self.tool}.{self.operation}"
        return self.tool or self.operation or ""

    def to_dict(self) -> Dict[str, Any]:
        """Serializes the structured action to a dictionary."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "StructuredAction":
        """Deserializes a dictionary into a StructuredAction instance."""
        return cls(
            tool=data.get("tool", ""),
            operation=data.get("operation", ""),
            arguments=dict(data.get("arguments", {})),
            task_id=data.get("task_id", ""),
            expected_state=data.get("expected_state", ""),
            risk_level=data.get("risk_level", "SAFE"),
            observation_ref=data.get("observation_ref"),
            requires_desktop_focus=bool(data.get("requires_desktop_focus", False)),
            action_id=data.get("action_id", f"act_{uuid.uuid4().hex[:8]}"),
            created_at=data.get("created_at", time.time()),
        )


# ============================================================================
# Authoritative Action Execution Exception Hierarchy
# ============================================================================

class ActionExecutionError(Exception):
    """Base exception for all action execution and validation errors."""
    def __init__(self, message: str, error_code: str = "ACTION_EXECUTION_ERROR", details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.message = message
        self.error_code = error_code
        self.details = details or {}


class UnknownToolError(ActionExecutionError):
    """Raised when an action specifies an unknown or unregistered tool."""
    def __init__(self, tool_name: str, message: Optional[str] = None):
        msg = message or f"Unknown tool '{tool_name}' is not registered in ToolRegistry."
        super().__init__(msg, error_code="UNKNOWN_TOOL", details={"tool": tool_name})


class UnknownOperationError(ActionExecutionError):
    """Raised when an action specifies an operation not supported by the tool."""
    def __init__(self, tool_name: str, operation: str, supported: Optional[List[str]] = None):
        supp_str = f" Supported operations: {sorted(supported)}" if supported else ""
        msg = f"Unknown operation '{operation}' for tool '{tool_name}'.{supp_str}"
        super().__init__(
            msg,
            error_code="UNKNOWN_OPERATION",
            details={"tool": tool_name, "operation": operation, "supported": supported or []},
        )


class MalformedArgumentsError(ActionExecutionError):
    """Raised when arguments fail schema validation (missing required, wrong types)."""
    def __init__(self, tool_name: str, operation: str, reason: str, parameters: Optional[Dict[str, Any]] = None):
        msg = f"Malformed arguments for '{tool_name}.{operation}': {reason}"
        super().__init__(
            msg,
            error_code="MALFORMED_ARGUMENTS",
            details={"tool": tool_name, "operation": operation, "reason": reason, "parameters": parameters or {}},
        )


class StaleObservationError(ActionExecutionError):
    """Raised when an action's observation reference does not match the active grounded observation."""
    def __init__(self, action_obs_ref: str, active_obs_ref: str):
        msg = (
            f"Stale observation reference: Action references '{action_obs_ref}', "
            f"but current grounded observation is '{active_obs_ref}'. Action must be replanned."
        )
        super().__init__(
            msg,
            error_code="STALE_OBSERVATION",
            details={"action_observation_ref": action_obs_ref, "active_observation_ref": active_obs_ref},
        )


class TaskMismatchError(ActionExecutionError):
    """Raised when an action specifies a task_id that does not match the active executing task."""
    def __init__(self, action_task_id: str, active_task_id: str):
        msg = (
            f"Task mismatch: Action targets task_id '{action_task_id}', "
            f"but active harness task is '{active_task_id}'. Cross-task actions are forbidden."
        )
        super().__init__(
            msg,
            error_code="TASK_MISMATCH",
            details={"action_task_id": action_task_id, "active_task_id": active_task_id},
        )


class PermissionDeniedError(ActionExecutionError):
    """Raised when an action violates security permissions or requires ungranted confirmation."""
    def __init__(self, tool_name: str, operation: str, reason: str, risk_level: str = "DANGEROUS"):
        msg = f"Permission denied for '{tool_name}.{operation}': {reason} (risk: {risk_level})"
        super().__init__(
            msg,
            error_code="PERMISSION_DENIED",
            details={"tool": tool_name, "operation": operation, "reason": reason, "risk_level": risk_level},
        )


class ResourceLockTimeoutError(ActionExecutionError):
    """Raised when an action fails to acquire required exclusive resource locks within deadline."""
    def __init__(self, resources: List[str], task_id: str, timeout: float):
        msg = f"Failed to acquire exclusive resource lock(s) {resources} for task '{task_id}' within {timeout}s."
        super().__init__(
            msg,
            error_code="RESOURCE_LOCK_TIMEOUT",
            details={"resources": resources, "task_id": task_id, "timeout": timeout},
        )


@dataclass
class ToolCallRequest:
    """
    Serializable, strongly-typed tool call request payload.
    Encapsulates all metadata required by the ToolCallingLayer for validation,
    permission evaluation, and deterministic execution.
    """
    call_id: str = field(default_factory=lambda: f"call_{uuid.uuid4().hex[:8]}")
    tool_name: str = ""
    arguments: Dict[str, Any] = field(default_factory=dict)
    request_id: Optional[str] = None
    task_id: Optional[str] = None
    session_id: str = "default_session"
    turn_id: Optional[str] = None
    idempotency_key: Optional[str] = None
    timeout: Optional[float] = None
    cancellation_token: Optional[CancellationToken] = None
    requested_by: str = "Agent"
    correlation_id: str = field(default_factory=generate_correlation_id)
    created_at: float = field(default_factory=time.time)
    is_shadow: bool = False
    execution_identity: Optional[ExecutionIdentity] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if self.execution_identity:
            if not self.request_id:
                self.request_id = self.execution_identity.request_id
            if not self.task_id:
                self.task_id = self.execution_identity.task_id
            if self.session_id == "default_session" and self.execution_identity.session_id:
                self.session_id = self.execution_identity.session_id
            if not self.turn_id:
                self.turn_id = self.execution_identity.turn_id
            if not self.idempotency_key:
                self.idempotency_key = self.execution_identity.idempotency_key
            if not self.correlation_id or self.correlation_id.startswith("corr_"):
                if self.execution_identity.correlation_id:
                    self.correlation_id = self.execution_identity.correlation_id

        if not self.idempotency_key and self.tool_name:
            self.idempotency_key = generate_idempotency_key(
                task_or_tool_id=self.task_id or self.tool_name,
                tool_or_params=self.arguments,
            )

    def to_dict(self) -> Dict[str, Any]:
        """Serializes request to a JSON-compatible dictionary."""
        return {
            "call_id": self.call_id,
            "tool_name": self.tool_name,
            "arguments": dict(self.arguments),
            "request_id": self.request_id,
            "task_id": self.task_id,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "idempotency_key": self.idempotency_key,
            "timeout": self.timeout,
            "requested_by": self.requested_by,
            "correlation_id": self.correlation_id,
            "created_at": self.created_at,
            "is_shadow": self.is_shadow,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ToolCallRequest":
        """Deserializes request from a dictionary."""
        return cls(
            call_id=data.get("call_id", f"call_{uuid.uuid4().hex[:8]}"),
            tool_name=data.get("tool_name", ""),
            arguments=data.get("arguments", {}),
            request_id=data.get("request_id"),
            task_id=data.get("task_id"),
            session_id=data.get("session_id", "default_session"),
            turn_id=data.get("turn_id"),
            idempotency_key=data.get("idempotency_key"),
            timeout=data.get("timeout"),
            requested_by=data.get("requested_by", "Agent"),
            correlation_id=data.get("correlation_id", generate_correlation_id()),
            created_at=data.get("created_at", time.time()),
            is_shadow=data.get("is_shadow", False),
        )


ExecutionRequest = ToolCallRequest


__all__ = [
    "ActionRiskLevel",
    "DESKTOP_INPUT_OPERATIONS",
    "StructuredAction",
    "ToolCallRequest",
    "ExecutionRequest",
    "ActionExecutionError",
    "UnknownToolError",
    "UnknownOperationError",
    "MalformedArgumentsError",
    "StaleObservationError",
    "TaskMismatchError",
    "PermissionDeniedError",
    "ResourceLockTimeoutError",
]
