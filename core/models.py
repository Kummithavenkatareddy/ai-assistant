"""
Standard model definitions for Sam.
Canonical ActionResult contract is located in core.results.action_result.
Re-exported here for 100% backward compatibility with all V1 consumers.
"""

from dataclasses import dataclass
from typing import Optional, Any, Dict

# Canonical ActionResult contract (contracts/)
from contracts.action_result import (
    ActionResult,
    ExecutionStatus,
    VerificationStatus,
)


@dataclass
class RetryPolicy:
    max_retries: int = 1
    backoff_factor: float = 1.0

    def should_retry(self, result: ActionResult) -> bool:
        """Returns True if the result represents a retriable failure."""
        return not result.success and result.error not in ("blocked", "permission_denied")


__all__ = [
    "ActionResult",
    "ExecutionStatus",
    "VerificationStatus",
    "RetryPolicy",
]
