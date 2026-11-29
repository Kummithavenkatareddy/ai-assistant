"""
Session and Context contracts for Sam V2.
"""

from contracts.execution_identity import (
    generate_session_id,
    generate_turn_id,
    generate_task_id,
    generate_correlation_id,
    generate_idempotency_key,
    is_valid_task_id,
)
from interaction.sessions.context import (
    SessionContext,
    TurnContext,
    TaskContext,
    TaskExecutionContext,
    AgentReasoningContext,
)
from interaction.sessions.manager import SessionManager, get_session_manager, reset_session_manager
from interaction.sessions.contracts import StateDomain, CANONICAL_OWNERS, get_canonical_owner

__all__ = [
    "generate_session_id",
    "generate_turn_id",
    "generate_task_id",
    "generate_correlation_id",
    "generate_idempotency_key",
    "is_valid_task_id",
    "SessionContext",
    "TurnContext",
    "TaskContext",
    "TaskExecutionContext",
    "AgentReasoningContext",
    "SessionManager",
    "get_session_manager",
    "reset_session_manager",
    "StateDomain",
    "CANONICAL_OWNERS",
    "get_canonical_owner",
]

