"""
Execution Agent Interface for Sam V2.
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


class IExecutionAgent(ABC):
    """
    Contract for the Execution Agent in Sam V2.
    
    Translates high-level task goals and prior context into precise, schema-compliant
    tool parameters, and formats raw tool results for subsequent verification.
    
    IMPORTANT: The Execution Agent NEVER directly executes OS automations. It produces
    structured parameter payloads executed by the deterministic Tool Calling Layer.
    """

    @abstractmethod
    def prepare_execution(
        self,
        task: TaskProtocol,
        context: TaskContextProtocol,
        cancellation_token: Optional[CancellationTokenProtocol] = None,
    ) -> Dict[str, Any]:
        """
        Derive the exact tool invocation parameter dictionary from task state and execution context.
        """
        pass

    @abstractmethod
    def evaluate_result(
        self,
        task: TaskProtocol,
        raw_result: ActionResult,
        context: TaskContextProtocol,
    ) -> ActionResult:
        """
        Evaluate and augment the raw tool execution result before passing to verifier or coordinator.
        """
        pass
