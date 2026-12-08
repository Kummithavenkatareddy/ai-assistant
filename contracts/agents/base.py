"""
Shared Agent Message Envelope and Protocol Foundations for Sam V2 Multi-Agent Architecture.
contracts/agents/base.py

Enforces:
1. Versioned, strongly-typed envelope for all inter-agent communication.
2. Strict UTC ISO 8601 timestamps and canonical identifier formats.
3. Deterministic serialization and deserialization with unknown field rejection.
4. Total exclusion of private credentials, capability tokens, and internal prompts.
5. Invariant: Agent messages are proposals and observations; never direct execution authorizations.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Optional, Set, Union
from pydantic import BaseModel, Field, field_validator, model_validator


# Canonical supported contract versions
SUPPORTED_CONTRACT_VERSIONS: Set[str] = {"1.0.0"}
DEFAULT_CONTRACT_VERSION: str = "1.0.0"

# Sensitive field keys forbidden in envelopes to prevent credential or token leakage
FORBIDDEN_SENSITIVE_KEYS: Set[str] = {
    "api_key",
    "apikey",
    "token",
    "capability_token",
    "capability_signature",
    "secret",
    "password",
    "private_key",
    "auth_header",
    "authorization",
}


class UnsupportedContractVersionError(ValueError):
    """Raised when an incoming message envelope specifies an unsupported contract version."""
    def __init__(self, version: str):
        super().__init__(
            f"Unsupported contract version: '{version}'. "
            f"Supported versions: {sorted(list(SUPPORTED_CONTRACT_VERSIONS))}"
        )
        self.version = version


class SensitivePayloadError(ValueError):
    """Raised when an envelope payload contains forbidden security tokens or secrets."""
    def __init__(self, key: str):
        super().__init__(
            f"Security violation: Envelope contains sensitive key '{key}'. "
            "Capability tokens, secrets, and private credentials must never traverse agent envelopes."
        )
        self.key = key


class AgentRole(str, Enum):
    """Authoritative agent and control-plane roles in SAM."""
    MAIN_AGENT = "MAIN_AGENT"
    PLANNER_AGENT = "PLANNER_AGENT"
    EXECUTOR_AGENT = "EXECUTOR_AGENT"
    VERIFIER_AGENT = "VERIFIER_AGENT"
    ORCHESTRATOR = "ORCHESTRATOR"
    SYSTEM = "SYSTEM"
    USER = "USER"


def utc_now_iso() -> str:
    """Returns current timestamp formatted as strict timezone-aware UTC ISO 8601 string."""
    return datetime.now(timezone.utc).isoformat()


def is_valid_utc_iso(ts: str) -> bool:
    """Validates that a string is a valid ISO 8601 UTC timestamp."""
    if not isinstance(ts, str) or not ts.strip():
        return False
    try:
        dt = datetime.fromisoformat(ts)
        # Must be timezone-aware and UTC offset 0
        if dt.tzinfo is None:
            return False
        return dt.utcoffset().total_seconds() == 0
    except (ValueError, TypeError):
        return False


def _scan_for_sensitive_keys(data: Any) -> None:
    """Recursively checks dictionaries and lists for forbidden sensitive credential keys."""
    if isinstance(data, dict):
        for k, v in data.items():
            if str(k).lower().strip() in FORBIDDEN_SENSITIVE_KEYS:
                raise SensitivePayloadError(str(k))
            _scan_for_sensitive_keys(v)
    elif isinstance(data, list):
        for item in data:
            _scan_for_sensitive_keys(item)


class AgentMessageEnvelope(BaseModel):
    """
    Standard versioned envelope for all agent-to-agent and agent-to-orchestrator communication.
    
    Invariants:
    - Must specify a supported contract_version (default '1.0.0').
    - Stable identifiers for message, correlation, conversation, and session tracking.
    - Strict timezone-aware UTC timestamps.
    - Zero tolerance for credentials, capability tokens, or private secrets in payload.
    - Extra fields are strictly forbidden to prevent untrusted state injection.
    """
    contract_version: str = Field(default=DEFAULT_CONTRACT_VERSION, description="Semantic version of the message contract")
    message_id: str = Field(default_factory=lambda: f"msg_{uuid.uuid4().hex[:12]}", description="Globally unique message ID")
    correlation_id: str = Field(..., description="Distributed tracing / request correlation ID")
    conversation_id: str = Field(..., description="High-level conversation thread identifier")
    session_id: str = Field(..., description="Runtime interaction session identifier")
    task_id: Optional[str] = Field(default=None, description="Active task identifier if message relates to a task")
    step_id: Optional[str] = Field(default=None, description="Step / node identifier within a planned task")
    attempt_id: Optional[str] = Field(default=None, description="Execution attempt identifier if executing or verifying")
    sender: str = Field(..., description="Sender role or component identifier")
    recipient: str = Field(..., description="Recipient role or component identifier")
    message_type: str = Field(..., description="Explicit message classification type")
    created_at_utc: str = Field(default_factory=utc_now_iso, description="Timezone-aware UTC timestamp in ISO 8601")
    payload: Dict[str, Any] = Field(default_factory=dict, description="Typed payload dictionary")

    model_config = {
        "extra": "forbid",  # Reject unknown fields to prevent untrusted data injection
        "frozen": False,
        "populate_by_name": True,
    }

    @field_validator("contract_version")
    @classmethod
    def validate_version(cls, v: str) -> str:
        if v not in SUPPORTED_CONTRACT_VERSIONS:
            raise UnsupportedContractVersionError(v)
        return v

    @field_validator("message_id", "correlation_id", "conversation_id", "session_id")
    @classmethod
    def validate_required_ids(cls, v: str, info) -> str:
        if not v or not isinstance(v, str) or not v.strip():
            raise ValueError(f"Field '{info.field_name}' must be a non-empty string.")
        return v.strip()

    @field_validator("created_at_utc")
    @classmethod
    def validate_timestamp(cls, v: str) -> str:
        if not is_valid_utc_iso(v):
            raise ValueError(
                f"Field 'created_at_utc' must be a valid timezone-aware UTC ISO 8601 string. Got: '{v}'"
            )
        return v

    @field_validator("sender", "recipient", "message_type")
    @classmethod
    def validate_non_empty(cls, v: str, info) -> str:
        if not v or not isinstance(v, str) or not v.strip():
            raise ValueError(f"Field '{info.field_name}' cannot be empty.")
        return v.strip()

    @field_validator("payload")
    @classmethod
    def validate_payload_safety(cls, v: Dict[str, Any]) -> Dict[str, Any]:
        _scan_for_sensitive_keys(v)
        return v

    def to_dict(self) -> Dict[str, Any]:
        """Deterministic dictionary serialization."""
        return self.model_dump(mode="json", exclude_none=False)

    def to_json(self) -> str:
        """Deterministic JSON string serialization with sorted keys."""
        return json.dumps(self.to_dict(), sort_keys=True)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> AgentMessageEnvelope:
        """Constructs envelope from dictionary with strict validation."""
        if not isinstance(data, dict):
            raise TypeError(f"Expected dict for AgentMessageEnvelope, got {type(data).__name__}")
        return cls.model_validate(data)

    @classmethod
    def from_json(cls, json_str: str) -> AgentMessageEnvelope:
        """Constructs envelope from JSON string with strict validation."""
        try:
            data = json.loads(json_str)
        except json.JSONDecodeError as e:
            raise ValueError(f"Malformed JSON for AgentMessageEnvelope: {e}") from e
        return cls.from_dict(data)


__all__ = [
    "SUPPORTED_CONTRACT_VERSIONS",
    "DEFAULT_CONTRACT_VERSION",
    "FORBIDDEN_SENSITIVE_KEYS",
    "UnsupportedContractVersionError",
    "SensitivePayloadError",
    "AgentRole",
    "utc_now_iso",
    "is_valid_utc_iso",
    "AgentMessageEnvelope",
]

