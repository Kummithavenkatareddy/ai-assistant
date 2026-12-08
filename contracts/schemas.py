"""
Schemas and metadata types for Sam V2 Tool Contracts.
Consolidated into contracts/ during Phase E2.
Preserves 100% backward compatibility with tools.contracts.schemas.
"""

from enum import Enum
from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional


class PermissionLevel(str, Enum):
    """Permission requirements for executing a tool."""
    READ_ONLY             = "READ_ONLY"             # e.g., query status, read file, list windows
    SAFE_WRITE            = "SAFE_WRITE"            # e.g., send normal chat message, focus app
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED" # e.g., delete file, send bulk message, run shell cmd
    DANGEROUS             = "DANGEROUS"             # e.g., format drive, execute destructive script
    ADMIN                 = "ADMIN"                 # System administrative actions


class IdempotencyMode(str, Enum):
    """Defines how tool invocations behave when retried with identical arguments."""
    IDEMPOTENT     = "IDEMPOTENT"     # Safe to replay repeatedly without state side-effects
    NON_IDEMPOTENT = "NON_IDEMPOTENT" # Replaying causes duplicate side-effects (e.g. sending payment/email)
    SAFE_RETRY     = "SAFE_RETRY"     # Tool internal logic handles idempotency via idempotency_key


@dataclass
class RetryPolicy:
    """Policy governing automated retries for transient tool execution failures."""
    max_retries: int = 0
    backoff_factor: float = 1.5
    initial_delay_seconds: float = 0.5
    max_delay_seconds: float = 5.0
    retryable_error_types: List[str] = field(default_factory=lambda: ["TimeoutError", "NetworkError", "ResourceBusyError"])

    def should_retry(self, result: Any) -> bool:
        """Returns True if the result represents a retriable failure."""
        success = getattr(result, "success", True)
        error = getattr(result, "error", None)
        return not success and error not in ("blocked", "permission_denied")


@dataclass
class ToolParameter:
    """Definition of a single parameter in a tool schema."""
    name: str
    type_name: str
    description: str = ""
    required: bool = True
    default: Any = None
    enum_values: Optional[List[Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "type": self.type_name,
            "description": self.description,
            "required": self.required,
        }
        if self.default is not None:
            d["default"] = self.default
        if self.enum_values is not None:
            d["enum"] = self.enum_values
        return d


@dataclass
class ToolSchema:
    """
    Structured schema descriptor for a tool, used by LLM function calling and permission validation.
    """
    name: str
    description: str
    parameters: Dict[str, ToolParameter] = field(default_factory=dict)
    returns: Optional[Dict[str, Any]] = None

    def to_json_schema(self) -> Dict[str, Any]:
        """Convert to OpenAI / OpenAI-compatible function definition format."""
        properties = {}
        required = []
        for param_name, param in self.parameters.items():
            properties[param_name] = param.to_dict()
            if param.required:
                required.append(param_name)

        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                }
            }
        }


__all__ = [
    "PermissionLevel",
    "IdempotencyMode",
    "RetryPolicy",
    "ToolParameter",
    "ToolSchema",
]
