"""
Canonical identifiers and correlation tracking for Sam V2.
"""

import uuid
import time
import json
import hashlib
from typing import Optional, Any


def generate_session_id() -> str:
    """Generates a unique session identifier."""
    return f"sess_{uuid.uuid4().hex[:8]}"


def generate_turn_id() -> str:
    """Generates a unique turn identifier."""
    return f"turn_{uuid.uuid4().hex[:8]}"


def generate_task_id(prefix: str = "task") -> str:
    """Generates a unique task identifier."""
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
