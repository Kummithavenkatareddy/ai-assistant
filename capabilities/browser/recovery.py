"""
Browser Recovery Subsystem.
capabilities/browser/recovery.py

Implements environmental failure recovery:
ACTION_FAILED -> RE-OBSERVE -> COMPARE WITH EXPECTED STATE -> RE-EVALUATE MILESTONE -> RECOVERY ACTION.
Never blindly retries stale element locators on a mutated DOM.
"""

from __future__ import annotations

from enum import Enum, auto
from typing import Optional, Dict, Any, Tuple
from dataclasses import dataclass

from logs.logger import logger
from contracts.browser import (
    BrowserAction,
    BrowserActionType,
    BrowserObservation,
    BrowserTaskContext,
    BrowserTaskStateEnum,
)


class RecoveryStrategy(str, Enum):
    REOBSERVE_AND_REPLAN = "REOBSERVE_AND_REPLAN"
    DISMISS_DIALOG = "DISMISS_DIALOG"
    NAVIGATE_TO_CHECKPOINT = "NAVIGATE_TO_CHECKPOINT"
    ASK_USER = "ASK_USER"
    FAIL = "FAIL"


@dataclass
class RecoveryDecision:
    strategy: RecoveryStrategy
    action: Optional[BrowserAction] = None
    reason: str = ""
    can_continue: bool = True


class BrowserRecoveryManager:
    """
    Evaluates execution failures or environmental discrepancies and prescribes
    a truthful recovery path without infinite loops or blind selector retries.
    """

    def __init__(self, max_retries_per_milestone: int = 3) -> None:
        self.max_retries = max_retries_per_milestone

    def evaluate_recovery(
        self,
        context: BrowserTaskContext,
        failed_action: Optional[BrowserAction],
        error: str,
        current_observation: BrowserObservation,
    ) -> RecoveryDecision:
        """
        Determines recovery course of action based on failure type, retry count,
        and current environmental observation.
        """
        milestone = context.current_milestone or "UNKNOWN"
        retries = context.recovery_state.get(f"{milestone}_retries", 0) + 1
        context.recovery_state[f"{milestone}_retries"] = retries
        context.recovery_state["last_error"] = error

        logger.warning(
            f"[BROWSER_RECOVERY] milestone={milestone} retry={retries}/{self.max_retries} "
            f"error='{error}' page_type='{current_observation.page_type}'"
        )

        # 1. Exhaustion check
        if retries > self.max_retries:
            logger.error(f"[BROWSER_RECOVERY] Max retries ({self.max_retries}) exceeded for milestone {milestone}.")
            return RecoveryDecision(
                strategy=RecoveryStrategy.FAIL,
                reason=f"Recovery failed: {error} (exceeded {self.max_retries} retries)",
                can_continue=False,
            )

        # 2. Check for unexpected blocking modal / dialog
        if current_observation.dialogs or any("modal" in el.role for el in current_observation.interactive_elements):
            close_btn = None
            for el in current_observation.interactive_elements:
                desc = (el.text or el.name or el.label or "").lower()
                if any(w in desc for w in ("close", "dismiss", "got it", "accept", "ok")):
                    close_btn = el
                    break
            if close_btn:
                logger.info(f"[BROWSER_RECOVERY] Dismissing blocking dialog via '{close_btn.element_id}'")
                return RecoveryDecision(
                    strategy=RecoveryStrategy.DISMISS_DIALOG,
                    action=BrowserAction(action=BrowserActionType.CLICK, target=close_btn.element_id),
                    reason="Dismiss blocking dialog",
                    can_continue=True,
                )

        # 3. DOM mutation / stale element reference
        if "stale" in error.lower() or "not found" in error.lower():
            logger.info("[BROWSER_RECOVERY] Stale element detected. Scheduling re-observation and re-planning.")
            return RecoveryDecision(
                strategy=RecoveryStrategy.REOBSERVE_AND_REPLAN,
                reason="Re-observe DOM to resolve updated element references",
                can_continue=True,
            )

        # 4. Check for unexpected URL navigation / redirect
        if context.checkpoints:
            last_cp = context.checkpoints[-1]
            last_valid_url = last_cp.get("current_url")
            if last_valid_url and current_observation.url and not current_observation.url.startswith(last_valid_url[:20]):
                logger.info(f"[BROWSER_RECOVERY] URL regressed or diverted. Re-navigating to checkpoint URL: {last_valid_url}")
                return RecoveryDecision(
                    strategy=RecoveryStrategy.NAVIGATE_TO_CHECKPOINT,
                    action=BrowserAction(action=BrowserActionType.NAVIGATE, target=last_valid_url),
                    reason=f"Restore URL from last valid checkpoint {last_cp.get('milestone')}",
                    can_continue=True,
                )

        # 5. Default: Re-observe and re-evaluate milestone
        return RecoveryDecision(
            strategy=RecoveryStrategy.REOBSERVE_AND_REPLAN,
            reason="Re-evaluating milestone with fresh environmental observation",
            can_continue=True,
        )


__all__ = [
    "RecoveryStrategy",
    "RecoveryDecision",
    "BrowserRecoveryManager",
]
