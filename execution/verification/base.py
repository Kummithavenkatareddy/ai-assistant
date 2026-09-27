"""
Canonical Base Verifier Contract for Sam V2.
Migrated to execution/verification/base.py during Phase E9.

Defines the core, side-effect-free verification interface:
- Answers: "Did the requested real-world effect actually happen?"
- Does NOT perform execution.
- Does NOT own scheduling, routing, or LLM inference.
- Updates ActionResult with verified status, verification_status, and verification_details.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from typing import Optional, Dict, Any, Callable, Tuple

from logs.logger import logger
from contracts.action_result import ActionResult, VerificationStatus, ExecutionStatus


def wait_until(
    condition_fn: Callable[[], Any],
    timeout_sec: float = 10.0,
    poll_interval_sec: float = 0.1,
    initial_debounce_sec: float = 0.15,
) -> Any:
    """
    Polls condition_fn until it returns a truthy value or timeout expires.
    Avoids arbitrary fixed sleeps with responsive, bounded state-based checks.
    """
    if initial_debounce_sec > 0:
        time.sleep(initial_debounce_sec)

    start = time.time()
    while time.time() - start < timeout_sec:
        try:
            res = condition_fn()
            if res:
                return res
        except Exception:
            pass
        time.sleep(poll_interval_sec)

    return None


class BaseVerifier(ABC):
    """
    Abstract base verifier for real-world application & action state verification.
    
    Guarantees:
    - Pure read inspection of real-world state (processes, windows, DOM, audio, threads).
    - 0 execution side-effects (never attempts to re-execute the action it is verifying).
    - 0 scheduler or orchestrator dependencies.
    - 0 LLM dependencies.
    - Bounded execution timeouts (no infinite loops).
    """

    @abstractmethod
    def verify(
        self,
        action_result: ActionResult,
        context: Optional[Dict[str, Any]] = None,
    ) -> ActionResult:
        """
        Inspects real-world state to verify whether the executed action produced the intended effect.
        
        Args:
            action_result: The raw execution result from the Tool / Adapter / Driver.
            context: Additional read-only metadata (e.g., expected inputs, hwnd, window titles).
            
        Returns:
            The ActionResult updated with verified (bool), verification_status (str),
            and verification_details (Dict[str, Any]).
        """
        raise NotImplementedError


__all__ = [
    "BaseVerifier",
    "wait_until",
]
