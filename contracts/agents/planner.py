"""
Planner Agent Interface for Sam V2.
"""

from __future__ import annotations
from abc import ABC, abstractmethod
from typing import Optional, List, Dict, Any, TYPE_CHECKING

if TYPE_CHECKING:
    from core.session.context import TurnContext
    from core.task_graph.task import Task
    from core.task_graph.task_graph import TaskGraph
    from core.cancellation.token import CancellationToken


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
        turn_context: TurnContext,
        available_tools: List[str],
        cancellation_token: Optional[CancellationToken] = None,
    ) -> TaskGraph:
        """
        Synthesize a valid TaskGraph (DAG) of discrete tasks required to achieve the goal.
        """
        pass

    @abstractmethod
    def replan(
        self,
        failed_task: Task,
        error_message: str,
        current_graph: TaskGraph,
        turn_context: TurnContext,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> TaskGraph:
        """
        Produce a revised or patched TaskGraph to recover from a task failure.
        """
        pass
