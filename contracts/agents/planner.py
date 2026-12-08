"""
Planner Agent Interface for Sam V2.
"""

from __future__ import annotations
from abc import ABC, abstractmethod
from typing import Optional, List, Dict, Any
from contracts.protocols import (
    CancellationTokenProtocol,
    TaskGraphProtocol,
    TaskProtocol,
    TurnContextProtocol,
)


class IPlanner(ABC):
    """
    Contract for the Planner Agent in Sam V2.
    
    Decomposes user intent and context into a structured, validated Directed Acyclic Graph (TaskGraph).
    Provides replanning logic when task executions encounter deterministic failures.
    
    IMPORTANT: The Planner NEVER directly executes actions or manipulates UI.
    """

    @abstractmethod
    def create_plan(
        self,
        goal: str,
        turn_context: TurnContextProtocol,
        available_tools: List[str],
        cancellation_token: Optional[CancellationTokenProtocol] = None,
    ) -> TaskGraphProtocol:
        """
        Synthesize a valid TaskGraph (DAG) of discrete tasks required to achieve the goal.
        """
        pass

    @abstractmethod
    def replan(
        self,
        failed_task: TaskProtocol,
        error_message: str,
        current_graph: TaskGraphProtocol,
        turn_context: TurnContextProtocol,
        cancellation_token: Optional[CancellationTokenProtocol] = None,
    ) -> TaskGraphProtocol:
        """
        Produce a revised or patched TaskGraph to recover from a task failure.
        """
        pass
