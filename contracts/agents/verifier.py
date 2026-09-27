"""
Verifier Agent Interface for Sam V2.
"""

from __future__ import annotations
from abc import ABC, abstractmethod
from typing import Optional, Dict, Any, TYPE_CHECKING
from contracts.action_result import ActionResult

if TYPE_CHECKING:
    from core.task_graph.task import Task
    from core.session.context import TaskContext
    from core.cancellation.token import CancellationToken


class IVerifier(ABC):
    """
    Contract for the Verifier Agent in Sam V2.
    
    Inspects tool execution outcomes against expected post-conditions, validates visual
    or state grounding, and evaluates potential recovery strategies if validation fails.
    
    IMPORTANT: The Verifier NEVER directly performs state mutating actions.
    """

    @abstractmethod
    def verify_task(
        self,
        task: Task,
        result: ActionResult,
        context: TaskContext,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ActionResult:
        """
        Verify that a task's post-conditions have been satisfied.
        Augments result.verified and result.verification_status.
        """
        pass

    @abstractmethod
    def assess_recovery(
        self,
        task: Task,
        failed_result: ActionResult,
        context: TaskContext,
    ) -> Dict[str, Any]:
        """
        Analyze a failure to determine if it is transient (safe to retry), structural (requires replanning),
        or fatal (requires user intervention).
        """
        pass
