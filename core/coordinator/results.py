"""
Structured turn results produced by Sam V2 Coordinator.
Preserves per-task ActionResult breakdown and conversation response synthesis.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Optional, Any
from core.results.action_result import ActionResult


@dataclass
class CoordinatorTurnResult:
    """
    Standardized, strongly-typed result of a Coordinator user turn.
    Maintains per-task ActionResult fidelity and user response synthesis.
    """
    turn_id: str
    session_id: str
    status: str  # SUCCESS | FAILED | CONFIRMATION_REQUIRED | CANCELLED | CHAT | AMBIGUOUS
    response_text: str = ""
    graph_id: Optional[str] = None
    task_results: Dict[str, ActionResult] = field(default_factory=dict)
    pending_confirmation: Optional[Dict[str, Any]] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_success(self) -> bool:
        return self.status in ("SUCCESS", "CHAT")
