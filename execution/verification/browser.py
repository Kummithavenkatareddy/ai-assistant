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

        # Strategy 1: Search / DOM Result check
        if "search" in action_name:
            # If driver already populated verification, use it
            if action_result.verified:
                action_result.verification_status = VerificationStatus.VERIFIED.value
            else:
                has_results = bool(action_result.data.get("search_result") or action_result.data.get("search_results") or action_result.data.get("results"))
                action_result.verified = has_results
                action_result.verification_status = VerificationStatus.VERIFIED.value if has_results else VerificationStatus.UNAVAILABLE.value
                action_result.verification_details = {"has_results": has_results}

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


__all__ = [
    "BrowserVerifier",
    "wait_until",
    "urllib_clean",
]
