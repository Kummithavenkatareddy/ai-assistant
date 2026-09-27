"""
Coordinator Agent Interface for Sam V2.
"""

from __future__ import annotations
from abc import ABC, abstractmethod
from typing import Optional, Any, Dict, TYPE_CHECKING

if TYPE_CHECKING:
    from core.session.context import TurnContext
    from core.system_events.event import SystemEvent
    from core.cancellation.token import CancellationToken


class ICoordinator(ABC):
    """
    Contract for the top-level Coordinator Agent in Sam V2.
    
    Coordinates user turns, delegates planning to the Planner, submits TaskGraphs
    to the Scheduler, monitors execution events, and synthesizes final conversational responses.
    
    IMPORTANT: The Coordinator NEVER directly invokes OS automations or tools.
    """

    @abstractmethod
    def coordinate_turn(
        self,
        turn_context: TurnContext,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> Dict[str, Any]:
        """
        Orchestrate the end-to-end resolution of a user conversation turn.
        Returns a structured dictionary summarizing status, synthesized response, and executed tasks.
        """
        pass

    @abstractmethod
    def handle_event(self, event: SystemEvent) -> None:
        """
        Process asynchronous notifications and state updates emitted by the scheduler or runtime.
        """
        pass
