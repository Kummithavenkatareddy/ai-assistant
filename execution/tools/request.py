"""
ToolCallRequest data model for Sam V2 Tool Calling Layer.
Migrated to execution/tools/request.py during Phase E7.
"""

from dataclasses import dataclass, field
import uuid
import time
from typing import Dict, Any, Optional
from core.cancellation.token import CancellationToken
from contracts.execution_identity import ExecutionIdentity, generate_correlation_id, generate_idempotency_key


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

__all__ = ["ToolCallRequest", "ExecutionRequest"]
