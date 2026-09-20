"""
Generic Search Capability for Buddy P1.0.

Provides resilient search interaction on generic websites and search engines
using selector hierarchy and state-based waiting.
"""

from __future__ import annotations

import time
import urllib.parse
from typing import List, Optional
from logs.logger import logger

from core.models import ActionResult
from services.browser.browser_intent import BrowserIntent, BrowserAction
from services.browser.browser_session import BrowserSession
from services.browser.browser_verifier import BrowserVerifier, wait_until
from services.browser.browser_result import create_browser_success, create_browser_failure, BrowserErrorType
from services.browser.website_resolver import get_canonical_url
from services.browser.browser_capability_registry import BrowserCapability

# Resilient search input selectors tried in strict hierarchy order
_GENERIC_SEARCH_SELECTORS = [
    'input[type="search"]',
    'input[name="q"]',
    'input[name="query"]',
    'input[name="search"]',
    'input[aria-label*="Search" i]',
    'input[placeholder*="Search" i]',
    'textarea[name="q"]',
    'input[type="text"]',
]

# Standard search engine templates for direct query formatting
_ENGINE_TEMPLATES = {
    "google": "https://www.google.com/search?q={query}",
    "bing": "https://www.bing.com/search?q={query}",
    "github": "https://github.com/search?q={query}",
    "duckduckgo": "https://duckduckgo.com/?q={query}",
}


class GenericSearchCapability(BrowserCapability):
    """Fallback search capability across general websites and search engines."""

    @property
    def name(self) -> str:
        return "generic_search"

    @property
    def priority(self) -> int:
        return 15  # Fallback search

    def can_handle(self, intent: BrowserIntent) -> bool:
        return intent.action in (BrowserAction.SEARCH.value, "browser_search")

    def execute(self, intent: BrowserIntent, session: BrowserSession) -> ActionResult:
        start_time = time.time()
        session.check_cancelled()

        query = intent.query or intent.parameters.get("query", "")
        site = intent.site or intent.parameters.get("engine", "google")

        logger.info(f"[BROWSER][SEARCH] Generic search | site='{site}' query='{query}'")

        # 1. Search engine direct URL optimization (if engine is known)
        if site in _ENGINE_TEMPLATES:
            encoded_query = urllib.parse.quote_plus(query)
            target_url = _ENGINE_TEMPLATES[site].format(query=encoded_query)
            nav_ok = session.navigate_to(target_url)
            duration_ms = round((time.time() - start_time) * 1000.0, 1)

            if not nav_ok:
                return create_browser_failure(
                    action="browser_search",
                    error_type=BrowserErrorType.NAVIGATION_FAILED.value,
                    message=f"Failed to navigate search engine {site}",
                    site=site,
                    duration_ms=duration_ms
                )

            # Verification
            verif_res = BrowserVerifier.verify_search_results(
                session.active_page,
                container_selectors=["#search", "#rso", ".b_algo", ".repo-list", "[data-testid='results-list']"],
                query=query,
                timeout_sec=8.0
            )

            return create_browser_success(
                action="browser_search",
                message=f"Found search results for '{query}' on {site.title()}.",
                site=site,
                data={"query": query, "url": target_url},
                duration_ms=duration_ms,
                verified=verif_res.verified,
                verification_status=verif_res.verification_status
            )

        # 2. In-Page Interactive Search
        # A. Ensure we are on target website
        canonical = get_canonical_url(site)
        session.navigate_to(canonical)
        session.check_cancelled()

        page = session.active_page
        if not page:
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            return create_browser_failure(
                action="browser_search",
                error_type=BrowserErrorType.NAVIGATION_FAILED.value,
                message="Browser page not accessible.",
                site=site,
                duration_ms=duration_ms
            )

        # B. Check Friction State
        friction = session.detect_friction_state(page)
        if friction:
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            return create_browser_failure(
                action="browser_search",
                error_type=friction.value,
                message=f"{site.title()} requires authentication or bot check.",
                site=site,
                duration_ms=duration_ms
            )

        # C. Selector Hierarchy to find search box
        search_input = None
        for sel in _GENERIC_SEARCH_SELECTORS:
            try:
                loc = page.locator(sel).first
                if loc.is_visible(timeout=500):
                    search_input = loc
                    logger.info(f"[BROWSER][STRATEGY] Found search box via Tier 2 selector: '{sel}'")
                    break
            except Exception:
                pass

        if not search_input:
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            return create_browser_failure(
                action="browser_search",
                error_type=BrowserErrorType.ELEMENT_NOT_FOUND.value,
                message=f"Could not locate search box on {site}.",
                site=site,
                duration_ms=duration_ms
            )

        # D. Enter query and submit
        try:
            search_input.click()
            search_input.fill(query)
            search_input.press("Enter")
            logger.info(f"[BROWSER][SEARCH] Submitted search query='{query}' on '{site}'")
        except Exception as exc:
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            return create_browser_failure(
                action="browser_search",
                error_type=BrowserErrorType.ELEMENT_NOT_FOUND.value,
                message=f"Error typing into search input: {exc}",
                site=site,
                duration_ms=duration_ms
            )

        # E. Verify search state
        verif_res = BrowserVerifier.verify_search_results(
            page,
            container_selectors=["[role='main']", "#results", ".search-results", "#content"],
            query=query,
            timeout_sec=8.0
        )
        duration_ms = round((time.time() - start_time) * 1000.0, 1)

        return create_browser_success(
            action="browser_search",
            message=f"Searched for '{query}' on {site.title()}.",
            site=site,
            data={"query": query},
            duration_ms=duration_ms,
            verified=verif_res.verified,
            verification_status=verif_res.verification_status
        )
