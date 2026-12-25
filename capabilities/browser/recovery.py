"""
Browser Recovery Subsystem.
capabilities/browser/recovery.py

Implements environmental failure recovery:
ACTION_FAILED -> RE-OBSERVE -> COMPARE WITH EXPECTED STATE -> RE-EVALUATE MILESTONE -> RECOVERY ACTION.
Never blindly retries stale element locators on a mutated DOM.
"""

from __future__ import annotations

import re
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

        # 2. Check for unauthorized file chooser interruption
        if "file_chooser" in error.lower() or "filechooser" in error.lower() or "upload" in error.lower():
            return RecoveryDecision(
                strategy=RecoveryStrategy.ASK_USER,
                reason="File upload / file chooser requires explicit user authorization.",
                can_continue=False,
            )

        # 3. P1-B Interruption classification: escalate CAPTCHA/auth/consequential/unrecognized; only dismiss explicitly safe banners
        try:
            from config.settings import is_dynamic_ui_state_tracker_enabled
            if is_dynamic_ui_state_tracker_enabled():
                from capabilities.browser.dynamic_ui_tracker import classify_interruption
                from contracts.browser import InterruptionCategory
                inter_cat, dismiss_cand, inter_reason = classify_interruption(
                    current_observation,
                    goal=str(getattr(context, "goal", "") or ""),
                )
                if inter_cat in (
                    InterruptionCategory.CAPTCHA_REQUIRED,
                    InterruptionCategory.AUTH_REQUIRED,
                    InterruptionCategory.CONSEQUENTIAL,
                ):
                    return RecoveryDecision(
                        strategy=RecoveryStrategy.ASK_USER,
                        reason=inter_reason,
                        can_continue=False,
                    )
                if inter_cat == InterruptionCategory.SAFE_TO_DISMISS and dismiss_cand and dismiss_cand.get("id"):
                    return RecoveryDecision(
                        strategy=RecoveryStrategy.DISMISS_DIALOG,
                        action=BrowserAction(action=BrowserActionType.CLICK, target=str(dismiss_cand["id"])),
                        reason=inter_reason,
                        can_continue=True,
                    )
        except Exception:
            pass

        # Fallback: Check for genuine unexpected modal / dialog or non-button voice overlay (never treat skip-to-content links or generic occlusion as dialogs)
        has_real_dialog = bool(
            current_observation.dialogs
            or any(
                str(getattr(el, "role", "") or "").lower() in ("dialog", "alertdialog")
                for el in current_observation.interactive_elements
            )
        )
        err_low = str(error or "").lower()
        is_voice_overlay_occl = "spch" in err_low or "overlay" in err_low
        if has_real_dialog:
            close_btn = None
            for el in current_observation.interactive_elements:
                if not getattr(el, "visible", True) or not getattr(el, "enabled", True):
                    continue
                role_l = str(getattr(el, "role", "") or "").lower()
                if role_l == "link":
                    continue
                desc = f"{el.text} {el.name} {el.label} {(el.attributes or {}).get('aria-label', '')}".lower().strip()
                if any(nav in desc for nav in ("skip to main", "skip to content", "skip navigation", "skip to results", "skip links")):
                    continue
                pctx_l = str(getattr(el, "parent_context", "") or "").lower()
                in_dlg = any(k in pctx_l for k in ("dialog", "modal", "alert", "overlay", "popup", "spch"))
                if not in_dlg and role_l != "button":
                    continue
                if re.search(r"\b(?:close|dismiss|got it|no thanks|cancel)\b", desc) and len(desc) <= 45:
                    close_btn = el
                    break
            if close_btn:
                logger.info(f"[BROWSER_RECOVERY] Dismissing blocking overlay/dialog via '{close_btn.element_id}'")
                return RecoveryDecision(
                    strategy=RecoveryStrategy.DISMISS_DIALOG,
                    action=BrowserAction(action=BrowserActionType.CLICK, target=close_btn.element_id),
                    reason="Dismiss blocking overlay or dialog safely",
                    can_continue=True,
                )
        if "element_occluded" in err_low and is_voice_overlay_occl:
            logger.info("[BROWSER_RECOVERY] Occlusion caused by interactive overlay without safe close button; dispatching Escape.")
            return RecoveryDecision(
                strategy=RecoveryStrategy.DISMISS_DIALOG,
                action=BrowserAction(action=BrowserActionType.PRESS_KEY, value="Escape"),
                reason="Dismiss obstructing page overlay with Escape key",
                can_continue=True,
            )

        # 4. DOM mutation / stale / detached frame / ambiguous element reference
        if any(k in error.lower() for k in ("stale", "not found", "detached", "ambiguous", "document_changed", "element_occluded")):
            logger.info(f"[BROWSER_RECOVERY] Recoverable grounding issue ({error[:80]}). Scheduling re-observation and re-planning.")
            return RecoveryDecision(
                strategy=RecoveryStrategy.REOBSERVE_AND_REPLAN,
                reason="Re-observe DOM to resolve updated element references or state",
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
