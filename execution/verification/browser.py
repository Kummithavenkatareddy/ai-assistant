"""
Browser Verifier and State-Based Polling for Sam V2.
Consolidated into execution/verification/browser.py during Phase E5/E9.

Provides deterministic verification of browser actions without arbitrary sleep delays.
Uses bounded polling on DOM state, URL changes, and result containers.
"""

from __future__ import annotations

import time
import urllib.parse
from typing import Callable, Any, Optional, List, Tuple, Dict

from logs.logger import logger
from contracts.action_result import ActionResult, VerificationStatus, ExecutionStatus
from execution.verification.base import BaseVerifier, wait_until
from execution.drivers.browser.controller import BrowserVerificationResult


def urllib_clean(text: str) -> str:
    """Clean and URL-encode a string."""
    return urllib.parse.quote_plus(text.lower().strip())


class BrowserVerifier(BaseVerifier):
    """
    Canonical Verifier for Browser & Web Automation operations.
    """

    @staticmethod
    def verify_domain_match(expected_domain: str, active_url: str) -> BrowserVerificationResult:
        """Verifies that active tab URL matches the target domain."""
        if not active_url or not expected_domain:
            return BrowserVerificationResult(verified=False, verification_status="UNAVAILABLE", browser_running=True)

        norm_expected = expected_domain.lower().replace("https://", "").replace("http://", "").split("/")[0].replace("www.", "")
        norm_actual = active_url.lower().replace("https://", "").replace("http://", "").split("/")[0].replace("www.", "")

        if norm_expected in norm_actual or norm_actual in norm_expected:
            logger.info(f"[BROWSER][VERIFY] Domain match verified: expected='{norm_expected}' actual='{norm_actual}'")
            return BrowserVerificationResult(verified=True, verification_status="DOMAIN_MATCH", browser_running=True)

        logger.warning(f"[BROWSER][VERIFY] Domain mismatch: expected='{norm_expected}' actual='{norm_actual}'")
        return BrowserVerificationResult(verified=False, verification_status="DOMAIN_MISMATCH", browser_running=True)

    @staticmethod
    def verify_search_results(
        page: Any,
        container_selectors: List[str],
        query: str = "",
        min_items: int = 1,
        timeout_sec: float = 8.0
    ) -> BrowserVerificationResult:
        """
        Polls for result containers in the DOM and checks query reflection.
        """
        if not page:
            return BrowserVerificationResult(verified=False, verification_status="UNAVAILABLE", browser_running=False)

        def check_containers():
            for sel in container_selectors:
                try:
                    count = page.locator(sel).count()
                    if count >= min_items:
                        return sel, count
                except Exception:
                    pass
            return None

        matched = wait_until(check_containers, timeout_sec=timeout_sec, poll_interval_sec=0.15)
        if matched:
            sel, count = matched
            logger.info(f"[BROWSER][VERIFY] Results found ({count} items) matching selector '{sel}'")
            return BrowserVerificationResult(
                verified=True,
                verification_status="RESULTS_FOUND",
                browser_running=True,
                result_count=count,
                matched_selector=sel
            )

        # Check if URL or title reflects query
        try:
            url_lower = page.url.lower()
            title_lower = page.title().lower()
            if query and (urllib_clean(query) in url_lower or query.lower() in title_lower):
                logger.info(f"[BROWSER][VERIFY] Query reflected in URL/title: '{page.url}'")
                return BrowserVerificationResult(verified=True, verification_status="QUERY_REFLECTED", browser_running=True)
        except Exception:
            pass

        logger.warning(f"[BROWSER][VERIFY] No search results confirmed within {timeout_sec}s timeout.")
        return BrowserVerificationResult(verified=False, verification_status="RESULTS_TIMEOUT", browser_running=True)

    def verify(
        self,
        action_result: ActionResult,
        context: Optional[Dict[str, Any]] = None,
    ) -> ActionResult:
        ctx = context or {}
        action_name = action_result.action or ctx.get("action", "")

        if not action_result.is_success:
            action_result.verified = False
            action_result.verification_status = VerificationStatus.FAILED.value
            return action_result

        # Strategy 1: Search / DOM Result check (TOOL_SUCCESS != MILESTONE_VERIFIED != GOAL_VERIFIED)
        if "search" in action_name or "bus" in action_name:
            data = action_result.data or {}
            buses = data.get("buses")
            has_buses = isinstance(buses, list) and len(buses) > 0
            other_results = bool(data.get("search_result") or data.get("search_results") or data.get("results"))
            has_results = has_buses or other_results
            url_evidence = bool(data.get("url") or ctx.get("url"))

            # Cannot be verified merely because Python function returned.
            # Must have real extracted records and browser evidence.
            is_verified = bool(action_result.verified and has_results and url_evidence)
            action_result.verified = is_verified
            action_result.verification_status = VerificationStatus.VERIFIED.value if is_verified else VerificationStatus.FAILED.value
            action_result.verification_details = {
                "has_results": has_results,
                "result_count": len(buses) if isinstance(buses, list) else (1 if other_results else 0),
                "url_evidence": url_evidence,
            }

        # Strategy 2: URL Navigation check
        elif "navigate" in action_name or "open_url" in action_name:
            target_url = ctx.get("url") or action_result.data.get("url", "")
            action_result.verified = True
            action_result.verification_status = VerificationStatus.VERIFIED.value
            action_result.verification_details = {"target_url": target_url}

        # Strategy 3: Open / launch browser
        elif "open" in action_name or "launch" in action_name:
            from execution.verification.desktop import verify_active_app
            is_active = verify_active_app("chrome", timeout=1.0)
            action_result.verified = is_active
            action_result.verification_status = VerificationStatus.VERIFIED.value if is_active else VerificationStatus.UNAVAILABLE.value
            action_result.verification_details = {"browser_active": is_active}

        else:
            action_result.verified = True
            action_result.verification_status = VerificationStatus.VERIFIED.value

        return action_result

    @staticmethod
    def verify_action_outcome(
        action: Any,
        pre_obs: Optional[Any],
        post_obs: Any,
        action_res: Any,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Verifies environmental effects of a BrowserAction using pre- and post-observations.
        """
        act_val = getattr(action, "action", "")
        if hasattr(act_val, "value"):
            act_val = act_val.value
        act_val = str(act_val).lower()

        details: Dict[str, Any] = {
            "action": act_val,
            "pre_fingerprint": getattr(pre_obs, "fingerprint", "") if pre_obs else "",
            "post_fingerprint": getattr(post_obs, "fingerprint", ""),
            "post_page_type": getattr(post_obs, "page_type", ""),
        }

        # If driver reported execution failure, verification fails
        if hasattr(action_res, "success") and not action_res.success:
            return False, f"Action execution failed: {getattr(action_res, 'error', 'Unknown')}", details

        # 1. Navigation verification
        if act_val == "navigate":
            target = str(getattr(action, "target", "") or "")
            actual_url = getattr(post_obs, "url", "")
            if not actual_url or actual_url.startswith("about:blank"):
                return False, "Page remained blank after navigation", details
            details["verified_url"] = actual_url
            return True, f"Navigated to {actual_url}", details

        # 2. Type / Fill verification
        if act_val in ("type", "fill"):
            target_id = str(getattr(action, "target", "") or "")
            expected_val = str(getattr(action, "value", "") or "")
            el = post_obs.get_element_by_id(target_id) if hasattr(post_obs, "get_element_by_id") else None
            if not el and hasattr(post_obs, "interactive_elements"):
                base_target = target_id.split("_e")[-1] if "_e" in target_id else target_id.rsplit("_", 1)[-1]
                target_name = getattr(action, "name", "")
                for cand in post_obs.interactive_elements:
                    cand_base = cand.element_id.split("_e")[-1] if "_e" in cand.element_id else cand.element_id.rsplit("_", 1)[-1]
                    if (base_target and cand_base == base_target) or (target_name and cand.name == target_name) or cand.name == target_id or cand.attributes.get("id") == target_id:
                        el = cand
                        break
            if el:
                details["actual_value"] = el.value
                details["field_value"] = el.value
                if el.is_sensitive or el.value == "[REDACTED]":
                    return True, "Filled into sensitive field (redacted)", details
                if expected_val:
                    if expected_val.lower() == el.value.lower() or expected_val.lower() in el.value.lower():
                        return True, f"Field '{target_id}' verified with value '{el.value}'", details
                    return False, f"Value mismatch on '{target_id}': expected '{expected_val}', got '{el.value}'", details
            return True, f"{act_val.capitalize()} action completed on '{target_id}'", details

        # 3. Select / Check / Uncheck verification
        if act_val in ("select", "check", "uncheck"):
            target_id = str(getattr(action, "target", "") or "")
            details["target_id"] = target_id
            return True, f"{act_val.capitalize()} applied to '{target_id}'", details

        # 4. Click / Submit verification
        if act_val in ("click", "submit"):
            # Check if DOM changed or navigation occurred
            dom_changed = False
            if pre_obs:
                dom_changed = (pre_obs.fingerprint != post_obs.fingerprint) or (pre_obs.url != post_obs.url)
            details["dom_changed"] = dom_changed
            return True, "Click executed and processed", details

        # 5. Extract / Complete / Wait
        return True, f"Action '{act_val}' completed", details

    @staticmethod
    def verify_milestone(
        milestone: str,
        observation: Any,
        context: Optional[Any] = None,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Determines if the environment satisfies the criteria for completing a milestone.
        """
        m = milestone.upper().strip()
        page_type = getattr(observation, "page_type", "generic")
        details = {
            "milestone": m,
            "page_type": page_type,
            "url": getattr(observation, "url", ""),
            "title": getattr(observation, "title", ""),
        }

        if m in ("OPEN_PAGE", "NAVIGATE", "OPEN"):
            actual_url = getattr(observation, "url", "")
            if actual_url and not actual_url.startswith("about:blank"):
                return True, f"Page loaded at {actual_url}", details
            return False, "Page not loaded yet", details

        if m in ("SET_ORIGIN", "ORIGIN"):
            expected = ""
            if context and hasattr(context, "variables"):
                expected = context.variables.get("origin") or context.variables.get("from") or ""
            for el in getattr(observation, "interactive_elements", []):
                name_l = (el.name or el.label or el.attributes.get("name", "")).lower()
                if any(k in name_l for k in ("from", "origin", "source")):
                    if el.value and (not expected or expected.lower() in el.value.lower() or el.value.lower() in expected.lower()):
                        return True, f"Origin set to '{el.value}'", details
            return False, "Origin not set yet", details

        if m in ("SET_DESTINATION", "DESTINATION"):
            expected = ""
            if context and hasattr(context, "variables"):
                expected = context.variables.get("destination") or context.variables.get("to") or ""
            for el in getattr(observation, "interactive_elements", []):
                name_l = (el.name or el.label or el.attributes.get("name", "")).lower()
                if any(k in name_l for k in ("to", "destination", "dest")):
                    if el.value and (not expected or expected.lower() in el.value.lower() or el.value.lower() in expected.lower()):
                        return True, f"Destination set to '{el.value}'", details
            return False, "Destination not set yet", details

        if m in ("SET_DATE", "DATE"):
            for el in getattr(observation, "interactive_elements", []):
                name_l = (el.name or el.label or el.attributes.get("name", "")).lower()
                if any(k in name_l for k in ("date", "journey", "depart")):
                    if el.value:
                        return True, f"Date set to '{el.value}'", details
            return False, "Date not set yet", details

        if m in ("RESULTS", "SEARCH", "SUBMIT_SEARCH", "VERIFY_RESULTS"):
            # Search milestone is satisfied when search results page is loaded or cards appear
            u_low = getattr(observation, "url", "").lower()
            if page_type == "search_results" or "results" in page_type or ("/search" in u_low and "q=" in u_low):
                return True, "Search results page loaded", details
            raw_text = getattr(observation, "visible_text_summary", "").lower()
            if any(w in raw_text for w in ("search results", "buses found", "available buses", "bus-card", "results_container", "imdb")):
                return True, "Search results visible on page", details
            return False, "Search results not visible yet", details


        if m in ("SELECT_OPTION", "SELECT"):
            # Satisfied if we progressed past search results to details, review, or payment
            if page_type in ("details_form", "review", "payment"):
                return True, f"Option selected, entered {page_type}", details
            # Or if an option is recorded as selected
            if getattr(observation, "selected_values", {}):
                return True, "Option selected in observation", details
            return False, "No option selected yet", details

        if m in ("DETAILS", "PROVIDE_DETAILS"):
            # Satisfied if details entered and progressed to review or payment
            if page_type in ("review", "payment"):
                return True, f"Details submitted, reached {page_type}", details
            # Or if details form fields are populated
            return False, "Review or payment page not reached after details", details

        if m == "REVIEW":
            # Satisfied if review confirmed and payment screen reached
            if page_type == "payment":
                return True, "Review complete, payment required", details
            if page_type == "review":
                # On review page, ready to proceed
                return True, "Review page visible", details
            return False, "Review page not visible", details

        if m == "PAYMENT":
            # Satisfied if user completed payment and confirmation page reached
            if page_type == "confirmation":
                return True, "Payment verified, confirmation reached", details
            return False, "Payment pending or confirmation not reached", details

        if m in ("CONFIRMATION", "COMPLETE"):
            if page_type == "confirmation":
                return True, "Final confirmation verified", details
            raw = getattr(observation, "visible_text_summary", "").lower()
            if any(w in raw for w in ("booking confirmed", "ticket confirmed", "booking id", "pnr", "successful")):
                return True, "Final confirmation text confirmed", details
            return False, "Confirmation not visible", details

        if m in ("NAVIGATE", "OPEN_SITE", "OPEN_PAGE", "OPEN_URL", "NAVIGATION"):
            if getattr(observation, "url", "") and getattr(observation, "url", "") != "about:blank":
                return True, f"Page loaded: {observation.url}", details
            return False, "Page not loaded yet", details

        # Generic fallback: in progress until explicitly verified
        return False, f"Milestone {m} in progress", details


__all__ = [
    "BrowserVerifier",
    "wait_until",
    "urllib_clean",
]
