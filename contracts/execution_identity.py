"""
Canonical identifiers and correlation tracking for Sam V2.
Consolidated into contracts/ during Phase E2.
Preserves 100% backward compatibility with interaction.sessions.identifiers.
"""

import uuid
import time
import json
import hashlib
from dataclasses import dataclass, field
from typing import Optional, Any


def generate_session_id(prefix: str = "sess") -> str:
    """Generates a unique session identifier."""
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def generate_turn_id(prefix: str = "turn") -> str:
    """Generates a unique turn identifier."""
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def generate_request_id(prefix: str = "req") -> str:
    """Generates a unique input request identifier."""
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def generate_task_id(prefix: str = "task") -> str:
    """Generates a unique task identifier."""
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def generate_goal_id(prefix: str = "goal") -> str:
    """Generates a unique goal identifier."""
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def generate_execution_id(prefix: str = "exec") -> str:
    """Generates a unique execution attempt identifier."""
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def generate_correlation_id(prefix: str = "corr") -> str:
    """Generates an end-to-end request correlation identifier."""
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def generate_idempotency_key(
    task_or_tool_id: str,
    tool_or_params: Any = None,
    disambiguator: Optional[str] = None,
) -> str:
    """
    Generates a deterministic idempotency key for side-effecting operations.
    Supports either (task_id, tool_name) or (tool_name, params_dict).
    """
    if isinstance(tool_or_params, dict):
        # Deterministic JSON hash
        params_str = json.dumps(tool_or_params, sort_keys=True)
        hash_digest = hashlib.sha256(params_str.encode()).hexdigest()[:8]
        base = f"{task_or_tool_id.replace('.', '_')}_{hash_digest}"
    elif isinstance(tool_or_params, str):
        base = f"{task_or_tool_id}_{tool_or_params.replace('.', '_')}"
    else:
        base = f"{task_or_tool_id}"

    if disambiguator:
        base += f"_{disambiguator}"

    return f"idem_{base}"


def is_valid_task_id(task_id: str) -> bool:
    """Validates task ID format."""
    return bool(task_id and isinstance(task_id, str) and len(task_id.strip()) >= 4)


@dataclass
class ExecutionIdentity:
    """
    Canonical identity contract traversing the assistant lifecycle.
    
    Semantic separation:
    - session_id: Long-lived conversational/runtime session
    - turn_id: Single user interaction / conversational turn
    - request_id: Specific processing request submitted to the pipeline
    - task_id: Schedulable unit of work
    - goal_id: Higher-level objective comprising one or more tasks/steps
    - execution_id: One concrete execution attempt of a task or action
    - attempt_number: Retry/attempt counter for the task (starts at 1)
    - idempotency_key: Semantic deduplication key preventing duplicate side effects
    - correlation_id: Distributed tracing / log correlation identifier
    """
    request_id: str
    task_id: Optional[str] = None
    goal_id: Optional[str] = None
    session_id: str = "default_session"
    turn_id: Optional[str] = None
    execution_id: Optional[str] = None
    attempt_number: int = 1
    idempotency_key: Optional[str] = None
    correlation_id: Optional[str] = None


__all__ = [
    "generate_session_id",
    "generate_turn_id",
    "generate_request_id",
    "generate_task_id",
    "generate_goal_id",
    "generate_execution_id",
    "generate_correlation_id",
    "generate_idempotency_key",
    "is_valid_task_id",
    "ExecutionIdentity",
]
