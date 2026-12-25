"""
Modular Decision Engine and Multi-Provider Substrate for Browser Automation.
capabilities/browser/decision_engine.py

Architecture:
BrowserDecisionEngine
    ├── DeterministicDecisionProvider (Deterministic-first reasoning)
    ├── LayaDecisionProvider (Local System-1 browser decision model)
    ├── SemanticDecisionProvider (Heuristic semantic matcher)
    └── LLMDecisionProvider (Large LLM escalation via AI Gateway)

Routing Cascade:
DETERMINISTIC
    ↓ if ambiguous / unhandled form state
LAYA (Local decision head: picks operation + target with calibrated confidence)
    ↓ if low confidence / unsupported state / Laya unavailable
LARGE LLM (Grounded schema-enforced prompt via LLMGateway)
    ↓
REQUEST_USER (Payment, OTP, CAPTCHA, ambiguous user choice)
"""

from __future__ import annotations

import os
import re
import time
import json
import hashlib
import urllib.parse
from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Any, Tuple

from logs.logger import logger
from contracts.browser import (
    BrowserAction,
    BrowserActionType,
    BrowserDecision,
)
from capabilities.browser.context_builder import (
    BrowserDecisionContext,
    BrowserDecisionPromptBuilder,
    assess_browser_privacy,
    redact_browser_text,
)

_SHARED_LOCAL_QWEN_RUNTIME: Optional[Any] = None


def _get_shared_local_qwen_runtime() -> Optional[Any]:
    """Lazily initializes/returns OpenVINO Qwen3-4B-Instruct-2507 runtime if artifacts exist and allowed."""
    global _SHARED_LOCAL_QWEN_RUNTIME
    if os.getenv("TESTING") == "1" and os.getenv("SAM_ALLOW_REAL_LOCAL_MODEL") != "1":
        return None
    try:
        from config.settings import is_external_local_endpoint_enabled
        if is_external_local_endpoint_enabled():
            return None
    except Exception:
        pass
    if _SHARED_LOCAL_QWEN_RUNTIME is not None and _SHARED_LOCAL_QWEN_RUNTIME.is_ready():
        return _SHARED_LOCAL_QWEN_RUNTIME
    try:
        from interaction.voice.local_conversation_runtime import LocalConversationRuntime
        import os as _os
        inst = LocalConversationRuntime.get_instance()
        if inst is not None and inst.is_ready():
            _SHARED_LOCAL_QWEN_RUNTIME = inst
            return _SHARED_LOCAL_QWEN_RUNTIME
        model_dir = _os.path.join(_os.getcwd(), "models", "conversation", "qwen3-4b-instruct-2507-int4-ov")
        if not _os.path.isdir(model_dir):
            return None
        _SHARED_LOCAL_QWEN_RUNTIME = inst or LocalConversationRuntime(model_path=model_dir)
        if not _SHARED_LOCAL_QWEN_RUNTIME.is_ready():
            if not _SHARED_LOCAL_QWEN_RUNTIME.initialize():
                return None
        return _SHARED_LOCAL_QWEN_RUNTIME
    except Exception:
        return None


class DecisionProvider(ABC):
    """Abstract interface for browser decision providers."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Name of the decision provider."""
        pass

    @abstractmethod
    def decide(self, ctx: BrowserDecisionContext) -> Optional[BrowserDecision]:
        """
        Evaluates context and returns a structured BrowserDecision,
        or None if this provider cannot confidently make a decision.
        """
        pass

    def is_available(self) -> bool:
        """Returns True if this provider is ready to evaluate decisions."""
        return True


class DeterministicDecisionProvider(DecisionProvider):
    """
    Deterministic-First Decision Provider.
    Handles known forms, explicit button labels, URL transitions,
    and milestone-driven interaction without invoking any LLM.
    """

    @property
    def name(self) -> str:
        return "deterministic"

    def decide(self, ctx: BrowserDecisionContext) -> Optional[BrowserDecision]:
        milestone = (ctx.current_milestone or "").upper().strip()
        page_type = ctx.page_type

        # 0. P1-B Fail-closed gate on CAPTCHA / Auth / Consequential interruption
        try:
            from config.settings import is_dynamic_ui_state_tracker_enabled
            if is_dynamic_ui_state_tracker_enabled():
                f_st = dict(getattr(ctx, "form_state", None) or {})
                int_cat = str(f_st.get("interruption_category") or "")
                if int_cat in ("captcha_required", "auth_required", "consequential"):
                    return BrowserDecision(
                        decision="REQUEST_USER",
                        action_type=BrowserActionType.REQUEST_USER,
                        reason=str(f_st.get("interruption_reason") or f"User intervention required ({int_cat})."),
                        confidence=0.98,
                        parameters={"interruption_category": int_cat, "url": ctx.current_url},
                    )
                # P1-D2 §3: Prioritize safe non-consenting dialog dismissal BEFORE acting on obscured underlying controls
                if int_cat == "safe_to_dismiss":
                    dismiss_cand = None
                    for ec in (getattr(ctx, "eligible_candidates", None) or []):
                        if isinstance(ec, dict) and ec.get("action") == "click" and "dismiss benign" in str(ec.get("why") or "").lower() and ec.get("id"):
                            dismiss_cand = ec
                            break
                    if dismiss_cand is not None:
                        return BrowserDecision(
                            decision="ACT",
                            action_type=BrowserActionType.CLICK,
                            target_id=str(dismiss_cand["id"]),
                            value=str(dismiss_cand.get("label") or ""),
                            reason=str(f_st.get("interruption_reason") or "Dismiss benign non-consenting overlay before interacting with obscured controls."),
                            confidence=0.97,
                            parameters={"interruption_category": "safe_to_dismiss"},
                        )
                if int_cat == "unrecognized" and getattr(ctx, "dialogs", None):
                    return BrowserDecision(
                        decision="REQUEST_USER",
                        action_type=BrowserActionType.REQUEST_USER,
                        reason=str(f_st.get("interruption_reason") or "Unrecognized blocking dialog requires user review; refusing blind Escape."),
                        confidence=0.95,
                        parameters={"interruption_category": "unrecognized", "url": ctx.current_url},
                    )
        except Exception:
            pass

        # 1. Confirmation milestone / Confirmation page / Open Page
        if milestone in ("CONFIRMATION", "COMPLETE", "OPEN_PAGE") or page_type == "confirmation":
            return BrowserDecision(
                decision="COMPLETE",
                action_type=BrowserActionType.COMPLETE,
                reason="Confirmation or target page verified. Milestone complete.",
                confidence=1.0,
            )

        # 2. Payment milestone / Payment page -> Must request user action
        if milestone == "PAYMENT" or page_type == "payment":
            return BrowserDecision(
                decision="REQUEST_USER",
                action_type=BrowserActionType.REQUEST_USER,
                reason="User action required: Complete payment on browser screen.",
                confidence=1.0,
                parameters={"milestone": "PAYMENT", "url": ctx.current_url},
            )

        # 3. Initial navigation check (never leave an already-loaded search_results page with text summary)
        if (
            not ctx.current_url
            or ctx.current_url.startswith("about:blank")
            or ctx.current_url == "data:text/html,"
            or (
                not ctx.candidate_elements
                and page_type != "search_results"
                and milestone in ("SEARCH", "START", "NAVIGATE", "")
                and not str(ctx.last_observation_summary or "").strip()
            )
        ):
            initial_url = self._extract_initial_url(ctx.goal, ctx.relevant_variables)
            return BrowserDecision(
                decision="ACT",
                action_type=BrowserActionType.NAVIGATE,
                target_id=initial_url,
                value=initial_url,
                reason=f"Initial navigation to {initial_url}",
                confidence=1.0,
            )

        # 4. Review milestone
        if milestone == "REVIEW" or page_type == "review":
            pay_btn = self._find_button(
                ctx.candidate_elements,
                keywords=["pay", "proceed to pay", "proceed to payment", "continue to pay", "make payment", "book now"]
            )
            if pay_btn:
                return BrowserDecision(
                    decision="ACT",
                    action_type=BrowserActionType.CLICK,
                    target_id=pay_btn["id"],
                    reason="Proceed from review to payment gateway.",
                    confidence=0.98,
                )

        # 5. Details / Provide Details milestone
        if milestone in ("DETAILS", "PROVIDE_DETAILS") or page_type == "details_form":
            type_dec = self._match_detail_inputs(ctx.candidate_elements, ctx.relevant_variables)
            if type_dec:
                return type_dec

            continue_btn = self._find_button(
                ctx.candidate_elements,
                keywords=["continue", "proceed", "review", "next", "submit", "confirm passenger"]
            )
            if continue_btn:
                return BrowserDecision(
                    decision="ACT",
                    action_type=BrowserActionType.CLICK,
                    target_id=continue_btn["id"],
                    reason="Submit passenger details and proceed to review.",
                    confidence=0.95,
                )

        # 6. Select Option / Availability Search Results milestone
        if page_type == "search_results" and (
            ctx.user_constraints.get("no_booking")
            or ctx.relevant_variables.get("operation") == "availability_search"
        ):
            already_extracted = any(
                str(op.get("action") or "").lower() == "extract"
                for op in (ctx.verified_completed_operations or [])
            )
            if already_extracted:
                return BrowserDecision(
                    decision="COMPLETE",
                    action_type=BrowserActionType.COMPLETE,
                    reason="Availability results extracted and verified without booking.",
                    confidence=0.95,
                )
            if (ctx.last_observation_summary or "").strip():
                return BrowserDecision(
                    decision="ACT",
                    action_type=BrowserActionType.EXTRACT,
                    reason="Search results visible with no_booking=True; extract results.",
                    confidence=0.95,
                )

        if milestone in ("SELECT_OPTION", "SELECT") or page_type == "search_results":
            select_dec = self._select_candidate_option(ctx.candidate_elements, ctx.user_constraints, ctx.relevant_variables)
            if select_dec:
                return select_dec

        # 6b. Open Target Article Research Extraction (avoid drifting off open target article into site chrome)
        rel_vars = dict(ctx.relevant_variables or {})
        u_cons = dict(ctx.user_constraints or {})
        has_form_slots = bool(rel_vars.get("origin") or rel_vars.get("from") or rel_vars.get("destination") or rel_vars.get("to"))
        delivs = list(u_cons.get("deliverables") or [])
        cur_u_low = str(ctx.current_url or "").lower()
        cur_base = cur_u_low.split("#", 1)[0].split("?", 1)[0].rstrip("/")
        sum_low = str(ctx.last_observation_summary or "").lower()
        if (
            not has_form_slots
            and ("grounded_answer" in delivs or "source_link" in delivs)
            and cur_u_low.startswith(("http://", "https://"))
            and page_type not in ("search_results", "search", "auth", "payment", "captcha")
            and not cur_base.endswith("wikipedia.org")
            and "/wiki/main_page" not in cur_base
            and "disambiguation" not in cur_u_low
            and "special:search" not in cur_u_low
            and "may refer to:" not in sum_low
        ):
            target_url = str(rel_vars.get("url") or "").lower().split("#", 1)[0].rstrip("/")
            quals = [str(q).lower() for q in (u_cons.get("entity_qualifiers") or rel_vars.get("entity_qualifiers") or []) if len(str(q).strip()) >= 3]
            q_str = str(rel_vars.get("query") or "").lower().strip()
            q_toks = [t for t in re.findall(r"[a-z0-9_]{3,}", q_str) if t not in ("the", "and", "for", "with")]
            url_matches = bool(target_url and (cur_base == target_url or target_url.split("/")[-1] in cur_base))
            topic_matches = bool(q_toks and any(qt in cur_u_low or qt in sum_low[:1500] for qt in q_toks))
            quals_ok = (len(quals) < 2) or all(q in f"{cur_u_low} {sum_low[:2000]}" for q in quals[:2])
            if (url_matches or topic_matches) and quals_ok:
                already_extracted = any(
                    str(op.get("action") or "").lower() == "extract" and bool(op.get("verified", True))
                    for op in (ctx.verified_completed_operations or [])
                )
                if already_extracted:
                    return BrowserDecision(
                        decision="COMPLETE",
                        action_type=BrowserActionType.COMPLETE,
                        reason="Target article evidence already extracted and grounded.",
                        confidence=0.95,
                    )
                return BrowserDecision(
                    decision="ACT",
                    action_type=BrowserActionType.EXTRACT,
                    reason="Target article already open and verified; extract grounded content.",
                    confidence=0.95,
                )

        # 7. Search milestone
        if milestone in ("SEARCH", "SUBMIT_SEARCH", "BUS_SEARCH", "SEARCH_BUSES", "SET_ORIGIN", "SET_DESTINATION", "SET_DATE") or page_type == "search":
            form_st = getattr(ctx, "form_state", None) or {}
            type_dec = self._match_search_inputs(ctx.candidate_elements, ctx.relevant_variables, form_state=form_st)
            if type_dec:
                return type_dec

            # Do NOT click Search/Continue if unfilled required search/combobox inputs or uncommitted selections remain
            has_open_options = any(
                (str(c.get("widget_kind") or "").lower() == "option" or str(c.get("role") or "").lower() == "option")
                for c in ctx.candidate_elements
            )
            has_unfilled_required = any(
                (str(c.get("widget_kind") or "").lower() in ("typeahead_combobox", "date_input", "custom_calendar")
                 or str(c.get("role") or "").lower() == "combobox")
                and not str(c.get("value") or "").strip()
                and bool(c.get("visible", True))
                for c in ctx.candidate_elements
            )
            prereq_ready = bool(form_st.get("submission_ready", True)) if form_st.get("required_fields") else True
            if not has_open_options and not has_unfilled_required and prereq_ready:
                search_btn = self._find_button(
                    ctx.candidate_elements,
                    keywords=["search", "find", "search buses", "search trains", "search flights", "submit"]
                )
                if search_btn:
                    return BrowserDecision(
                        decision="ACT",
                        action_type=BrowserActionType.CLICK,
                        target_id=search_btn["id"],
                        reason="Execute search with filled criteria.",
                        confidence=0.95,
                    )

        if page_type == "search_results":
            select_dec = self._select_candidate_option(ctx.candidate_elements, ctx.user_constraints, ctx.relevant_variables)
            if select_dec:
                return select_dec
            for ec in (getattr(ctx, "eligible_candidates", None) or []):
                if isinstance(ec, dict) and ec.get("action") == "click" and "disambiguation" in str(ec.get("why") or "").lower() and ec.get("id"):
                    return BrowserDecision(
                        decision="ACT",
                        action_type=BrowserActionType.CLICK,
                        target_id=str(ec["id"]),
                        reason=f"Select disambiguation target '{ec.get('label', '')}'",
                        confidence=0.92,
                    )

        return None

    def _extract_initial_url(self, goal_or_ctx: Any, variables: Optional[Dict[str, Any]] = None) -> str:
        if hasattr(goal_or_ctx, "goal"):
            ctx = goal_or_ctx
            goal = ctx.goal
            vars_dict = dict(getattr(ctx, "variables", {}) or getattr(ctx, "relevant_variables", {}) or {})
            if getattr(ctx, "platform_discovery", None) and ctx.platform_discovery.get("verified_url"):
                return ctx.platform_discovery["verified_url"]
            if getattr(ctx, "current_url", None):
                return ctx.current_url
        else:
            goal = str(goal_or_ctx)
            vars_dict = dict(variables or {})

        if "url" in vars_dict and vars_dict["url"]:
            return vars_dict["url"]
        match = re.search(r"https?://[^\s]+", goal)
        if match:
            return match.group(0).rstrip(".,;")
        domain_match = re.search(r"\b(?:www\.)?[a-zA-Z0-9-]+\.(?:com|org|in|net|edu|gov|io|co|ai)\b", goal, re.IGNORECASE)
        if domain_match:
            return f"https://{domain_match.group(0)}"

        clean_goal = re.sub(r"^(?:search|find|look up|open|check|book)\s+", "", goal, flags=re.IGNORECASE).strip()
        if clean_goal:
            return f"https://www.google.com/search?q={urllib.parse.quote_plus(clean_goal)}"
        return "https://www.google.com"

    def _find_button(self, candidates: List[Dict[str, Any]], keywords: List[str]) -> Optional[Dict[str, Any]]:
        for el in candidates:
            role = (el.get("role") or "").lower()
            if role not in ("button", "link", "submit"):
                continue
            text = (el.get("text") or el.get("name") or el.get("label") or "").lower()
            for kw in keywords:
                if kw in text:
                    return el
        return None

    def _match_search_inputs(
        self,
        candidates: List[Dict[str, Any]],
        variables: Dict[str, Any],
        form_state: Optional[Dict[str, Any]] = None,
    ) -> Optional[BrowserDecision]:
        mappings = {
            "query": ["search", "query", "q", "find", "ask", "search google"],
            "origin": ["from", "source", "origin", "src", "leaving", "departure", "departing", "pickup"],
            "destination": ["to", "destination", "dest", "going", "arrival", "arriving", "dropping"],
            "date": ["date", "depart", "journey", "when", "travel"],
        }
        var_values = {
            "origin": variables.get("origin") or variables.get("from") or variables.get("source"),
            "destination": variables.get("destination") or variables.get("to") or variables.get("dest"),
            "date": variables.get("date") or variables.get("travel_date") or variables.get("journey_date"),
            "query": variables.get("query") or variables.get("search_query") or variables.get("q"),
        }
        for var_key, aliases in mappings.items():
            val = var_values.get(var_key)
            if not val:
                continue
            val_str = str(val).strip()
            # Step 1 (WP2): If visible suggestion options already exist matching this variable, CLICK the option first
            val_low = val_str.lower()
            val_variants = {val_low}
            if var_key == "date":
                m_dt = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", val_low)
                if m_dt:
                    yr, mo, dy = m_dt.group(1), m_dt.group(2), str(int(m_dt.group(3)))
                    dy2 = m_dt.group(3)
                    months = ["", "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
                    m_i = int(mo)
                    if 1 <= m_i <= 12:
                        mon = months[m_i]
                        val_variants.update({
                            f"{dy} {mon}", f"{dy2} {mon}", f"{mon} {dy}", f"{mon} {dy2}",
                            f"{dy} {mon} {yr}", f"{dy2} {mon} {yr}", f"{mon} {dy}, {yr}",
                            f"{dy}/{mo}/{yr}", f"{dy2}/{mo}/{yr}",
                        })

            def _matches_val(txt_low: str) -> bool:
                from capabilities.browser.context_builder import values_semantically_equivalent
                return values_semantically_equivalent(var_key, txt_low, val_str)

            # P1-B Calendar month/year navigation & disabled-date safety before day selection
            if var_key == "date":
                try:
                    from config.settings import is_dynamic_ui_state_tracker_enabled
                    if is_dynamic_ui_state_tracker_enabled():
                        from capabilities.browser.dynamic_ui_tracker import evaluate_calendar_state
                        cal_st = evaluate_calendar_state(
                            candidates,
                            "",
                            val_str,
                            checkin_date_str=str(variables.get("checkin_date") or "") if str(variables.get("checkout_date") or "") else "",
                        )
                        if cal_st.get("active") and cal_st.get("day_unavailable"):
                            return BrowserDecision(
                                decision="BLOCKED",
                                action_type=BrowserActionType.WAIT,
                                reason=str(cal_st.get("reason") or f"Date {val_str} unavailable"),
                                confidence=0.98,
                            )
                        if cal_st.get("active") and not cal_st.get("month_matches"):
                            nav_btn = cal_st.get("nav_button")
                            if nav_btn and nav_btn.get("id"):
                                return BrowserDecision(
                                    decision="ACT",
                                    action_type=BrowserActionType.CLICK,
                                    target_id=str(nav_btn["id"]),
                                    reason=f"Navigate calendar month toward {cal_st.get('target_month')} from {cal_st.get('visible_month')}",
                                    confidence=0.97,
                                )
                        if cal_st.get("active") and cal_st.get("month_matches") and cal_st.get("day_button"):
                            dbtn = cal_st["day_button"]
                            if dbtn.get("id"):
                                return BrowserDecision(
                                    decision="ACT",
                                    action_type=BrowserActionType.CLICK,
                                    target_id=str(dbtn["id"]),
                                    reason=f"Select verified day '{dbtn.get('label', val_str)}' in matching month {cal_st.get('target_month')}",
                                    confidence=0.97,
                                )
                except Exception:
                    pass

            # Only skip slot if lifecycle state is VERIFIED_COMMITTED (or non-autocomplete field holds value without open options)
            lc_map = dict((form_state or {}).get("field_lifecycle") or {})
            lc_entry = dict(lc_map.get(var_key) or {})
            lc_state = str(lc_entry.get("lifecycle_state") or "")
            if lc_state == "VERIFIED_COMMITTED":
                continue

            # Prioritize pending-selection active field before touching other fields
            af_entry = dict((form_state or {}).get("active_field") or {})
            af_slot = str(af_entry.get("slot") or "")
            af_lc = str(af_entry.get("lifecycle_state") or "")
            if af_slot and af_slot != var_key and af_lc in ("PENDING_SUGGESTIONS", "OPTIONS_AVAILABLE", "TEXT_ENTERED_UNCOMMITTED", "SELECTED_AWAITING_VERIFICATION"):
                continue

            if not lc_state:
                slot_already_committed = any(
                    (
                        any(
                            (re.search(rf"\b{re.escape(al)}\b", f"{c.get('name','')} {c.get('label','')} {c.get('placeholder','')}".lower()) if len(al) <= 3 else al in f"{c.get('name','')} {c.get('label','')} {c.get('placeholder','')}".lower())
                            for al in aliases
                        )
                        and _matches_val(f"{c.get('value','')} {c.get('text','')}".lower())
                        and str(c.get("widget_kind") or "").lower() not in ("option", "typeahead_combobox", "custom_listbox", "custom_calendar")
                        and str(c.get("role") or "").lower() != "combobox"
                        and not c.get("aria_autocomplete")
                        and not c.get("aria_controls")
                        and not c.get("aria_owns")
                    )
                    for c in candidates
                )
                if slot_already_committed:
                    continue

            # Prioritize pending option selection for this slot (container-aware scoring + specificity & ambiguous option clarification)
            from capabilities.browser.context_builder import evaluate_location_specificity
            cand_matches: List[Tuple[int, str, str, Dict[str, Any]]] = []
            for opt_el in candidates:
                opt_wkind = str(opt_el.get("widget_kind") or "").lower()
                opt_role = str(opt_el.get("role") or "").lower()
                opt_parent = str(opt_el.get("parent_context") or "").lower()
                opt_txt = str(opt_el.get("name") or opt_el.get("text") or opt_el.get("label") or "").strip().lower()
                is_opt_or_cal_day = (
                    opt_wkind == "option"
                    or opt_role == "option"
                    or (var_key == "date" and ("calendar" in opt_parent or "dialog" in opt_parent) and opt_role in ("button", "gridcell"))
                )
                if is_opt_or_cal_day and opt_txt and _matches_val(opt_txt):
                    # Ensure options owned by ANOTHER distinct slot are not mis-selected when portal owner is explicit
                    belongs_other = any(
                        other_k != var_key and any(al in opt_parent for al in _al)
                        for other_k, _al in mappings.items()
                    ) and not any(al in opt_parent for al in aliases)
                    if belongs_other:
                        continue
                    spec = evaluate_location_specificity(val_str, opt_txt) if var_key in ("origin", "destination") else ("exact" if opt_txt == val_low else "partial")
                    if spec == "mismatch" and var_key in ("origin", "destination"):
                        continue
                    primary_tok = re.split(r"[,(\-]", opt_txt)[0].strip()
                    if spec == "exact":
                        score = 10
                    elif spec == "city_alias" and (opt_txt == primary_tok or primary_tok == val_low):
                        score = 8
                    elif spec == "city_alias":
                        score = 5
                    elif spec == "specific_sublocation":
                        score = 3
                    else:
                        score = 4 if (primary_tok == val_low or opt_txt.startswith(val_low + " ")) else 2
                    if any(al in opt_parent for al in aliases):
                        score += 1
                    lbl_clean = str(opt_el.get("name") or opt_el.get("text") or opt_el.get("label") or "")
                    cand_matches.append((score, spec, lbl_clean, opt_el))

            if cand_matches:
                cand_matches.sort(key=lambda item: item[0], reverse=True)
                top_score = cand_matches[0][0]
                tied_top = [m for m in cand_matches if m[0] == top_score]
                distinct_labels = list(dict.fromkeys(m[2].strip() for m in tied_top if m[2].strip()))
                # P1-C §4.3: Multiple distinct stations/boarding points/airports for a city-level request require clarification
                subloc_distinct = [m for m in cand_matches if m[1] == "specific_sublocation"]
                has_exact_or_city = any(m[1] in ("exact", "city_alias") for m in cand_matches)
                if (len(distinct_labels) >= 2 and top_score < 10) or (var_key in ("origin", "destination") and not has_exact_or_city and len({m[2].strip() for m in subloc_distinct}) >= 2):
                    opts_show = list(dict.fromkeys(m[2].strip() for m in (tied_top if len(distinct_labels) >= 2 else subloc_distinct) if m[2].strip()))
                    return BrowserDecision(
                        decision="REQUEST_USER",
                        action_type=BrowserActionType.REQUEST_USER,
                        reason=f"Multiple distinct options/boarding points match '{var_key}' ('{val_str}'): {', '.join(opts_show[:4])}. Please clarify which specific location to select.",
                        confidence=0.95,
                        parameters={"ambiguous_slot": var_key, "options": opts_show[:6]},
                    )
                best_opt = cand_matches[0][3]
                return BrowserDecision(
                    decision="ACT",
                    action_type=BrowserActionType.CLICK,
                    target_id=best_opt["id"],
                    reason=f"Select matching option/date '{cand_matches[0][2]}' for '{var_key}'",
                    confidence=0.97,
                )

            # Pass 1: Prefer revealed editable inputs/selects before clicking non-input triggers again
            from capabilities.browser.context_builder import is_non_form_prose_or_faq
            for pass_kind in ("editable", "trigger"):
                for el in candidates:
                    if is_non_form_prose_or_faq(el):
                        continue
                    role = (el.get("role") or "").lower()
                    tag = (el.get("tag") or "").lower()
                    wkind = str(el.get("widget_kind") or "").lower()
                    if wkind in ("checkbox", "radio", "option", "link", "button"):
                        continue
                    is_trigger = wkind in ("clickable_trigger", "custom_calendar", "custom_listbox")
                    is_editable_ctrl = (tag in ("input", "textarea", "select") or role in ("textbox", "combobox", "searchbox", "input") or wkind in ("textbox", "typeahead_combobox", "date_input", "native_select")) and not is_trigger
                    if pass_kind == "editable" and not is_editable_ctrl:
                        continue
                    if pass_kind == "trigger" and not is_trigger:
                        continue
                    if is_trigger and (el.get("aria_expanded") is True or _matches_val(str(el.get("text") or "").lower())):
                        continue
                    curr_val = str(el.get("value") or "").strip().lower()
                    if curr_val and (curr_val == val_low or _matches_val(curr_val)):
                        continue

                    desc = " ".join(str(el.get(k) or "") for k in ("name", "label", "placeholder", "text")).lower()
                    for alias in aliases:
                        matched_al = bool(re.search(rf"\b{re.escape(alias)}\b", desc)) if len(alias) <= 3 else (alias in desc)
                        if matched_al:
                            if wkind in ("native_select", "date_input") or tag == "select" or el.get("input_type") == "date":
                                return BrowserDecision(
                                    decision="ACT",
                                    action_type=BrowserActionType.SELECT,
                                    target_id=el["id"],
                                    value=val_str,
                                    reason=f"Select search parameter '{var_key}' as '{val_str}'",
                                    confidence=0.96,
                                )
                            if is_trigger:
                                return BrowserDecision(
                                    decision="ACT",
                                    action_type=BrowserActionType.CLICK,
                                    target_id=el["id"],
                                    reason=f"Activate {wkind} control for '{var_key}'",
                                    confidence=0.95,
                                )
                            return BrowserDecision(
                                decision="ACT",
                                action_type=BrowserActionType.TYPE,
                                target_id=el["id"],
                                value=val_str,
                                reason=f"Populate search parameter '{var_key}' with '{val_str}'",
                                confidence=0.96,
                            )
        return None

    def _match_detail_inputs(
        self,
        candidates: List[Dict[str, Any]],
        variables: Dict[str, Any],
    ) -> Optional[BrowserDecision]:
        mappings = {
            "passenger_name": ["name", "full name", "passenger", "traveller", "first name"],
            "age": ["age"],
            "gender": ["gender"],
            "email": ["email"],
            "phone": ["mobile", "phone", "contact"],
        }
        for var_key, aliases in mappings.items():
            val = variables.get(var_key)
            if not val:
                continue
            val_str = str(val).strip()
            for el in candidates:
                role = (el.get("role") or "").lower()
                if role not in ("textbox", "combobox", "input", "select"):
                    continue
                curr_val = str(el.get("value") or "").strip().lower()
                if curr_val == val_str.lower():
                    continue

                desc = (el.get("name") or el.get("label") or el.get("placeholder") or "").lower()
                for alias in aliases:
                    if alias in desc:
                        return BrowserDecision(
                            decision="ACT",
                            action_type=BrowserActionType.TYPE,
                            target_id=el["id"],
                            value=val_str,
                            reason=f"Enter passenger detail '{var_key}' as '{val_str}'",
                            confidence=0.96,
                        )
        return None

    def _select_candidate_option(
        self,
        candidates: List[Dict[str, Any]],
        constraints: Dict[str, Any],
        variables: Dict[str, Any],
    ) -> Optional[BrowserDecision]:
        preferred_id = str(constraints.get("service_id") or constraints.get("train_id") or variables.get("service_id") or "").lower()
        preferred_time = str(constraints.get("time") or constraints.get("departure_time") or "").lower()

        book_buttons = [
            el for el in candidates
            if (el.get("role") in ("button", "link"))
            and any(w in (el.get("text") or el.get("name") or "").lower() for w in ("book", "select", "choose", "view seats"))
        ]

        if not book_buttons:
            cards = [el for el in candidates if "card" in (el.get("role") or "") or "card" in (el.get("semantic_target") or "").lower()]
            if cards:
                return BrowserDecision(
                    decision="ACT",
                    action_type=BrowserActionType.CLICK,
                    target_id=cards[0]["id"],
                    reason="Select candidate result card",
                    confidence=0.90,
                )
            return None

        if preferred_id:
            for btn in book_buttons:
                target_desc = (btn.get("semantic_target") or btn.get("name") or btn.get("text") or "").lower()
                if preferred_id in target_desc:
                    return BrowserDecision(
                        decision="ACT",
                        action_type=BrowserActionType.CLICK,
                        target_id=btn["id"],
                        reason=f"Select option matching preferred ID '{preferred_id}'",
                        confidence=0.98,
                    )

        if "evening" in preferred_time:
            for btn in book_buttons:
                target_desc = (btn.get("semantic_target") or btn.get("text") or "").lower()
                if any(w in target_desc for w in ("pm", "evening", "18:", "19:", "20:", "21:", "22:")):
                    return BrowserDecision(
                        decision="ACT",
                        action_type=BrowserActionType.CLICK,
                        target_id=btn["id"],
                        reason="Select evening option satisfying user constraint",
                        confidence=0.94,
                    )

        winning_btn = book_buttons[0]
        return BrowserDecision(
            decision="ACT",
            action_type=BrowserActionType.CLICK,
            target_id=winning_btn["id"],
            reason="Select best matching option from search results",
            confidence=0.92,
        )


class LayaDecisionProvider(DecisionProvider):
    """
    Local System-1 Browser Decision Model Provider.
    Powered by fine-tuned browser decision checkpoint (cklxx/laya-browser).
    
    Invariants:
    1. Local inference only (CPU or GPU).
    2. Zero text generation — outputs operation + target element selection.
    3. Exactly ONE action returned per decision.
    4. Calibrated confidence gating (falls back if below threshold).
    5. Safe failover without breaking task state.
    """

    def __init__(
        self,
        model_path: Optional[str] = None,
        min_confidence: float = 0.40,
        device: Optional[str] = None,
    ) -> None:
        self.model_path = model_path or os.environ.get(
            "LAYA_MODEL_PATH",
            os.path.join(os.getcwd(), "models", "cache", "laya", "laya-browser")
        )
        self.min_confidence = float(os.environ.get("LAYA_MIN_CONFIDENCE", str(min_confidence)))
        self.device = device or ("cuda" if self._is_cuda_available() else "cpu")
        self._model: Optional[Any] = None
        self._load_attempted: bool = False

    @property
    def name(self) -> str:
        return "laya"

    def is_available(self) -> bool:
        """Returns True if the Laya checkpoint is present or model is loaded."""
        if self._model is not None:
            return True
        if self.model_path and os.path.isdir(self.model_path) and os.path.exists(os.path.join(self.model_path, "config.json")):
            return True
        return self._ensure_loaded()

    @staticmethod
    def _is_cuda_available() -> bool:
        try:
            import torch
            return bool(torch.cuda.is_available())
        except Exception:
            return False

    def _ensure_loaded(self) -> bool:
        """Lazily loads the local Laya decision checkpoint once."""
        if self._model is not None:
            return True
        if self._load_attempted:
            return False

        self._load_attempted = True
        logger.info(f"[LAYA] LOAD_STARTED path='{self.model_path}' device='{self.device}'")
        t0 = time.time()

        try:
            import torch
            from transformers import AutoModel

            # Load local checkpoint only unless explicit download requested
            has_local_ckpt = bool(
                self.model_path
                and os.path.isdir(self.model_path)
                and os.path.exists(os.path.join(self.model_path, "config.json"))
            )
            if not has_local_ckpt and os.getenv("SAM_ALLOW_HF_LAYA_DOWNLOAD") != "1":
                logger.info(f"[LAYA] SKIPPED local checkpoint absent at '{self.model_path}' (HF download disabled)")
                return False

            load_target = self.model_path if has_local_ckpt else "cklxx/laya-browser"

            model = AutoModel.from_pretrained(load_target, trust_remote_code=True)
            if self.device != "cpu" and torch.cuda.is_available():
                model = model.to(self.device)
            model.eval()

            self._model = model
            duration_s = time.time() - t0
            logger.info(f"[LAYA] LOAD_COMPLETED checkpoint='{load_target}' duration={duration_s:.2f}s device='{self.device}'")
            return True
        except Exception as exc:
            logger.warning(f"[LAYA] LOAD_FAILED error='{exc}'. Laya decision provider unavailable.")
            return False

    def decide(self, ctx: Union[BrowserDecisionContext, Dict[str, Any]]) -> Optional[BrowserDecision]:
        """
        Runs local inference on bounded semantic DOM state and selects operation + target.
        """
        if isinstance(ctx, dict):
            ctx = BrowserDecisionContext(
                goal=ctx.get("goal", ""),
                current_milestone=ctx.get("current_milestone"),
                completed_milestones=ctx.get("completed_milestones", []),
                pending_milestones=ctx.get("pending_milestones", []),
                user_constraints=ctx.get("user_constraints", {}),
                relevant_variables=ctx.get("variables", {}),
                page_type=ctx.get("page_type", "generic"),
                current_url=ctx.get("url", ""),
                page_title=ctx.get("title", ""),
                candidate_elements=[
                    {"id": el.get("element_id") or el.get("id"), **el}
                    for el in ctx.get("interactive_elements", ctx.get("candidate_elements", []))
                ],
                forms=ctx.get("forms", []),
                selected_values=ctx.get("selected_values", {}),
                dialogs=ctx.get("dialogs", []),
                errors=ctx.get("errors", []),
                recent_actions=ctx.get("recent_actions", []),
            )

        if not self._ensure_loaded():
            logger.debug("[LAYA] FALLBACK reason='Model not loaded'")
            return None

        if not ctx.candidate_elements:
            logger.debug("[LAYA] FALLBACK reason='No candidate elements in observation'")
            return None

        logger.info(f"[LAYA] DECISION_STARTED goal='{ctx.goal}' elements={len(ctx.candidate_elements)}")
        t_start = time.time()

        try:
            import torch

            # Prepare structured page representation expected by cklxx/laya-browser
            actions_payload: List[Dict[str, Any]] = []
            for idx, el in enumerate(ctx.candidate_elements[:25]):
                role_str = (el.get("role") or "").lower()
                kind_str = "fill" if role_str in ("textbox", "combobox", "searchbox", "input") else "click"
                label_str = el.get("name") or el.get("label") or el.get("placeholder") or el.get("text") or el["id"]
                actions_payload.append({
                    "id": el["id"],
                    "kind": kind_str,
                    "node": idx + 1,
                    "label": str(label_str)[:80],
                    "role": role_str or "button",
                    "value": str(el.get("value") or "")[:40],
                })

            page = {
                "url": ctx.current_url or "https://example.com",
                "title": ctx.page_title or "Browser",
                "text": ctx.last_observation_summary or (ctx.page_title + " " + ctx.page_type),
                "actions": actions_payload,
            }

            history = []
            for a in ctx.recent_actions[-3:]:
                history.append({
                    "operation": a.get("action", "").upper(),
                    "target": str(a.get("target", "")),
                })

            with torch.inference_mode():
                result = self._model.decide(page, goal=ctx.goal, history=history)

            latency_ms = (time.time() - t_start) * 1000.0
            logger.info(f"[LAYA] DECISION_COMPLETED latency_ms={latency_ms:.1f}")

            if not isinstance(result, dict):
                logger.warning(f"[LAYA] FALLBACK reason='Unexpected result format {type(result)}'")
                return None

            operation = str(result.get("operation") or "").upper().strip()
            conf = float(result.get("confidence") or 0.0)
            target_obj = result.get("action") or {}
            target_id = str(target_obj.get("id") or "") if isinstance(target_obj, dict) else str(target_obj)

            logger.info(f"[LAYA] OPERATION_SELECTED {operation}")
            logger.info(f"[LAYA] TARGET_SELECTED {target_id}")
            logger.info(f"[LAYA] CONFIDENCE {conf:.4f}")

            # Confidence Gating
            if conf < self.min_confidence:
                logger.info(
                    f"[LAYA] FALLBACK reason='Confidence {conf:.2f} < threshold {self.min_confidence:.2f}'"
                )
                return None

            # Handle Operations
            if operation in ("DONE", "COMPLETE"):
                return BrowserDecision(
                    decision="COMPLETE",
                    action_type=BrowserActionType.COMPLETE,
                    confidence=conf,
                    reason=f"Laya determined goal is complete (confidence={conf:.2f})",
                )

            if operation == "BLOCKED":
                return BrowserDecision(
                    decision="BLOCKED",
                    action_type=BrowserActionType.WAIT,
                    confidence=conf,
                    reason=f"Laya detected blocked/unactionable state (confidence={conf:.2f})",
                )

            if operation in ("CLICK", "PRESS_ENTER"):
                if not target_id:
                    logger.debug("[LAYA] FALLBACK reason='Click operation without target'")
                    return None
                return BrowserDecision(
                    decision="ACT",
                    action_type=BrowserActionType.CLICK,
                    target_id=target_id,
                    confidence=conf,
                    reason=f"Laya selected click target '{target_id}' (conf={conf:.2f})",
                )

            if operation in ("TYPE_TEXT", "FILL"):
                if not target_id:
                    logger.debug("[LAYA] FALLBACK reason='Type operation without target'")
                    return None
                # Resolve value to type using variables and label
                target_label = target_obj.get("label", "") if isinstance(target_obj, dict) else ""
                val_to_type = self._resolve_type_value(target_label, ctx.relevant_variables, ctx.goal)
                if not val_to_type:
                    logger.info(f"[LAYA] FALLBACK reason='Could not resolve value to type for target {target_id}'")
                    return None

                return BrowserDecision(
                    decision="ACT",
                    action_type=BrowserActionType.TYPE,
                    target_id=target_id,
                    value=val_to_type,
                    confidence=conf,
                    reason=f"Laya selected input '{target_id}' with value '{val_to_type}' (conf={conf:.2f})",
                )

            if operation == "SELECT":
                if not target_id:
                    return None
                return BrowserDecision(
                    decision="ACT",
                    action_type=BrowserActionType.SELECT,
                    target_id=target_id,
                    confidence=conf,
                    reason=f"Laya selected dropdown option '{target_id}' (conf={conf:.2f})",
                )

            if operation == "WAIT":
                return BrowserDecision(
                    decision="WAIT",
                    action_type=BrowserActionType.WAIT,
                    confidence=conf,
                    reason=f"Laya requested wait (conf={conf:.2f})",
                )

            logger.debug(f"[LAYA] FALLBACK reason='Unhandled operation {operation}'")
            return None

        except Exception as exc:
            logger.warning(f"[LAYA] FALLBACK error='{exc}'")
            return None

    def _resolve_type_value(self, target_label: str, variables: Dict[str, Any], goal: str) -> str:
        """Resolves appropriate field value from variables or goal based on target label."""
        lbl = target_label.lower().strip()

        # Origin mappings
        if any(w in lbl for w in ("from", "source", "origin", "src", "leaving")):
            val = variables.get("origin") or variables.get("source") or variables.get("from")
            if val:
                return str(val).strip()
            m = re.search(r"from\s+([A-Za-z]+)", goal, re.IGNORECASE)
            if m:
                return m.group(1).strip()

        # Destination mappings
        if any(w in lbl for w in ("to", "destination", "dest", "going")):
            val = variables.get("destination") or variables.get("to")
            if val:
                return str(val).strip()
            m = re.search(r"to\s+([A-Za-z]+)", goal, re.IGNORECASE)
            if m:
                return m.group(1).strip()

        # Date mappings
        if any(w in lbl for w in ("date", "depart", "journey", "when")):
            val = variables.get("date") or variables.get("journey_date")
            if val:
                return str(val).strip()
            m = re.search(r"(?:on|for)\s+([A-Za-z0-9\s]+?)(?:$|\.|\?)", goal, re.IGNORECASE)
            if m:
                return m.group(1).strip()

        # General variable key match
        for k, v in variables.items():
            if k.lower() in lbl and v:
                return str(v).strip()

        return ""


class SemanticDecisionProvider(DecisionProvider):
    """
    Semantic Heuristic Decision Provider.
    Matches accessible labels, ARIA roles, and semantic DOM relationships.
    """

    @property
    def name(self) -> str:
        return "semantic"

    def decide(self, ctx: BrowserDecisionContext) -> Optional[BrowserDecision]:
        for el in ctx.candidate_elements:
            if not el.get("enabled", True):
                continue
            text = (el.get("text") or el.get("name") or el.get("label") or "").lower()
            role = (el.get("role") or "").lower()
            if role in ("button", "link") and any(w in text for w in ("submit", "continue", "next", "confirm")):
                return BrowserDecision(
                    decision="ACT",
                    action_type=BrowserActionType.CLICK,
                    target_id=el["id"],
                    reason=f"Semantic fallback clicked '{text}'",
                    confidence=0.85,
                )
        return None


class LLMDecisionProvider(DecisionProvider):
    """
    Model-Backed Autonomous Browser Decision Provider (Phase 16 WP1).
    Supports local OpenVINO Qwen3-4B-Instruct-2507 AND gateway cloud LLMs.
    Enforces:
    - Privacy screening before ANY cloud egress
    - Strict structured decision parsing (observation_id, postcondition, milestone, single action)
    - Rejection of hallucinated element IDs, multi-action scripts, or arbitrary JS
    """

    _SCRIPT_INJECTION_PATTERNS = (
        re.compile(r"javascript\s*:", re.IGNORECASE),
        re.compile(r"\b(?:eval|Function)\s*\(", re.IGNORECASE),
        re.compile(r"\b(?:document|window)\.[a-zA-Z_]", re.IGNORECASE),
        re.compile(r"^//|\(\s*=>"),
    )

    def __init__(
        self,
        llm_client: Optional[Any] = None,
        local_runtime: Optional[Any] = None,
        use_local_first: Optional[bool] = None,
    ) -> None:
        self.llm_client = llm_client
        self.local_runtime = local_runtime
        self._rejected_contexts: Dict[str, str] = {}
        self.skipped_duplicate_calls: int = 0
        if use_local_first is None:
            from config.settings import is_external_local_endpoint_enabled
            ext_enabled = is_external_local_endpoint_enabled()
            has_local_qwen = os.path.isdir(os.path.join(os.getcwd(), "models", "conversation", "qwen3-4b-instruct-2507-int4-ov"))
            allowed_local = (os.getenv("TESTING") != "1") or (os.getenv("SAM_ALLOW_REAL_LOCAL_MODEL") == "1")
            self.use_local_first = bool((ext_enabled or has_local_qwen) and allowed_local and os.getenv("SAM_BROWSER_PREFER_CLOUD") != "1")
        else:
            self.use_local_first = bool(use_local_first)

    @staticmethod
    def _context_signature(ctx: BrowserDecisionContext) -> str:
        """Stable hash excluding volatile timestamps or sequential obs_N_eK numbering."""
        cand_sig = tuple(
            (
                str(c.get("tag") or "").lower(),
                str(c.get("role") or "").lower(),
                str(c.get("name") or c.get("label") or c.get("text") or "")[:40].lower(),
                str(c.get("value") or "")[:30].lower(),
                bool(c.get("enabled", True)),
            )
            for c in (getattr(ctx, "candidate_elements", None) or [])[:25]
        )
        failed_sig = tuple(
            (str(fs.get("action") or ""), str(fs.get("target") or ""), str(fs.get("reason") or "")[:60])
            for fs in (getattr(ctx, "failed_strategies", None) or [])[-2:]
            if isinstance(fs, dict)
        )
        raw = json.dumps(
            {
                "goal": str(getattr(ctx, "goal", "") or "")[:80],
                "url": str(getattr(ctx, "current_url", "") or "").split("#")[0],
                "fp": str(getattr(ctx, "fingerprint", "") or ""),
                "ms": str(getattr(ctx, "current_milestone", "") or ""),
                "cv": int(getattr(ctx, "constraint_version", 1) if hasattr(ctx, "constraint_version") else 1),
                "cands": cand_sig,
                "debt": len(getattr(ctx, "verification_debt", None) or []),
                "facts": len(getattr(ctx, "collected_facts", None) or []),
                "recent": len(getattr(ctx, "recent_actions", None) or []),
                "active_slot": str((getattr(ctx, "active_field", None) or {}).get("slot") or ""),
                "active_lc": str((getattr(ctx, "active_field", None) or {}).get("lifecycle_state") or ""),
                "failed": failed_sig,
            },
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:24]

    def record_rejected_context(self, ctx: BrowserDecisionContext, provider_name: str = "") -> None:
        """Marks a context signature as rejected for the active provider so duplicate inference calls are blocked."""
        sig = self._context_signature(ctx)
        if len(self._rejected_contexts) >= 64:
            self._rejected_contexts.pop(next(iter(self._rejected_contexts)), None)
        self._rejected_contexts[sig] = str(provider_name or self.name)

    @property
    def name(self) -> str:
        return "large_llm"

    def _call_local_qwen(
        self,
        prompt: str,
        *,
        privacy_sensitive: bool = True,
        cancellation_token: Optional[Any] = None,
    ) -> str:
        if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
            return ""
        q_prompt = (
            "Return ONE compact single-line JSON object matching the requested schema. "
            "Keep expected_postcondition, rationale, and action value under 10 words (never put article prose in JSON value). No markdown fences.\n"
            + prompt
        )
        # Prefer external HTTP reasoning endpoint via canonical gateway (enforces cooldowns, cancellation, & privacy)
        try:
            from config.settings import get_reasoning_provider, is_external_local_endpoint_enabled
            if self.local_runtime is None and is_external_local_endpoint_enabled():
                from providers.llm.gateway import RoutingPolicy, generate_chat
                prov_name = get_reasoning_provider()
                if prov_name not in ("local", "local_1", "local_2"):
                    prov_name = "local_1"
                res = generate_chat(
                    prompt=q_prompt,
                    provider=prov_name,
                    policy=RoutingPolicy.LOCAL_VISION_AGENT if prov_name == "local_2" else None,
                    temperature=0.0,
                    max_tokens=480,
                    response_format="json",
                    timeout=25.0,
                    allow_cloud_fallback=False,
                    privacy_sensitive=privacy_sensitive,
                    cancellation_token=cancellation_token,
                    reason="Browser autonomous local decision",
                    stream=False,
                )
                if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
                    return ""
                return str(res.get("text") or res.get("content") or "")
        except Exception as exc:
            logger.warning(f"[LLMDecisionProvider] External local reasoning endpoint note: {exc}")
            return ""

        rt = self.local_runtime or _get_shared_local_qwen_runtime()
        if rt is None:
            return ""
        try:
            return str(rt.generate(q_prompt, max_new_tokens=480, temperature=0.0, wait_timeout=25.0) or "")
        except Exception as exc:
            logger.warning(f"[LLMDecisionProvider] Local Qwen inference note: {exc}")
            return ""

    def decide(self, ctx: BrowserDecisionContext) -> Optional[BrowserDecision]:
        """
        Generates ONE grounded structured BrowserDecision using local or gateway model.
        Enforces strict schema validation and provider-egress privacy.
        """
        is_priv, priv_reason = assess_browser_privacy(
            url=ctx.current_url,
            title=ctx.page_title,
            visible_text=ctx.last_observation_summary,
        )
        ctx_sig = self._context_signature(ctx)
        if ctx_sig in self._rejected_contexts:
            prev_prov = self._rejected_contexts.get(ctx_sig, "")
            # Allow one escalation attempt to cloud only when prior rejection was local and page is non-private
            can_escalate_once = (
                prev_prov == "local_qwen3_openvino"
                and not is_priv
                and not self.llm_client
                and not self.local_runtime
                and bool(os.getenv("OPENROUTER_API_KEY") or os.getenv("GEMINI_API_KEY") or os.getenv("OPENAI_API_KEY"))
                and prev_prov != "cloud_escalated"
            )
            if not can_escalate_once:
                self.skipped_duplicate_calls += 1
                logger.warning(
                    f"[LLMDecisionProvider] Skipping duplicate model invocation on materially identical rejected context (prev={prev_prov}, skipped={self.skipped_duplicate_calls})."
                )
                return None
            self._rejected_contexts[ctx_sig] = "cloud_escalated"
        prompt = BrowserDecisionPromptBuilder.build_prompt(ctx, max_prompt_chars=7750)
        logger.info(f"[LLMDecisionProvider] Model decision requested for milestone '{ctx.current_milestone}' (privacy_sensitive={is_priv})")

        try:
            raw_text = ""
            selected_provider = ""
            if self.llm_client and hasattr(self.llm_client, "generate_decision"):
                res = self.llm_client.generate_decision({"prompt": prompt, "context": ctx.to_dict(), "privacy_sensitive": is_priv})
                if isinstance(res, dict):
                    return self._parse_structured_response(res, ctx, provider_name="injected_client")
                raw_text = str(res)
                selected_provider = "injected_client"
            elif self.use_local_first or is_priv or self.local_runtime is not None:
                raw_text = self._call_local_qwen(prompt, privacy_sensitive=is_priv)
                selected_provider = "local_qwen3_openvino"
                if not raw_text and is_priv:
                    logger.warning(f"[LLMDecisionProvider] Privacy-sensitive page ({priv_reason}); blocking cloud escalation.")
                    return BrowserDecision(
                        decision="REQUEST_USER",
                        action_type=BrowserActionType.REQUEST_USER,
                        reason=f"Privacy policy blocks cloud model on sensitive page ({priv_reason}); user input required.",
                        confidence=1.0,
                        observation_id=ctx.observation_id,
                        milestone=str(ctx.current_milestone or ""),
                    )

            if not raw_text and not is_priv:
                try:
                    from core.request_context import get_request_metadata
                    from providers.llm.gateway import generate_chat
                    req_meta = get_request_metadata()
                    llm_res = generate_chat(
                        prompt=prompt,
                        temperature=0.1,
                        source=req_meta.get("source") or "TEXT",
                        session_id=req_meta.get("session_id") or str(getattr(ctx, "session_id", "") or ""),
                        privacy_sensitive=is_priv,
                        reason="Browser autonomous decision escalation",
                        timeout=(3.0, 8.0),
                    )
                    raw_text = llm_res.get("text") or llm_res.get("content") or ""
                    selected_provider = str(llm_res.get("provider") or "cloud_gateway")
                except Exception as gw_err:
                    logger.debug(f"[LLMDecisionProvider] Cloud gateway unavailable ({gw_err}); trying local Qwen fallback.")
                    raw_text = self._call_local_qwen(prompt)
                    selected_provider = "local_qwen3_openvino"

            if not raw_text:
                logger.warning("[LLMDecisionProvider] Empty response from model provider.")
                return None

            parsed = self._extract_json(raw_text)
            if not parsed:
                logger.warning(f"[LLMDecisionProvider] Invalid/non-JSON response rejected: {redact_browser_text(raw_text[:200])}")
                self.record_rejected_context(ctx, selected_provider or self.name)
                return None

            dec_parsed = self._parse_structured_response(parsed, ctx, provider_name=selected_provider)
            if dec_parsed is None and self.use_local_first and ctx.candidate_elements:
                sample_ids = ", ".join(str(el.get("id")) for el in ctx.candidate_elements[:25])
                retry_prompt = (
                    prompt
                    + f"\nIMPORTANT: Your previous JSON used an invalid element_id. Pick an exact 'obs_N_eK' ID from: [{sample_ids}]."
                )
                retry_raw = self._call_local_qwen(retry_prompt, privacy_sensitive=is_priv)
                retry_json = self._extract_json(retry_raw) if retry_raw else None
                if retry_json:
                    dec_parsed = self._parse_structured_response(retry_json, ctx, provider_name=selected_provider)
            if dec_parsed is None:
                self.record_rejected_context(ctx, selected_provider or self.name)
            return dec_parsed

        except Exception as exc:
            logger.warning(f"[LLMDecisionProvider] LLM inference failed: {exc}")
            return None

    def _extract_json(self, text: str) -> Optional[Dict[str, Any]]:
        m = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
        candidate = m.group(1) if m else text
        try:
            obj = json.loads(candidate.strip())
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
        m_brace = re.search(r"\{[\s\S]*\}", candidate)
        if m_brace:
            try:
                obj = json.loads(m_brace.group(0))
                if isinstance(obj, dict):
                    return obj
            except Exception:
                pass
        return None

    def _parse_structured_response(
        self,
        data: Dict[str, Any],
        ctx: BrowserDecisionContext,
        provider_name: str = "",
    ) -> Optional[BrowserDecision]:
        if not isinstance(data, dict):
            return None
        # Enforce ONE action constraint: reject multi-action scripts
        if "actions" in data and isinstance(data["actions"], list):
            logger.error("[LLMDecisionProvider] REJECTED: Model returned 'actions' list. Only ONE action is permitted.")
            return None

        # Reject mismatched observation_id if returned by model; recover unambiguous current-obs match
        resp_obs_id = str(data.get("observation_id") or data.get("observationid") or "").strip()
        if resp_obs_id and ctx.observation_id and resp_obs_id != ctx.observation_id:
            resp_flat = resp_obs_id.replace("_", "")
            ctx_flat = ctx.observation_id.replace("_", "")
            if resp_flat == ctx_flat or re.fullmatch(rf"{re.escape(ctx_flat)}e\d+", resp_flat):
                resp_obs_id = ctx.observation_id
            else:
                logger.warning(f"[LLMDecisionProvider] REJECTED stale observation_id '{resp_obs_id}' != '{ctx.observation_id}'")
                return None

        dec_str = str(data.get("decision", "ACT")).upper().strip()
        dec_compact = dec_str.replace("_", "").replace(" ", "")
        action_data = data.get("action") if isinstance(data.get("action"), dict) else {}
        act_type_str = str(
            data.get("operation")
            or action_data.get("type")
            or data.get("action_type")
            or "click"
        ).lower().strip()
        target_id = (
            data.get("element_id")
            or data.get("elementid")
            or action_data.get("element_id")
            or action_data.get("elementid")
            or action_data.get("id")
            or data.get("target_id")
            or data.get("targetid")
            or action_data.get("target")
            or data.get("target")
        )
        val = action_data.get("value") if "value" in action_data else data.get("value")
        expected_post = str(
            data.get("expected_postcondition")
            or data.get("expectedpostcondition")
            or action_data.get("expected_postcondition")
            or action_data.get("expectedpostcondition")
            or ""
        )
        milestone = str(data.get("milestone") or ctx.current_milestone or "")
        args_dict = dict(data.get("arguments") or action_data.get("arguments") or {})
        if provider_name:
            args_dict.setdefault("model_provider", provider_name)

        # Script-injection defense on model outputs
        for field_val in (str(target_id or ""), str(val or "")):
            for pat in self._SCRIPT_INJECTION_PATTERNS:
                if pat.search(field_val):
                    logger.error("[LLMDecisionProvider] REJECTED script-like payload from model output.")
                    return None

        # Handle complete / request_user / blocked / wait
        if dec_str in ("COMPLETE", "DONE") or act_type_str == "complete":
            if getattr(ctx, "verification_debt", None):
                logger.warning("[LLMDecisionProvider] REJECTED premature COMPLETE while verification_debt is open.")
                return None
            return BrowserDecision(
                decision="COMPLETE",
                action_type=BrowserActionType.COMPLETE,
                reason=str(data.get("reason") or "Goal complete"),
                confidence=float(data.get("confidence", 0.9)),
                observation_id=ctx.observation_id,
                expected_postcondition=expected_post,
                milestone=milestone,
                arguments=args_dict,
            )

        if dec_compact in ("REQUESTUSER", "ASKUSER") or act_type_str.replace("_", "") in ("requestuser", "askuser"):
            return BrowserDecision(
                decision="REQUEST_USER",
                action_type=BrowserActionType.REQUEST_USER,
                reason=str(data.get("reason") or "User interaction required"),
                confidence=float(data.get("confidence", 1.0)),
                observation_id=ctx.observation_id,
                expected_postcondition=expected_post,
                milestone=milestone,
                arguments=args_dict,
            )

        if dec_str == "BLOCKED" or act_type_str == "blocked":
            return BrowserDecision(
                decision="BLOCKED",
                action_type=BrowserActionType.WAIT,
                reason=str(data.get("reason") or "Task is blocked"),
                confidence=float(data.get("confidence", 0.9)),
                observation_id=ctx.observation_id,
                expected_postcondition=expected_post,
                milestone=milestone,
                arguments=args_dict,
            )

        if dec_str == "WAIT" or act_type_str == "wait":
            return BrowserDecision(
                decision="WAIT",
                action_type=BrowserActionType.WAIT,
                reason=str(data.get("reason") or "Waiting for dynamic content"),
                confidence=float(data.get("confidence", 0.85)),
                observation_id=ctx.observation_id,
                expected_postcondition=expected_post,
                milestone=milestone,
                arguments=args_dict,
            )

        # Grounding check: target_id must exist & be in candidate elements for target-bound ops
        # Bind supplied observation refs (even on extract/scroll/press) strictly to current ctx.observation_id (WP4)
        non_elem_ops = {"scroll", "navigate", "press", "press_key", "extract", "go_back", "refresh"}
        if target_id and act_type_str in non_elem_ops and act_type_str != "navigate":
            t_str = str(target_id).strip()
            if t_str.startswith("obs_") and ctx.observation_id:
                t_pref = t_str.split("_e")[0] if "_e" in t_str else t_str
                if t_pref != ctx.observation_id:
                    logger.warning(f"[LLMDecisionProvider] REJECTED stale observation target '{t_str}' != '{ctx.observation_id}' on '{act_type_str}'")
                    return None
        valid_element_ids = {el["id"] for el in ctx.candidate_elements}
        if target_id and str(target_id) not in valid_element_ids:
            flat_target = str(target_id).replace("_", "")
            underscore_matches = [eid for eid in valid_element_ids if eid.replace("_", "") == flat_target]
            if len(underscore_matches) == 1:
                target_id = underscore_matches[0]
        if act_type_str == "extract" and (not target_id or str(target_id) == ctx.observation_id):
            target_id = ctx.observation_id or None
        if act_type_str not in non_elem_ops:
            if not target_id or str(target_id) not in valid_element_ids:
                logger.warning(
                    f"[LLMDecisionProvider] REJECTED ungrounded/missing element ID '{target_id}'. "
                    f"Raw={redact_browser_text(json.dumps(data, default=str)[:220])} | Valid={list(valid_element_ids)[:5]}"
                )
                return None

        try:
            act_type = BrowserActionType.from_str(act_type_str)
        except ValueError:
            logger.warning(f"[LLMDecisionProvider] Unknown action type '{act_type_str}'")
            return None

        key_val = action_data.get("key") or data.get("key")
        if act_type in (BrowserActionType.PRESS_KEY, BrowserActionType.PRESS) and not val and key_val:
            val = str(key_val)

        return BrowserDecision(
            decision="ACT",
            action_type=act_type,
            target_id=str(target_id) if target_id is not None else None,
            value=str(val) if val is not None else None,
            reason=str(data.get("reason") or "Model decided next action"),
            confidence=float(data.get("confidence", 0.85)),
            observation_id=ctx.observation_id,
            expected_postcondition=expected_post or f"{act_type.value} transitions UI cleanly",
            milestone=milestone,
            arguments=args_dict,
        )


class BrowserDecisionEngine:
    """
    Authoritative Multi-Provider Browser Decision Engine.
    Executes Deterministic -> Laya -> LLM -> Semantic -> Visual Fallback cascade.
    Enforces strict ONE action per decision invariant.
    """

    def __init__(
        self,
        providers: Optional[List[DecisionProvider]] = None,
        enable_visual_fallback: bool = True,
        autonomous_mode: bool = False,
    ) -> None:
        self.providers = list(providers) if providers is not None else [
            DeterministicDecisionProvider(),
            LayaDecisionProvider(),
            LLMDecisionProvider(),
            SemanticDecisionProvider(),
        ]
        self.enable_visual_fallback = enable_visual_fallback
        self.autonomous_mode = autonomous_mode

    def register_provider(self, provider: DecisionProvider, priority: int = -1) -> None:
        """Registers a new decision provider at specified priority."""
        if priority >= 0:
            self.providers.insert(priority, provider)
        else:
            self.providers.append(provider)

    def record_rejected_decision(self, ctx: BrowserDecisionContext, provider_name: str = "") -> None:
        """Notifies model providers when a decision on ``ctx`` was rejected by runtime validator/harness."""
        for p in self.providers:
            if hasattr(p, "record_rejected_context") and isinstance(ctx, BrowserDecisionContext):
                p.record_rejected_context(ctx, provider_name=provider_name)

    def decide(
        self,
        ctx: Union[BrowserDecisionContext, Dict[str, Any]],
        *,
        engine: Optional[Any] = None,
        task_id: str = "",
        safety_generation: Optional[int] = None,
        cancellation_token: Optional[Any] = None,
        visual_action_attempts: int = 0,
        visual_task_attempts: int = 0,
        last_failure_reason: str = "",
    ) -> BrowserDecision:
        """
        Evaluates providers in order and returns the first authoritative decision.
        If autonomous_mode is set on engine or ctx.relevant_variables, deterministic
        form-matching shortcuts are skipped so local/cloud model inference selects controls.
        """
        t0 = time.time()
        if isinstance(ctx, dict):
            vars_dict = ctx.get("variables", ctx.get("relevant_variables", {})) or {}
            cur_ms = str(ctx.get("current_milestone") or "").upper().strip()
            pg_type = str(ctx.get("page_type") or "")
            cur_url = str(ctx.get("url") or ctx.get("current_url") or "")
            obs_id = str(ctx.get("observation_id") or "")
        else:
            vars_dict = getattr(ctx, "relevant_variables", {}) or {}
            cur_ms = str(getattr(ctx, "current_milestone", "") or "").upper().strip()
            pg_type = str(getattr(ctx, "page_type", "") or "")
            cur_url = str(getattr(ctx, "current_url", "") or "")
            obs_id = str(getattr(ctx, "observation_id", "") or "")

        is_auto = self.autonomous_mode or bool(vars_dict.get("autonomous_mode"))

        for provider in self.providers:
            p_name = getattr(provider, "name", "")
            if (
                isinstance(provider, LayaDecisionProvider)
                and getattr(provider, "device", "cpu") == "cpu"
                and getattr(provider, "_model", None) is None
                and os.getenv("SAM_ENABLE_LAYA_CPU", "").strip() != "1"
            ):
                # Benchmark (WP4): unloaded Laya on CPU adds ~12-20s/step before falling back to Qwen GPU (~2.5-4s).
                continue
            if is_auto and p_name == "deterministic":
                # Keep only hard safety & blank-page initial navigation deterministic
                if cur_ms == "PAYMENT" or pg_type == "payment":
                    decision = provider.decide(ctx)
                elif not cur_url or cur_url.startswith("about:blank") or cur_url == "data:text/html,":
                    decision = provider.decide(ctx)
                else:
                    decision = None
            elif is_auto and p_name == "semantic":
                # In autonomous mode, avoid blind heuristic clicks before model/visual fallback
                decision = None
            else:
                decision = provider.decide(ctx)

            if decision is not None:
                if not decision.observation_id and obs_id:
                    decision.observation_id = obs_id
                if not decision.milestone and cur_ms:
                    decision.milestone = cur_ms
                if isinstance(getattr(decision, "arguments", None), dict):
                    decision.arguments.setdefault("decision_provider", str(p_name or "unknown"))
                lat = time.time() - t0
                logger.info(
                    f"[BROWSER_DECISION] provider={p_name} "
                    f"decision={decision.decision} action={decision.action_type.value} "
                    f"target={decision.target_id} confidence={decision.confidence:.2f}"
                )
                self._record_telemetry(ctx, str(p_name or "provider"), decision, lat)
                return decision

        # Deterministic availability extraction fallback when autonomous LLM providers are unavailable offline
        if is_auto and pg_type == "search_results":
            det_fb = DeterministicDecisionProvider().decide(ctx)
            if det_fb is not None:
                self._record_telemetry(ctx, "deterministic_fallback", det_fb, time.time() - t0)
                return det_fb

        # P1-C: Selective LOCAL-ONLY visual escalation when DOM grounding is genuinely insufficient
        if self.enable_visual_fallback and not isinstance(ctx, dict):
            from capabilities.browser.visual_fallback import (
                VisualFallbackResolver,
                evaluate_visual_escalation,
            )
            esc_ok, esc_why = evaluate_visual_escalation(
                ctx,
                last_failure_reason=last_failure_reason,
                action_attempts=visual_action_attempts,
                task_attempts=visual_task_attempts,
            )
            if esc_ok:
                vf_res = VisualFallbackResolver().resolve(
                    ctx,
                    engine=engine,
                    local_only=True,
                    safety_generation=safety_generation,
                    cancellation_token=cancellation_token,
                    task_id=task_id,
                    action_attempts=visual_action_attempts,
                    task_attempts=visual_task_attempts,
                )
                if vf_res.status == "GROUNDED" and vf_res.decision is not None:
                    if isinstance(getattr(vf_res.decision, "arguments", None), dict):
                        vf_res.decision.arguments["visual_escalation_reason"] = esc_why
                        vf_res.decision.arguments["visual_escalated"] = True
                    lat = time.time() - t0
                    self._record_telemetry(ctx, f"visual:{vf_res.provider_used}", vf_res.decision, lat)
                    return vf_res.decision
                if vf_res.requires_human:
                    req_user = BrowserDecision(
                        decision="REQUEST_USER",
                        action_type=BrowserActionType.REQUEST_USER,
                        reason=vf_res.reason,
                        confidence=1.0,
                        observation_id=obs_id,
                        milestone=cur_ms,
                        parameters={"visual_fallback_status": vf_res.status, "visual_escalation_reason": esc_why},
                        arguments={"visual_escalated": True},
                    )
                    self._record_telemetry(ctx, "visual_blocked", req_user, time.time() - t0)
                    return req_user

        lat = time.time() - t0
        logger.warning(f"[BROWSER_DECISION] All providers returned None for milestone={cur_ms}")
        no_match = BrowserDecision(
            decision="NO_MATCH",
            action_type=BrowserActionType.WAIT,
            reason="No decision provider found a matching action for current observation.",
            confidence=0.0,
            observation_id=obs_id,
            milestone=cur_ms,
        )
        self._record_telemetry(ctx, "none", no_match, lat)
        return no_match

    def _record_telemetry(self, ctx: BrowserDecisionContext, provider_name: str, decision: BrowserDecision, latency: float) -> None:
        try:
            from contracts.decision_routing import DecisionRecord, DecisionType, DecisionLevel, get_decision_telemetry_store
            p_low = provider_name.lower()
            if p_low == "deterministic":
                level = DecisionLevel.LEVEL_0.value
            elif p_low in ("laya", "semantic"):
                level = DecisionLevel.LEVEL_1.value
            else:
                level = DecisionLevel.LEVEL_2.value

            rec = DecisionRecord(
                task_id=getattr(ctx, "task_id", "") or "browser_task",
                current_state=getattr(ctx, "current_milestone", "") or "RUNNING",
                context_version=getattr(ctx, "context_version", 1),
                model=provider_name,
                decision_type=DecisionType.BROWSER_ACTION.value,
                confidence=decision.confidence,
                latency=latency,
                result=decision.to_dict(),
                level=level,
            )
            get_decision_telemetry_store().record(rec)
        except Exception as e:
            logger.debug(f"[BrowserDecisionEngine] Telemetry recording skipped: {e}")


__all__ = [
    "DecisionProvider",
    "DeterministicDecisionProvider",
    "LayaDecisionProvider",
    "SemanticDecisionProvider",
    "LLMDecisionProvider",
    "BrowserDecisionEngine",
]
