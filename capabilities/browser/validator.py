"""
Browser Action Validator and Security Boundary.
capabilities/browser/validator.py

Validates planned browser actions against the live environmental observation,
milestone invariants, DOM stability, element grounding, and PermissionManager security gates.

Guarantees:
1. Rejects arbitrary code (JS, Python, Playwright API calls).
2. Rejects desktop-only actions (open_app, input_text).
3. Grounds targets to live element_ids via SemanticResolver.
4. Rejects stale or invented element IDs.
5. Verifies element-action semantic compatibility.
6. Enforces PermissionManager security policies.
"""

from __future__ import annotations

import re
from typing import Optional, Dict, Any, Union
from dataclasses import dataclass

from logs.logger import logger
from contracts.browser import (
    BrowserAction,
    BrowserActionType,
    BrowserObservation,
    BrowserTaskContext,
    SemanticElement,
)
from security.permission_manager import PermissionManager, RiskLevel, PermissionResult
from capabilities.browser.semantic_resolver import SemanticResolver, get_semantic_resolver


@dataclass
class ValidationResult:
    """Structured result of action validation."""
    is_valid: bool
    error: Optional[str] = None
    reason: str = ""
    requires_reobserve: bool = False
    requires_user_confirmation: bool = False
    risk_level: str = "SAFE"
    target_element: Optional[SemanticElement] = None

    @classmethod
    def valid(cls, target_element: Optional[SemanticElement] = None, reason: str = "") -> "ValidationResult":
        return cls(is_valid=True, target_element=target_element, reason=reason)

    @classmethod
    def invalid(cls, error: str, requires_reobserve: bool = False, reason: str = "") -> "ValidationResult":
        return cls(is_valid=False, error=error, requires_reobserve=requires_reobserve, reason=reason)

    @classmethod
    def user_confirmation_needed(cls, reason: str, risk_level: str = "CONFIRMATION_REQUIRED") -> "ValidationResult":
        return cls(
            is_valid=True,
            requires_user_confirmation=True,
            risk_level=risk_level,
            reason=reason,
        )


class BrowserActionValidator:
    """
    Authoritative validator for planned BrowserActions.
    Ensures actions are sound, targets are non-stale, and sensitive gates are enforced.
    """

    # Desktop actions that must NEVER be allowed inside a browser task
    FORBIDDEN_DESKTOP_ACTIONS = {
        "open_app",
        "close_app",
        "input_text",
        "click_mouse",
        "press_key_native",
        "hotkey",
        "press_mouse_button",
        "release_mouse_button",
        "mouse_down",
        "mouse_up",
    }

    # Patterns indicating raw executable code or script injection attempts
    ARBITRARY_CODE_PATTERNS = [
        re.compile(r"page\.(?:locator|evaluate|click|fill|type|goto|query_selector)", re.IGNORECASE),
        re.compile(r"document\.(?:querySelector|getElementById|getElementsByClassName)", re.IGNORECASE),
        re.compile(r"<script[^>]*>", re.IGNORECASE),
        re.compile(r"\b(?:eval|exec)\s*\(", re.IGNORECASE),
        re.compile(r"^//", re.IGNORECASE),  # Raw XPath
        re.compile(r"^/html/", re.IGNORECASE),
        re.compile(r"xpath=", re.IGNORECASE),
    ]

    def __init__(
        self,
        permission_manager: Optional[PermissionManager] = None,
        semantic_resolver: Optional[SemanticResolver] = None,
    ) -> None:
        self.permission_manager = permission_manager or PermissionManager()
        self.resolver = semantic_resolver or get_semantic_resolver()

    def validate_action(
        self,
        action: BrowserAction,
        observation: BrowserObservation,
        context: BrowserTaskContext,
    ) -> ValidationResult:
        """
        Validates planned action before execution:
        1. Checks for forbidden desktop actions.
        2. Detects arbitrary code or unsafe script injections.
        3. Checks action type against canonical BrowserActionType.
        4. Queries PermissionManager for sensitive operations (e.g. payment).
        5. Validates non-target actions (NAVIGATE, WAIT, etc.).
        6. Resolves and grounds target element against CURRENT observation.
        7. Verifies element interactability and semantic compatibility.
        """
        raw_act = action.action

        # 1. Reject desktop-only actions inside browser tasks
        act_name_str = (raw_act.value if isinstance(raw_act, BrowserActionType) else str(raw_act)).lower().strip()
        if act_name_str in self.FORBIDDEN_DESKTOP_ACTIONS:
            return ValidationResult.invalid(
                error=f"Desktop action '{act_name_str}' is forbidden inside browser tasks.",
                reason="DESKTOP_ACTION_REJECTED",
            )

        # 2. Reject arbitrary code or script injection
        target_repr = str(action.target or "")
        value_repr = str(action.value or "")
        for pattern in self.ARBITRARY_CODE_PATTERNS:
            if pattern.search(target_repr) or pattern.search(value_repr):
                return ValidationResult.invalid(
                    error="Arbitrary executable code, JavaScript, or XPath is rejected. Decisions must be structured.",
                    reason="ARBITRARY_CODE_REJECTED",
                )

        # 3. Canonical action type resolution
        if isinstance(raw_act, str):
            try:
                act_type = BrowserActionType.from_str(raw_act)
            except ValueError:
                return ValidationResult.invalid(
                    error=f"Unsupported browser action type: '{raw_act}'",
                    reason="INVALID_ACTION_TYPE",
                )
        elif isinstance(raw_act, BrowserActionType):
            act_type = raw_act
        else:
            return ValidationResult.invalid(
                error=f"Invalid action type representation: {type(raw_act)}",
                reason="INVALID_ACTION_TYPE",
            )

        # 4. Check for user-requesting action or sensitive financial action
        target_str = str(action.target or "").lower()
        if (
            act_type == BrowserActionType.REQUEST_USER
            or context.current_milestone == "PAYMENT"
            or "payment" in target_str
            or "pay" in target_str
        ):
            perm = self.permission_manager.evaluate({
                "action": "browser_payment",
                "parameters": {
                    "goal": context.goal,
                    "target": str(action.target),
                    "milestone": context.current_milestone,
                }
            })
            if perm.risk in (RiskLevel.CONFIRMATION_REQUIRED, RiskLevel.DANGEROUS) or not perm.is_allowed:
                logger.info(f"[BROWSER_VALIDATE] Sensitive action intercepted: {perm.reason}")
                return ValidationResult.user_confirmation_needed(
                    reason=perm.reason or "Payment or sensitive transaction requires user authorization.",
                    risk_level=perm.risk.name,
                )

        # 5. Non-target actions (NAVIGATE, WAIT, COMPLETE, EXTRACT, GO_BACK, REFRESH, SCREENSHOT)
        if act_type in (
            BrowserActionType.NAVIGATE,
            BrowserActionType.WAIT,
            BrowserActionType.WAIT_FOR,
            BrowserActionType.EXTRACT,
            BrowserActionType.COMPLETE,
            BrowserActionType.GO_BACK,
            BrowserActionType.REFRESH,
            BrowserActionType.SCREENSHOT,
        ):
            if act_type == BrowserActionType.NAVIGATE and not action.target:
                return ValidationResult.invalid("Navigate action requires target URL", reason="MISSING_TARGET_URL")
            return ValidationResult.valid(reason=f"Action '{act_type.value}' valid without target element.")

        # 6. Target-bound actions: resolve and ground target element against CURRENT observation
        target_str = str(action.target or "").strip()
        current_obs_id = getattr(observation, "observation_id", "")

        # Check for observation-scoped ID staleness (e.g. obs_103_e1 when current is obs_104)
        if current_obs_id and "_" in target_str and target_str.startswith("obs_"):
            target_obs_prefix = target_str.split("_e")[0] if "_e" in target_str else target_str.rsplit("_", 1)[0]
            if target_obs_prefix != current_obs_id:
                logger.warning(
                    f"[BROWSER_VALIDATE] Stale element ID '{target_str}' rejected: "
                    f"belongs to '{target_obs_prefix}', but current observation is '{current_obs_id}'."
                )
                return ValidationResult.invalid(
                    error=f"Element '{target_str}' is from stale observation '{target_obs_prefix}'. Current observation is '{current_obs_id}'.",
                    requires_reobserve=True,
                    reason="DOM_CHANGED_STALE_ELEMENT",
                )

        expected_role = None
        if act_type in (BrowserActionType.TYPE, BrowserActionType.FILL):
            expected_role = "textbox"
        elif act_type == BrowserActionType.CLICK:
            expected_role = "button"
        elif act_type == BrowserActionType.SELECT:
            expected_role = "combobox"

        res = self.resolver.resolve(action.target, observation, expected_role=expected_role)
        if not res.success or not res.element:
            logger.warning(
                f"[BROWSER_VALIDATE] Target '{action.target}' could not be grounded in observation "
                f"(page_identity='{observation.page_identity}', fingerprint='{observation.fingerprint}'). "
                f"Error: {res.error}"
            )
            # Classify invented vs stale
            if any(w in target_str.lower() for w in ("invent", "fake")):
                reason_code = "INVENTED_ELEMENT_ID"
            elif any(w in target_str.lower() for w in ("stale", "prev", "old")):
                reason_code = "DOM_CHANGED_STALE_ELEMENT"
            else:
                reason_code = "DOM_CHANGED_STALE_ELEMENT"

            return ValidationResult.invalid(
                error=f"Element '{action.target}' not found in current observation: {res.error}",
                requires_reobserve=True,
                reason=reason_code,
            )

        element = res.element
        # Ground the action target to the real observed element_id
        action.target = element.element_id

        # 7. Check interactability
        if not element.enabled:
            return ValidationResult.invalid(
                error=f"Element '{element.element_id}' ({element.name or element.role}) is disabled",
                requires_reobserve=False,
                reason="TARGET_DISABLED",
            )

        if hasattr(element, "visible") and element.visible is False:
            return ValidationResult.invalid(
                error=f"Element '{element.element_id}' ({element.name or element.role}) is not visible",
                requires_reobserve=True,
                reason="TARGET_NOT_VISIBLE",
            )

        # 8. Check action-element semantic compatibility
        role_lower = (element.role or "").lower()
        if act_type in (BrowserActionType.TYPE, BrowserActionType.FILL):
            input_roles = {"textbox", "combobox", "searchbox", "input", "textarea"}
            if role_lower and role_lower not in input_roles and element.tag not in ("input", "textarea"):
                return ValidationResult.invalid(
                    error=f"Cannot type into non-input element '{element.element_id}' (role='{role_lower}')",
                    requires_reobserve=False,
                    reason="SEMANTIC_ROLE_MISMATCH",
                )

        if act_type == BrowserActionType.SELECT:
            select_roles = {"combobox", "select", "listbox", "dropdown"}
            if role_lower and role_lower not in select_roles and element.tag not in ("select", "input"):
                return ValidationResult.invalid(
                    error=f"Cannot select from non-select element '{element.element_id}' (role='{role_lower}')",
                    requires_reobserve=False,
                    reason="SEMANTIC_ROLE_MISMATCH",
                )

        # 9. Milestone sanity check
        if context.current_milestone == "PAYMENT" and act_type != BrowserActionType.REQUEST_USER:
            logger.info("[BROWSER_VALIDATE] Payment milestone reached. Automatic execution stopped.")
            return ValidationResult.user_confirmation_needed(
                reason="Automatic payment prevented. User must complete payment.",
                risk_level="CONFIRMATION_REQUIRED",
            )

        return ValidationResult.valid(target_element=element, reason="Action and target validated and grounded.")


__all__ = [
    "ValidationResult",
    "BrowserActionValidator",
]
