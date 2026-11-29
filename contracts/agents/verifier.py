"""
Verifier Agent Interface for Sam V2.
"""

from __future__ import annotations
from abc import ABC, abstractmethod
from typing import Optional, Dict, Any
from contracts.action_result import ActionResult
from contracts.protocols import (
    CancellationTokenProtocol,
    TaskContextProtocol,
    TaskProtocol,
)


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
        task: TaskProtocol,
        result: ActionResult,
        context: TaskContextProtocol,
        cancellation_token: Optional[CancellationTokenProtocol] = None,
    ) -> ActionResult:
        """
        Verify that a task's post-conditions have been satisfied.
        Augments result.verified and result.verification_status.
        """
        pass

    @abstractmethod
    def assess_recovery(
        self,
        task: TaskProtocol,
        failed_result: ActionResult,
        context: TaskContextProtocol,
    ) -> Dict[str, Any]:
        """
        Analyze a failure to determine if it is transient (safe to retry), structural (requires replanning),
        or fatal (requires user intervention).
        """
        pass
