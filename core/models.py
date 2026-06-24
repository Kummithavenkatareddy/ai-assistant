from dataclasses import dataclass, field
from typing import Optional, Any

@dataclass
class ActionResult:
    success: bool
    output: str = ""
    pid: Optional[int] = None
    error: Optional[str] = None
    execution_time: float = 0.0
    metrics: dict = field(default_factory=dict)


@dataclass
class RetryPolicy:
    max_retries: int = 1
    backoff_factor: float = 1.0

    def should_retry(self, result: ActionResult) -> bool:
        """Returns True if the result represents a retriable failure."""
        return not result.success and result.error not in ("blocked", "permission_denied")
