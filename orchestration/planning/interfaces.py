"""
Abstract interfaces for Sam V2 Planner.
"""

from abc import ABC, abstractmethod
from typing import Optional, Dict, Any

from contracts.planner import PlannerOutput
from interaction.sessions.context import SessionContext, TurnContext


class IPlanner(ABC):
    """Canonical interface for task planning in Sam V2."""

    @abstractmethod
    def plan(
        self,
        session_context: SessionContext,
        turn: TurnContext,
        goal: str,
        reasoning_context: Optional[Dict[str, Any]] = None,
    ) -> PlannerOutput:
        """Decomposes a user goal into a structured PlannerOutput."""
        pass

    @abstractmethod
    def replan(
        self,
        session_context: SessionContext,
        turn: TurnContext,
        failed_task_id: str,
        error: str,
        reasoning_context: Optional[Dict[str, Any]] = None,
    ) -> Optional[PlannerOutput]:
        """Optionally generates an alternative recovery plan for a recoverable failure."""
        pass
