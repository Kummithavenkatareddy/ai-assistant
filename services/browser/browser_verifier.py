"""
Browser Verifier and State-Based Polling for Buddy P1.0.

Provides deterministic verification of browser actions without arbitrary sleep delays.
Uses bounded polling on DOM state, URL changes, and result containers.
"""

from __future__ import annotations

import time
from typing import Callable, Any, Optional, List, Tuple
from logs.logger import logger
from browser.browser_controller import BrowserVerificationResult


def wait_until(
    condition_fn: Callable[[], Any],
    timeout_sec: float = 10.0,
    poll_interval_sec: float = 0.1,
    initial_debounce_sec: float = 0.15
) -> Any:
    """
    Polls condition_fn until it returns a truthy value or timeout expires.
    Avoids arbitrary fixed sleeps with responsive state-based waits.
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


class BrowserVerifier:
    """
    Provides verification strategies for URLs, search results, and page contents.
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


def urllib_clean(text: str) -> str:
    import urllib.parse
    return urllib.parse.quote_plus(text.lower().strip())
