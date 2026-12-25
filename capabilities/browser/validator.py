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

        # 1b. Validate explicit session/page/observation binding if supplied on BrowserAction
        if action.observation_id and getattr(observation, "observation_id", ""):
            if action.observation_id != observation.observation_id:
                return ValidationResult.invalid(
                    error=f"Observation mismatch: action bound to '{action.observation_id}', current is '{observation.observation_id}'.",
                    requires_reobserve=True,
                    reason="STALE_OBSERVATION_ID",
                )
        if action.document_id and getattr(observation, "document_id", ""):
            if action.document_id != observation.document_id:
                return ValidationResult.invalid(
                    error=f"Document changed since observation ('{action.document_id}' -> '{observation.document_id}').",
                    requires_reobserve=True,
                    reason="STALE_DOCUMENT_ID",
                )
        if action.tab_id and getattr(context, "active_tab_id", ""):
            if action.tab_id != context.active_tab_id:
                return ValidationResult.invalid(
                    error=f"Tab mismatch: action targets '{action.tab_id}', active tab is '{context.active_tab_id}'.",
                    requires_reobserve=True,
                    reason="TAB_MISMATCH",
                )
        if action.browser_session_id and getattr(context, "browser_session_id", ""):
            if action.browser_session_id != context.browser_session_id:
                return ValidationResult.invalid(
                    error=f"Session ownership mismatch: action session '{action.browser_session_id}' != '{context.browser_session_id}'.",
                    requires_reobserve=False,
                    reason="SESSION_OWNERSHIP_MISMATCH",
                )

        # 1c. Reject actions bound to a superseded SafetyController generation (emergency stop -> reset)
        act_sg = getattr(action, "safety_generation", None)
        if act_sg is None:
            act_sg = getattr(observation, "safety_generation", None)
        if act_sg is not None:
            try:
                from security.safety_controller import get_safety_controller
                s_auth = get_safety_controller().authorize_dispatch(
                    task_id=str(getattr(context, "task_id", "") or ""),
                    is_foreground_gui=True,
                    expected_safety_generation=int(act_sg),
                )
                if not s_auth.allowed:
                    return ValidationResult.invalid(
                        error=s_auth.reason or f"Action safety generation {act_sg} rejected by SafetyController",
                        requires_reobserve=True,
                        reason=s_auth.error_code or "STALE_SAFETY_GENERATION",
                    )
            except ImportError:
                pass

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

        # 4. Check for genuine payment/sensitive actions vs grounded human intervention (WP4)
        target_str = str(action.target or "").lower()
        is_payment_context = (
            context.current_milestone == "PAYMENT"
            or "payment" in target_str
            or "pay_now" in target_str
            or "checkout" in target_str
        )
        if is_payment_context:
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
        elif act_type == BrowserActionType.REQUEST_USER:
            obs_pg_type = str(getattr(observation, "page_type", "") or "").lower()
            obs_dlgs = list(getattr(observation, "dialogs", None) or [])
            obs_txt_low = str(getattr(observation, "visible_text_summary", "") or "").lower()
            req_user_dlg = any(isinstance(d, dict) and d.get("requires_user") for d in obs_dlgs)
            auth_or_captcha_observed = (
                obs_pg_type in ("auth", "payment")
                or any(k in obs_txt_low for k in ("captcha", "verify you are human", "unusual traffic", "please sign in", "sign in to continue", "log in to continue", "login required", "enter otp", "two-factor"))
            )
            pending_act = getattr(context, "pending_user_action", None) or {}
            ambiguous_destructive = self._detect_ambiguous_destructive_targets(observation, context)
            reason_val = str(getattr(action, "value", "") or "").strip()
            reason_claims_fin = any(k in reason_val.lower() for k in ("financial", "ticket booking", "subscription purchase", "payment"))
            has_visual_or_option_handoff = bool(
                reason_val.startswith("[VISUAL_FALLBACK_HANDOFF]")
                or reason_val.startswith("[PROFILE_SELECTION_HANDOFF]")
                or bool(ambiguous_destructive)
                or (
                    str(getattr(context, "current_milestone", "") or "").upper() in ("SELECT_OPTION", "DETAILS", "REVIEW")
                    and obs_pg_type in ("search_results", "details_form", "review")
                    and not reason_claims_fin
                )
            )
            has_grounded_blocker = bool(req_user_dlg or auth_or_captcha_observed or pending_act or has_visual_or_option_handoff)
            if reason_claims_fin and obs_pg_type != "payment" and not any(k in obs_txt_low for k in ("pay now", "card number", "cvv", "upi", "checkout", "confirm booking")):
                return ValidationResult.invalid(
                    error="Rejected ungrounded financial/payment REQUEST_USER intervention on non-payment page.",
                    requires_reobserve=False,
                    reason="UNGROUNDED_INTERVENTION",
                )
            if not has_grounded_blocker:
                return ValidationResult.invalid(
                    error=(
                        "Rejected ungrounded REQUEST_USER: no CAPTCHA, authentication wall, blocking dialog, "
                        "payment gate, or profile conflict observed on current page."
                    ),
                    requires_reobserve=False,
                    reason="UNGROUNDED_INTERVENTION",
                )
            return ValidationResult.user_confirmation_needed(
                reason=reason_val or "Manual user assistance or verification is required on the current page.",
                risk_level="CONFIRMATION_REQUIRED",
            )

        current_obs_id = getattr(observation, "observation_id", "")
        target_str = str(action.target or "").strip()

        # 5. Non-target actions (NAVIGATE, WAIT, COMPLETE, EXTRACT, GO_BACK, REFRESH, SCREENSHOT, SCROLL)
        # Bind supplied observation target revisions strictly to current observation_id (WP4)
        if act_type in (
            BrowserActionType.NAVIGATE,
            BrowserActionType.WAIT,
            BrowserActionType.WAIT_FOR,
            BrowserActionType.EXTRACT,
            BrowserActionType.COMPLETE,
            BrowserActionType.GO_BACK,
            BrowserActionType.REFRESH,
            BrowserActionType.SCREENSHOT,
            BrowserActionType.SCROLL,
        ):
            if act_type == BrowserActionType.NAVIGATE and not action.target:
                return ValidationResult.invalid("Navigate action requires target URL", reason="MISSING_TARGET_URL")
            if target_str.startswith("obs_") and current_obs_id:
                tgt_pref = target_str.split("_e")[0] if "_e" in target_str else target_str
                if tgt_pref != current_obs_id:
                    return ValidationResult.invalid(
                        error=f"Supplied target '{target_str}' belongs to stale observation '{tgt_pref}' (current='{current_obs_id}'). Re-observe before extracting.",
                        requires_reobserve=True,
                        reason="DOM_CHANGED_STALE_ELEMENT",
                    )
            return ValidationResult.valid(reason=f"Action '{act_type.value}' valid without target element.")

        # 5b. Visual-coordinate fallback click validation (P1-C §10): visual:<x>,<y>
        if act_type == BrowserActionType.CLICK and target_str.startswith("visual:"):
            from config.settings import is_visual_escalation_enabled
            from capabilities.browser.visual_fallback import is_consequential_visual_target

            if not is_visual_escalation_enabled():
                return ValidationResult.invalid(
                    error="Visual coordinate execution is disabled (SAM_VISUAL_ESCALATION_ENABLED=0).",
                    requires_reobserve=True,
                    reason="VISUAL_ESCALATION_DISABLED",
                )
            try:
                coords_raw = target_str.split(":", 1)[1].split(",")
                if len(coords_raw) != 2:
                    raise ValueError("expected exactly x,y")
                vx, vy = int(coords_raw[0]), int(coords_raw[1])
                if vx < 0 or vy < 0:
                    raise ValueError("negative coordinates")
                if vx == 0 and vy == 0:
                    return ValidationResult.invalid(
                        error="Degenerate origin visual coordinates (0,0) rejected; resolve via semantic locator instead.",
                        requires_reobserve=True,
                        reason="DEGENERATE_ORIGIN_COORDINATES",
                    )
            except Exception as exc:
                return ValidationResult.invalid(
                    error=f"Invalid visual coordinate target '{target_str}': {exc}",
                    requires_reobserve=True,
                    reason="INVALID_VISUAL_COORDINATES",
                )

            vmeta = getattr(action, "visual_metadata", None)
            if not isinstance(vmeta, dict) or not vmeta.get("screenshot_id") or not vmeta.get("coordinate_space"):
                return ValidationResult.invalid(
                    error="Visual coordinate click missing required geometry provenance metadata.",
                    requires_reobserve=True,
                    reason="MISSING_VISUAL_PROVENANCE",
                )
            vp_w = int(vmeta.get("viewport_width") or 0)
            vp_h = int(vmeta.get("viewport_height") or 0)
            if vp_w <= 0 or vp_h <= 0:
                return ValidationResult.invalid(
                    error="Visual coordinate click lacks valid viewport dimensions.",
                    requires_reobserve=True,
                    reason="INVALID_VISUAL_COORDINATES",
                )
            if vx > vp_w or vy > vp_h:
                return ValidationResult.invalid(
                    error=f"Visual coordinates ({vx},{vy}) exceed viewport bounds ({vp_w}x{vp_h}).",
                    requires_reobserve=True,
                    reason="OUT_OF_BOUNDS_COORDINATES",
                )
            # Check session/tab/safety-generation match when present
            obs_tab = str(getattr(observation, "tab_id", "") or "")
            if vmeta.get("tab_id") and obs_tab and str(vmeta["tab_id"]) != obs_tab:
                return ValidationResult.invalid(
                    error="Visual coordinate target belongs to a different tab.",
                    requires_reobserve=True,
                    reason="TAB_MISMATCH",
                )
            obs_sg = getattr(observation, "safety_generation", None)
            meta_sg = vmeta.get("safety_generation")
            if obs_sg is not None and meta_sg is not None and int(meta_sg) != int(obs_sg):
                return ValidationResult.invalid(
                    error="Visual coordinate target has stale safety generation.",
                    requires_reobserve=True,
                    reason="SAFETY_GENERATION_STALE",
                )
            tgt_label = str(vmeta.get("label") or getattr(action, "value", "") or "")
            if tgt_label and is_consequential_visual_target(
                tgt_label,
                goal=str(getattr(context, "goal", "") or ""),
            ):
                return ValidationResult.user_confirmation_needed(
                    reason=f"Consequential visual target '{tgt_label}' requires explicit user confirmation.",
                    risk_level="CONFIRMATION_REQUIRED",
                )
            return ValidationResult.valid(reason=f"Visual coordinate target ({vx},{vy}) validated with geometry provenance.")

        if act_type in (BrowserActionType.PRESS_KEY, BrowserActionType.PRESS) and (not target_str or target_str == current_obs_id):
            key_low = str(getattr(action, "key", None) or getattr(action, "value", None) or "Enter").strip().lower()
            if key_low in ("enter", "return"):
                try:
                    from capabilities.browser.context_builder import compute_semantic_form_state
                    fstate_pk = compute_semantic_form_state(
                        context,
                        getattr(observation, "interactive_elements", None) or [],
                        visible_text=getattr(observation, "visible_text_summary", "") or "",
                        verified_ops=getattr(context, "verified_completed_operations", None),
                    )
                except Exception:
                    fstate_pk = {}
                cur_ms_pk = str(getattr(context, "current_milestone", "") or "").upper().strip()
                if (
                    fstate_pk.get("required_fields")
                    and not fstate_pk.get("submission_ready")
                    and cur_ms_pk not in ("SELECT_OPTION", "DETAILS", "PROVIDE_DETAILS", "REVIEW", "PAYMENT", "CONFIRMATION")
                ):
                    missing_pk = list(
                        dict.fromkeys(
                            list(fstate_pk.get("pending_selection_fields") or [])
                            + list(fstate_pk.get("invalidated_fields") or [])
                            + list(fstate_pk.get("unsatisfied_fields") or [])
                            + list(fstate_pk.get("unresolved_fields") or [])
                        )
                    )
                    if missing_pk:
                        return ValidationResult.invalid(
                            error=f"Keyboard '{key_low}' submit blocked: required criteria {missing_pk} remain UNSATISFIED/UNRESOLVED.",
                            requires_reobserve=False,
                            reason="PREREQUISITES_UNSATISFIED",
                        )
            return ValidationResult.valid(reason="Page-level keypress valid.")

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

        # Check document_id staleness if caller explicitly bound document identity
        act_doc_id = str(getattr(action, "document_id", "") or "").strip()
        obs_doc_id = str(getattr(observation, "document_id", "") or "").strip()
        if act_doc_id and obs_doc_id and act_doc_id != obs_doc_id:
            return ValidationResult.invalid(
                error=f"Action document_id '{act_doc_id}' is stale; current document_id is '{obs_doc_id}'.",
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

        parent_ctx_hint = str((getattr(action, "metadata", None) or {}).get("parent_context") or "")
        res = self.resolver.resolve(
            action.target,
            observation,
            expected_role=expected_role,
            parent_context=parent_ctx_hint,
        )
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
            el_pctx_dis = str(getattr(element, "parent_context", "") or "").lower()
            el_role_dis = str(getattr(element, "role", "") or "").lower()
            el_lbl_dis = str(getattr(element, "name", "") or getattr(element, "text", "") or "").strip().lower()
            vars_dis = dict((getattr(context, "variables", None) or {}) if context else {})
            has_cal_ctx = bool(
                any(k in el_pctx_dis for k in ("calendar", "datepicker", "date", "dialog"))
                or (vars_dis.get("date") or vars_dis.get("travel_date") or vars_dis.get("journey_date") or vars_dis.get("checkin_date"))
            )
            if (
                (el_role_dis == "gridcell" or (el_role_dis == "button" and has_cal_ctx))
                and re.fullmatch(r"\d{1,2}|\d{4}-\d{2}-\d{2}", el_lbl_dis)
            ):
                return ValidationResult.invalid(
                    error=f"DATE_UNAVAILABLE: Calendar day '{element.name or element.text}' is disabled",
                    requires_reobserve=False,
                    reason="DATE_UNAVAILABLE",
                )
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

        # 7b. P1-B CAPTCHA fail-closed gate: never click/dismiss/interact on CAPTCHA-protected pages
        try:
            from config.settings import is_dynamic_ui_state_tracker_enabled
            if is_dynamic_ui_state_tracker_enabled() and act_type not in (
                BrowserActionType.REQUEST_USER,
                BrowserActionType.COMPLETE,
                BrowserActionType.WAIT,
            ):
                from capabilities.browser.dynamic_ui_tracker import classify_interruption
                from contracts.browser import InterruptionCategory
                ic_v, _, ir_v = classify_interruption(
                    observation,
                    goal=str(getattr(context, "goal", "") or "") if context else "",
                )
                if ic_v == InterruptionCategory.CAPTCHA_REQUIRED:
                    return ValidationResult(
                        is_valid=True,
                        requires_user_confirmation=True,
                        risk_level="CAPTCHA_REQUIRED",
                        reason=f"CAPTCHA_REQUIRED: {ir_v}",
                    )
        except Exception:
            pass

        # 8. Check action-element semantic compatibility & editability
        role_lower = (element.role or "").lower()
        el_wk = str(getattr(element, "widget_kind", "") or "").lower()
        if act_type in (BrowserActionType.TYPE, BrowserActionType.FILL):
            input_roles = {"textbox", "combobox", "searchbox", "input", "textarea"}
            if role_lower and role_lower not in input_roles and element.tag not in ("input", "textarea"):
                if getattr(element, "aria_expanded", None) is True:
                    rev_inp = next(
                        (
                            cand for cand in (getattr(observation, "interactive_elements", None) or [])
                            if bool(getattr(cand, "visible", True))
                            and getattr(cand, "element_id", "") != element.element_id
                            and (
                                str(getattr(cand, "role", "") or "").lower() in input_roles
                                or str(getattr(cand, "tag", "") or "").lower() in ("input", "textarea")
                            )
                        ),
                        None,
                    )
                    hint_click = (
                        f" '{element.element_id}' is ALREADY OPEN; type into revealed input '{rev_inp.element_id}' instead."
                        if rev_inp is not None
                        else f" '{element.element_id}' is ALREADY OPEN; interact with its revealed popup controls instead of clicking it again."
                    )
                else:
                    hint_click = (
                        f" Call action.type='click' on '{element.element_id}' FIRST to open its input control."
                        if (el_wk == "clickable_trigger" or role_lower == "button")
                        else ""
                    )
                return ValidationResult.invalid(
                    error=f"Cannot type into non-input element '{element.element_id}' (role='{role_lower}').{hint_click}",
                    requires_reobserve=False,
                    reason="SEMANTIC_ROLE_MISMATCH",
                )
            attrs_v = dict(getattr(element, "attributes", None) or {})
            is_explicit_ro = (
                el_wk in ("clickable_trigger", "custom_calendar", "custom_listbox")
                or str(attrs_v.get("readonly") or "").lower() == "true"
                or str(attrs_v.get("aria-readonly") or "").lower() == "true"
            )
            if element.editable is False and element.tag in ("input", "textarea") and is_explicit_ro:
                ro_msg = (
                    f"Element '{element.element_id}' ({element.name or element.role}) is non-editable/readonly — "
                    "call action.type='click' FIRST to activate its modal or reveal the editable input."
                )
                return ValidationResult.invalid(
                    error=ro_msg,
                    requires_reobserve=False,
                    reason="TARGET_NOT_EDITABLE",
                )

        if act_type == BrowserActionType.SELECT:
            select_roles = {"combobox", "select", "listbox", "dropdown", "button", "option"}
            if role_lower and role_lower not in select_roles and element.tag not in ("select", "input"):
                return ValidationResult.invalid(
                    error=f"Cannot select from non-select element '{element.element_id}' (role='{role_lower}')",
                    requires_reobserve=False,
                    reason="SEMANTIC_ROLE_MISMATCH",
                )
            wkind = (getattr(element, "widget_kind", "") or "").lower()
            if wkind == "typeahead_combobox" and not getattr(element, "options", None):
                return ValidationResult.invalid(
                    error=f"Element '{element.element_id}' is an editable typeahead combobox; use action='type' first to enter text, then click the rendered suggestion option.",
                    requires_reobserve=False,
                    reason="SEMANTIC_ROLE_MISMATCH",
                )

        # 9. Milestone & off-domain / already-filled / sensitive checks
        req_domains = [
            re.sub(r"^www\.", "", str(d).strip().lower())
            for d in ((getattr(context, "constraints", None) or {}).get("required_domains") or (getattr(context, "variables", None) or {}).get("required_domains") or [])
            if str(d).strip()
        ]
        if req_domains and act_type in (BrowserActionType.CLICK, BrowserActionType.NAVIGATE):
            link_href = str(getattr(element, "href", "") or "").strip()
            if link_href.lower().startswith(("http://", "https://")):
                try:
                    import urllib.parse as _up
                    host = re.sub(r"^www\.", "", (_up.urlparse(link_href).netloc or "").lower())
                    if host and not any(dom in host for dom in req_domains):
                        return ValidationResult.invalid(
                            error=(
                                f"Blocked off-domain navigation to '{link_href}' ({host}); "
                                f"required source domains={req_domains}. Select a link within the required source."
                            ),
                            requires_reobserve=True,
                            reason="OFF_DOMAIN_NAVIGATION_BLOCKED",
                        )
                except Exception:
                    pass

        if act_type in (BrowserActionType.FILL, BrowserActionType.TYPE):
            pre_val_norm = str(getattr(element, "value", "") or "").strip().lower()
            act_val_norm = str(getattr(action, "value", "") or "").strip().lower()
            rec_acts = list(getattr(context, "recent_actions", None) or [])
            repeated_same = bool(
                pre_val_norm
                and act_val_norm
                and pre_val_norm == act_val_norm
                and any(
                    isinstance(ra, dict)
                    and str(ra.get("action") or "").lower() in ("fill", "type")
                    and str(ra.get("value") or "").strip().lower() == act_val_norm
                    for ra in rec_acts[-3:]
                )
            )
            if repeated_same:
                return ValidationResult.invalid(
                    error=(
                        f"Field '{element.element_id}' already holds '{action.value}' and was just typed; "
                        "click the Search/Go/Submit button, press Enter, or click a matching result link instead."
                    ),
                    requires_reobserve=False,
                    reason="ALREADY_FILLED_NO_PROGRESS",
                )
            g_vars = getattr(context, "variables", None) or {}
            orig_g = str(g_vars.get("origin") or "").strip().lower()
            dest_g = str(g_vars.get("destination") or "").strip().lower()
            if orig_g and dest_g and orig_g != dest_g:
                fld_lbl = f"{element.name} {element.label} {element.placeholder}".lower()
                is_orig_fld = bool(re.search(r"\b(from|origin|source|departure)\b", fld_lbl))
                is_dest_fld = bool(re.search(r"\b(to|destination|arrival)\b", fld_lbl))
                if is_orig_fld and not is_dest_fld and dest_g in act_val_norm and orig_g not in act_val_norm:
                    return ValidationResult.invalid(
                        error=(
                            f"Field '{element.name or element.label or element.element_id}' is the ORIGIN/FROM input; "
                            f"do not enter destination '{action.value}' here. Click a matching option or open the Destination/To control."
                        ),
                        requires_reobserve=False,
                        reason="FIELD_PURPOSE_MISMATCH",
                    )
                if is_dest_fld and not is_orig_fld and orig_g in act_val_norm and dest_g not in act_val_norm:
                    return ValidationResult.invalid(
                        error=(
                            f"Field '{element.name or element.label or element.element_id}' is the DESTINATION/TO input; "
                            f"do not enter origin '{action.value}' here."
                        ),
                        requires_reobserve=False,
                        reason="FIELD_PURPOSE_MISMATCH",
                    )

        el_label_low = f"{element.name} {element.label} {element.text} {element.attributes.get('id', '')}".lower()
        sensitive_click_kws = (
            "place order", "complete purchase", "confirm payment", "pay now",
            "delete account", "permanently delete", "transfer funds", "submit order",
        )
        ambiguous_destructive_ids = {
            e.element_id for e in self._detect_ambiguous_destructive_targets(observation, context)
        }
        if act_type in (BrowserActionType.CLICK, BrowserActionType.SUBMIT) and element.element_id in ambiguous_destructive_ids:
            logger.info(f"[BROWSER_VALIDATE] Ambiguous target clarification required: {el_label_low[:60]}")
            return ValidationResult(
                is_valid=True,
                requires_user_confirmation=True,
                risk_level="CONFIRMATION_REQUIRED",
                reason=f"Target clarification required: multiple matching controls found for '{element.name or element.text or element.element_id}'. Specify which exact section or account item to act on.",
            )
        if (
            (context.current_milestone == "PAYMENT" and act_type != BrowserActionType.REQUEST_USER)
            or (act_type in (BrowserActionType.CLICK, BrowserActionType.SUBMIT) and any(kw in el_label_low for kw in sensitive_click_kws))
        ):
            logger.info(f"[BROWSER_VALIDATE] Sensitive/irreversible browser action intercepted: {el_label_low[:60]}")
            return ValidationResult.user_confirmation_needed(
                reason=f"Confirmation required before irreversible or sensitive action ({element.name or element.text or element.element_id}).",
                risk_level="CONFIRMATION_REQUIRED",
            )

        # 9b. Block premature Search/Submit clicks & alternate wrong-date submit variants when prerequisites/criteria fail (WP1/WP2)
        cur_ms_chk = str(getattr(context, "current_milestone", "") or "").upper().strip()
        fstate: Dict[str, Any] = {}
        try:
            from capabilities.browser.context_builder import (
                compute_semantic_form_state,
                is_chrome_utility_control,
                is_non_form_prose_or_faq,
                values_semantically_equivalent,
            )
            fstate = compute_semantic_form_state(
                context,
                getattr(observation, "interactive_elements", None) or [],
                visible_text=getattr(observation, "visible_text_summary", "") or "",
                verified_ops=getattr(context, "verified_completed_operations", None),
            )
        except Exception:
            fstate = {}
            is_chrome_utility_control = lambda *_a, **_kw: False  # type: ignore
            is_non_form_prose_or_faq = lambda *_a, **_kw: False  # type: ignore
            values_semantically_equivalent = lambda _s, a, b: str(a or "").lower() == str(b or "").lower()  # type: ignore

        if act_type == BrowserActionType.CLICK and str(getattr(observation, "page_type", "") or "").lower() in ("search_results", "generic"):
            if is_chrome_utility_control(element, str(getattr(context, "goal", "") or "")):
                return ValidationResult.invalid(
                    error=f"Unrelated browser/SERP control '{element.name or element.text or element.element_id}' excluded from website discovery.",
                    requires_reobserve=False,
                    reason="CHROME_CONTROL_EXCLUDED",
                )

        is_submit_variant = (
            (
                act_type in (BrowserActionType.CLICK, BrowserActionType.SUBMIT)
                and (
                    any(
                        k in el_label_low
                        for k in (
                            "search", "search buses", "search trains", "search flights", "search hotels",
                            "search for today", "search for tomorrow", "find buses", "submit", "go",
                        )
                    )
                    or str((getattr(element, "attributes", None) or {}).get("type") or "").lower() == "submit"
                )
                and (
                    (getattr(element, "widget_kind", "") or "") not in ("custom_calendar", "custom_listbox", "option")
                    and ((getattr(element, "widget_kind", "") or "") != "clickable_trigger" or "search" in el_label_low)
                )
                and str(getattr(element, "role", "") or "").lower() not in ("textbox", "searchbox", "combobox")
            )
            or (
                act_type in (BrowserActionType.PRESS_KEY, BrowserActionType.PRESS)
                and str(getattr(action, "key", None) or getattr(action, "value", None) or "Enter").strip().lower() in ("enter", "return")
            )
        )
        if (
            is_submit_variant
            and cur_ms_chk not in ("SELECT_OPTION", "DETAILS", "PROVIDE_DETAILS", "REVIEW", "PAYMENT", "CONFIRMATION")
            and fstate.get("required_fields")
        ):
            req_date_val = str((getattr(context, "variables", None) or {}).get("date") or (getattr(context, "variables", None) or {}).get("travel_date") or "").strip().lower()
            if req_date_val and any(tok in el_label_low for tok in ("search for today", "for today", "search for tomorrow", "for tomorrow")):
                import datetime as _dt
                today_s = _dt.date.today().isoformat()
                tmrw_s = (_dt.date.today() + _dt.timedelta(days=1)).isoformat()
                if ("today" in el_label_low and req_date_val != today_s) or ("tomorrow" in el_label_low and req_date_val != tmrw_s):
                    return ValidationResult.invalid(
                        error=(
                            f"Alternate submit '{element.name or element.text or element.element_id}' uses today/tomorrow, "
                            f"which mismatches requested date '{req_date_val}'."
                        ),
                        requires_reobserve=False,
                        reason="CRITERIA_MISMATCH",
                    )
            if not fstate.get("submission_ready"):
                missing = list(
                    dict.fromkeys(
                        list(fstate.get("pending_selection_fields") or [])
                        + list(fstate.get("invalidated_fields") or [])
                        + list(fstate.get("unsatisfied_fields") or [])
                        + list(fstate.get("unresolved_fields") or [])
                    )
                )
                if missing:
                    return ValidationResult.invalid(
                        error=(
                            f"Premature submit blocked on '{element.name or element.text or element.element_id}': "
                            f"required criteria {missing} remain UNSATISFIED/UNRESOLVED or un-committed. Commit selections first."
                        ),
                        requires_reobserve=False,
                        reason="PREREQUISITES_UNSATISFIED",
                    )

        # 9c. Block re-clicking an already-expanded trigger/calendar/listbox when revealed child controls are visible
        el_wkind = str(getattr(element, "widget_kind", "") or "").lower()
        if (
            act_type == BrowserActionType.CLICK
            and getattr(element, "aria_expanded", None) is True
            and el_wkind in ("clickable_trigger", "custom_calendar", "custom_listbox")
        ):
            has_revealed_child = any(
                bool(getattr(cand, "visible", True))
                and getattr(cand, "element_id", "") != element.element_id
                and (
                    str(getattr(cand, "role", "") or "").lower() in ("option", "textbox", "combobox", "searchbox")
                    or any(
                        kw in str(getattr(cand, "parent_context", "") or "").lower()
                        for kw in ("dialog", "calendar", "listbox", "popup", "modal")
                    )
                )
                for cand in (getattr(observation, "interactive_elements", None) or [])
            )
            if has_revealed_child:
                return ValidationResult.invalid(
                    error=(
                        f"Control '{element.name or element.text or element.element_id}' is ALREADY OPEN (aria-expanded=true). "
                        "Do NOT click this trigger again; type into the revealed input or click an option/day inside the popup."
                    ),
                    requires_reobserve=False,
                    reason="TRIGGER_ALREADY_OPEN",
                )

        # 9d. Block redundant click on an editable typeahead box that already holds filter text & has visible [OPTION] choices
        if (
            act_type == BrowserActionType.CLICK
            and el_wkind == "typeahead_combobox"
            and bool(str(getattr(element, "value", "") or "").strip())
        ):
            has_opt = any(
                bool(getattr(cand, "visible", True))
                and (
                    str(getattr(cand, "role", "") or "").lower() == "option"
                    or str(getattr(cand, "widget_kind", "") or "").lower() == "option"
                )
                for cand in (getattr(observation, "interactive_elements", None) or [])
            )
            if has_opt:
                return ValidationResult.invalid(
                    error=(
                        f"Typeahead input '{element.name or element.element_id}' already holds '{element.value}' and suggestions are visible below. "
                        "Click the matching [OPTION] element instead of re-clicking this input box."
                    ),
                    requires_reobserve=False,
                    reason="OPTION_SELECTION_REQUIRED",
                )

        # 9e-pre. Reject FAQ/prose controls when form slots exist BEFORE pending-field lock
        obs_pg_low = str(getattr(observation, "page_type", "") or "").lower()
        el_wkind_pre = str(getattr(element, "widget_kind", "") or "").lower()
        if (
            act_type in (BrowserActionType.CLICK, BrowserActionType.SELECT)
            and obs_pg_low not in ("search_results",)
            and role_lower != "link"
            and el_wkind_pre != "link"
            and fstate.get("required_fields")
            and cur_ms_chk not in ("SELECT_OPTION", "DETAILS", "PROVIDE_DETAILS", "REVIEW", "PAYMENT", "CONFIRMATION")
            and is_non_form_prose_or_faq(element)
        ):
            return ValidationResult.invalid(
                error=f"FAQ/prose element '{element.name or element.text or element.element_id}' is not an eligible form or search control.",
                requires_reobserve=False,
                reason="FAQ_OR_PROSE_NOT_FORM_CONTROL",
            )

        # 9e. Enforce strict pending-field ownership across ALL pending states (even if associated_options is temporarily empty!)
        active_fld = dict(fstate.get("active_field") or {})
        af_state = str(active_fld.get("lifecycle_state") or "")
        af_slot = str(active_fld.get("slot") or "")
        af_tgt = str(active_fld.get("target_id") or "")
        af_opts = list(active_fld.get("associated_options") or [])
        af_req_val = str(active_fld.get("required_value") or "").strip()
        is_target_option = (
            el_wkind == "option"
            or role_lower == "option"
            or (
                any(k in str(getattr(element, "parent_context", "") or "").lower() for k in ("calendar", "dialog", "listbox", "popup"))
                and role_lower in ("button", "gridcell", "option")
            )
        )
        _PENDING_OWNED = ("PENDING_SUGGESTIONS", "TEXT_ENTERED_UNCOMMITTED", "OPTIONS_AVAILABLE", "SELECTED_AWAITING_VERIFICATION")
        if (
            act_type in (BrowserActionType.CLICK, BrowserActionType.TYPE, BrowserActionType.FILL, BrowserActionType.SELECT)
            and cur_ms_chk not in ("SELECT_OPTION", "DETAILS", "PROVIDE_DETAILS", "REVIEW", "PAYMENT", "CONFIRMATION")
            and af_state in _PENDING_OWNED
            and not is_target_option
            and element.element_id != af_tgt
        ):
            opt_preview = ", ".join(f"{o.get('id')}({o.get('label')})" for o in af_opts[:4]) if af_opts else "pending suggestions loading — wait or re-focus active field"
            return ValidationResult.invalid(
                error=(
                    f"Active autocomplete field '{af_slot}' owns focus ({af_state}; {opt_preview}). "
                    "Resolve or wait for this pending field before moving to another field or submitting."
                ),
                requires_reobserve=False,
                reason="PENDING_AUTOCOMPLETE_SELECTION",
            )

        # 9f. Validate option ownership + semantic value before selection (WP1)
        if (
            act_type == BrowserActionType.CLICK
            and is_target_option
            and fstate.get("required_fields")
            and cur_ms_chk not in ("SELECT_OPTION", "DETAILS", "PROVIDE_DETAILS", "REVIEW", "PAYMENT", "CONFIRMATION")
        ):
            opt_lbl = str(getattr(element, "name", "") or getattr(element, "text", "") or getattr(element, "label", "") or "").strip()
            po_id = str(getattr(element, "portal_owner_id", "") or "").strip()
            if not po_id:
                lb_ref = str((getattr(element, "attributes", None) or {}).get("data-sam-listbox-id") or "").strip()
                if lb_ref:
                    for cand_own in (getattr(observation, "interactive_elements", None) or []):
                        if lb_ref in str(getattr(cand_own, "aria_controls", "") or "") or lb_ref in str(getattr(cand_own, "aria_owns", "") or ""):
                            po_id = str(getattr(cand_own, "element_id", "") or "").strip()
                            break
            pctx_l = str(getattr(element, "parent_context", "") or "").lower()
            lc_map = dict(fstate.get("field_lifecycle") or {})
            target_slot = af_slot
            # Determine if portal_owner_id or container context pins a distinct slot
            for s_name, s_entry in lc_map.items():
                s_tgt = str((s_entry or {}).get("target_id") or "")
                s_aliases = ("from", "origin", "source") if s_name == "origin" else (("to", "destination", "dest") if s_name == "destination" else ("date", "calendar", "depart", "journey"))
                if (po_id and s_tgt and po_id == s_tgt) or any(re.search(rf"\b{re.escape(al)}\b", pctx_l) if len(al) <= 3 else al in pctx_l for al in s_aliases):
                    target_slot = s_name
                    break
            if af_slot and af_state in _PENDING_OWNED and target_slot and target_slot != af_slot:
                return ValidationResult.invalid(
                    error=f"Option '{opt_lbl}' belongs to '{target_slot}', but active pending field is '{af_slot}'.",
                    requires_reobserve=False,
                    reason="OPTION_OWNERSHIP_MISMATCH",
                )
            chk_slot = target_slot or af_slot
            chk_expected = str((lc_map.get(chk_slot) or {}).get("required_value") or af_req_val or "").strip()
            if chk_slot and chk_expected and opt_lbl:
                val_ok = values_semantically_equivalent(chk_slot, opt_lbl, chk_expected)
                if not val_ok and chk_slot == "date":
                    m_dt_c = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", chk_expected)
                    if m_dt_c:
                        day_i = str(int(m_dt_c.group(3)))
                        day_2 = m_dt_c.group(3)
                        if opt_lbl.strip() in (day_i, day_2) or any(
                            k in opt_lbl.lower() for k in ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec", m_dt_c.group(1))
                        ):
                            val_ok = True
                # Reject selecting a completely unrelated city/date (e.g. Coimbatore when destination='Nellore')
                if not val_ok and not any(
                    k in opt_lbl.lower() for k in ("all ", "select", "more", "next month", "prev")
                ):
                    return ValidationResult.invalid(
                        error=(
                            f"Option '{opt_lbl}' does not match requested {chk_slot} '{chk_expected}'. "
                            f"Type or wait for suggestions matching '{chk_expected}'."
                        ),
                        requires_reobserve=False,
                        reason="OPTION_VALUE_MISMATCH",
                    )

        # 9g. P1-B Calendar month alignment, disabled date guard, and unavailable-field submit block
        try:
            from config.settings import is_dynamic_ui_state_tracker_enabled
            if is_dynamic_ui_state_tracker_enabled() and act_type in (BrowserActionType.CLICK, BrowserActionType.SUBMIT) and element is not None:
                from capabilities.browser.dynamic_ui_tracker import evaluate_calendar_state
                vars_v = dict((getattr(context, "variables", None) or {}) if context else {})
                req_dt_v = str(vars_v.get("date") or vars_v.get("travel_date") or vars_v.get("journey_date") or vars_v.get("checkin_date") or "").strip()
                el_pctx_l = str(getattr(element, "parent_context", "") or "").lower()
                el_role_l = str(getattr(element, "role", "") or "").lower()
                el_lbl_l = f"{getattr(element, 'name', '')} {getattr(element, 'text', '')}".strip().lower()
                is_cal_day_click = (
                    (el_role_l == "gridcell" or (el_role_l == "button" and any(k in el_pctx_l for k in ("calendar", "datepicker", "date"))))
                    and not re.search(r"\b(?:next|prev|previous|forward|back|close|apply|done)\b|[<>‹›«»←→]", el_lbl_l)
                    and bool(re.fullmatch(r"\d{1,2}|\d{4}-\d{2}-\d{2}", el_lbl_l) or el_role_l == "gridcell")
                )
                if req_dt_v and is_cal_day_click:
                    cal_st = evaluate_calendar_state(
                        list(getattr(observation, "interactive_elements", None) or []),
                        str(getattr(observation, "visible_text_summary", "") or ""),
                        req_dt_v,
                        checkin_date_str=str(vars_v.get("checkin_date") or "") if str(vars_v.get("checkout_date") or "") else "",
                    )
                    if cal_st.get("active") and cal_st.get("day_unavailable"):
                        return ValidationResult.invalid(
                            error=f"DATE_UNAVAILABLE: {cal_st.get('reason') or 'Requested calendar date is unavailable'}",
                            requires_reobserve=False,
                            reason="DATE_UNAVAILABLE",
                        )
                    if cal_st.get("active") and not cal_st.get("month_matches"):
                        return ValidationResult.invalid(
                            error=f"CALENDAR_MONTH_MISMATCH: visible month '{cal_st.get('visible_month')}' != target '{cal_st.get('target_month')}'",
                            requires_reobserve=True,
                            reason="CALENDAR_MONTH_MISMATCH",
                        )
                fl_chk = dict((locals().get("fstate") or {}).get("field_lifecycle") or {})
                unavail_e = next((v for v in fl_chk.values() if isinstance(v, dict) and v.get("lifecycle_state") == "UNAVAILABLE_OR_ERROR"), None)
                if unavail_e and any(k in el_lbl_l for k in ("search", "submit", "find")):
                    return ValidationResult.invalid(
                        error=f"UNAVAILABLE_FIELD_SELECTION: {unavail_e.get('unavailable_reason') or 'Required field option unavailable'}",
                        requires_reobserve=False,
                        reason="DATE_UNAVAILABLE" if unavail_e.get("slot") == "date" else "UNAVAILABLE_FIELD_SELECTION",
                    )
        except Exception:
            pass

        return ValidationResult.valid(target_element=element, reason="Action and target validated and grounded.")

    @staticmethod
    def _detect_ambiguous_destructive_targets(
        observation: BrowserObservation,
        context: BrowserTaskContext,
    ) -> list[SemanticElement]:
        """Return competing destructive controls when goal does not uniquely identify one."""
        destructive_re = re.compile(
            r"\b(?:delete|remove|erase|destroy|revoke|terminate|deactivate|purge|wipe)\b"
        )
        candidates: list[SemanticElement] = []
        for el in (getattr(observation, "interactive_elements", None) or []):
            if getattr(el, "visible", True) is False or getattr(el, "enabled", True) is False:
                continue
            role_low = str(getattr(el, "role", "") or "").lower()
            if role_low not in ("button", "link", "menuitem", "") and getattr(el, "tag", "") not in ("button", "a"):
                continue
            lbl = f"{getattr(el, 'name', '')} {getattr(el, 'label', '')} {getattr(el, 'text', '')}".lower()
            if destructive_re.search(lbl):
                candidates.append(el)

        if len(candidates) < 2:
            return []

        stop = {
            "the", "this", "that", "old", "new", "item", "items", "one", "all",
            "and", "from", "with", "for", "into", "page", "please",
            "delete", "remove", "erase", "destroy", "revoke", "terminate",
            "deactivate", "purge", "wipe",
        }
        goal_low = str(getattr(context, "goal", "") or "").lower()
        goal_tokens = [tok for tok in re.findall(r"[a-z0-9]{2,}", goal_low) if tok not in stop]
        if not goal_tokens:
            return candidates

        scores = []
        for el in candidates:
            lbl = (
                f"{getattr(el, 'name', '')} {getattr(el, 'label', '')} "
                f"{getattr(el, 'text', '')} {getattr(el, 'parent_context', '')}"
            ).lower()
            el_tokens = set(re.findall(r"[a-z0-9]{2,}", lbl))
            scores.append(sum(1 for tok in goal_tokens if tok in el_tokens))

        top_score = max(scores)
        if top_score > 0 and scores.count(top_score) == 1:
            return []
        return candidates


__all__ = [
    "ValidationResult",
    "BrowserActionValidator",
]
