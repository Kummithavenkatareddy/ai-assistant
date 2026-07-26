"""
Centralized Permission Engine.

Evaluates the risk of any action before execution.
Risk levels:
  - SAFE: Executes immediately.
  - CONFIRMATION_REQUIRED: Requires user confirmation via voice or UI.
  - DANGEROUS: High risk, potentially destructive. Might be blocked or require extra confirmation.
"""

from enum import Enum, auto
from dataclasses import dataclass

from logs.logger import logger
from actions import terminal_actions
from core.intent_result import IntentResult


class RiskLevel(Enum):
    SAFE = auto()
    CONFIRMATION_REQUIRED = auto()
    DANGEROUS = auto()


@dataclass
class PermissionResult:
    is_allowed: bool
    risk: RiskLevel
    reason: str


class PermissionManager:
    """
    Evaluates the security and risk level of intents and their parameters.
    """

    def __init__(self) -> None:
        pass

    def evaluate(self, result: IntentResult) -> PermissionResult:
        """
        Evaluate an IntentResult, sets its risk_level, and return its PermissionResult.
        """
        perm_res = self._evaluate_risk(result.action, result.parameters)
        result.risk_level = perm_res.risk.name
        return perm_res

    def _evaluate_risk(self, action: str, params: dict) -> PermissionResult:
        """
        Evaluate an intent and return its PermissionResult.
        """
        logger.debug(f"[Security] Evaluating permission for action: '{action}'")

        # Map RuleEngine specific open_xxx actions to open_app
        normalized_action = action
        if action.startswith("open_") and action != "open_app":
            normalized_action = "open_app"

        if normalized_action in ("open_app", "close_app", "browser_open", "browser_search", "click_element", "input_text"):
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.SAFE,
                reason="Safe application, browser, or visual desktop interaction."
            )

        if action in ("memory_store", "memory_recall", "memory_forget"):
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.SAFE,
                reason="Memory operations are considered safe."
            )

        if action in ("screen_analyze", "describe_screen", "screen_summary", "screen_error_analysis"):
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.SAFE,
                reason="Screen analysis and description are read-only."
            )

        if action == "whatsapp_send":
            return PermissionResult(
                is_allowed=True,
                risk=RiskLevel.CONFIRMATION_REQUIRED,
                reason="Sending messages requires confirmation to prevent accidental/malicious texts."
            )

        if action == "terminal_run":
            # Delegate to granular terminal risk engine
            command = params.get("command", "")
            is_allowed, term_risk, reason = terminal_actions.evaluate_risk(command)
            
            if not is_allowed:
                return PermissionResult(is_allowed=False, risk=RiskLevel.DANGEROUS, reason=reason)
            
            # Map terminal RiskLevel to core RiskLevel
            if term_risk == terminal_actions.RiskLevel.SAFE:
                # E.g. "git status"
                return PermissionResult(True, RiskLevel.SAFE, reason)
            elif term_risk == terminal_actions.RiskLevel.MODERATE:
                # E.g. "mkdir"
                return PermissionResult(True, RiskLevel.CONFIRMATION_REQUIRED, reason)
            else:
                # E.g. "git push" — DANGEROUS commands require explicit confirmation
                return PermissionResult(True, RiskLevel.CONFIRMATION_REQUIRED, reason)

        if action == "ai_unavailable":
            return PermissionResult(
                is_allowed=False,
                risk=RiskLevel.SAFE,
                reason="AI service is currently unavailable."
            )

        if action == "unknown":
            return PermissionResult(
                is_allowed=False,
                risk=RiskLevel.SAFE,  # Safe to drop
                reason="Unknown command."
            )

        # Default fallback
        logger.warning(f"[Security] Unhandled action type '{action}', defaulting to DANGEROUS.")
        return PermissionResult(
            is_allowed=True,
            risk=RiskLevel.DANGEROUS,
            reason="Unrecognized action type. Treat as dangerous."
        )

# Global singleton
_manager = None

def get_permission_manager() -> PermissionManager:
    global _manager
    if _manager is None:
        _manager = PermissionManager()
    return _manager
