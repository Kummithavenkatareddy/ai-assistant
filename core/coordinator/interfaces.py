"""
Abstract interface contracts for Sam V2 Coordinator.
"""

from abc import ABC, abstractmethod
from typing import Optional

from core.coordinator.results import CoordinatorTurnResult


class ICoordinator(ABC):
    """Canonical interface for the Sam V2 Coordinator runtime."""

    @abstractmethod
    def handle_turn(
        self,
        user_input: str,
        session_id: Optional[str] = None,
        wait_for_completion: bool = True,
        timeout: Optional[float] = None,
    ) -> CoordinatorTurnResult:
        """Processes a continuous user turn, orchestrating routing, planning, and scheduling."""
        pass

    @abstractmethod
    def cancel(
        self,
        target: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> bool:
        """Explicitly cancels active tasks or graphs deterministically."""
        pass

    @abstractmethod
    def confirm(
        self,
        approved: bool,
        confirmation_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> bool:
        """Resolves a pending task confirmation deterministically."""
        pass
