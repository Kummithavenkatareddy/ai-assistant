"""
JioHotstar Capability for Buddy P1.0.

Provides deterministic JioHotstar navigation, content search, and sports discovery
with strict safeguards against automated subscription payments.
"""

from __future__ import annotations

import time
import urllib.parse
from typing import Optional, List, Dict, Any
from logs.logger import logger

from core.models import ActionResult
from services.browser.browser_intent import BrowserIntent, BrowserAction
from services.browser.browser_session import BrowserSession
from services.browser.browser_verifier import BrowserVerifier, wait_until
from services.browser.browser_result import create_browser_success, create_browser_failure, BrowserErrorType
from services.browser.browser_capability_registry import BrowserCapability

HOTSTAR_HOME = "https://www.hotstar.com"
HOTSTAR_SEARCH_URL = "https://www.hotstar.com/in/explore?search_query={query}"


class HotstarCapability(BrowserCapability):
    """Dedicated capability for JioHotstar streaming and sports content."""

    @property
    def name(self) -> str:
        return "hotstar"

    @property
    def priority(self) -> int:
        return 85

    def can_handle(self, intent: BrowserIntent) -> bool:
        return intent.site == "hotstar" or (
            intent.url and "hotstar.com" in intent.url
        )

    def execute(self, intent: BrowserIntent, session: BrowserSession) -> ActionResult:
        start_time = time.time()
        session.check_cancelled()

        action = intent.action
        query = intent.query or intent.parameters.get("query", "")

        # Strict safety check on transaction keywords
        raw_cmd = intent.raw_text.lower()
        if any(w in raw_cmd for w in ["subscribe", "pay", "order", "buy", "upgrade"]):
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            logger.warning(f"[BROWSER][SAFETY] Subscription transaction detected for Hotstar: '{raw_cmd}'. Permission required.")
            return create_browser_failure(
                action="hotstar_subscription",
                error_type=BrowserErrorType.PERMISSION_REQUIRED.value,
                message="Hotstar subscription upgrades require explicit user confirmation.",
                site="hotstar",
                duration_ms=duration_ms
            )

        # A. Open Hotstar Home
        if action == BrowserAction.OPEN_WEBSITE.value and not query:
            nav_ok = session.navigate_to(HOTSTAR_HOME)
            duration_ms = round((time.time() - start_time) * 1000.0, 1)

            if not nav_ok:
                return create_browser_failure(
                    action="browser_open",
                    error_type=BrowserErrorType.NAVIGATION_FAILED.value,
                    message="Failed to open Hotstar.",
                    site="hotstar",
                    duration_ms=duration_ms
                )

            verif_res = BrowserVerifier.verify_domain_match("hotstar.com", session.active_url)
            return create_browser_success(
                action="browser_open",
                message="Opened JioHotstar.",
                site="hotstar",
                data={"url": HOTSTAR_HOME},
                duration_ms=duration_ms,
                verified=verif_res.verified,
                verification_status=verif_res.verification_status
            )

        # B. Search Content / Sports on Hotstar
        if not query and intent.parameters.get("target"):
            query = intent.parameters["target"]

        if not query:
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            return create_browser_failure(
                action="browser_search",
                error_type=BrowserErrorType.AMBIGUOUS.value,
                message="No search query provided for Hotstar.",
                site="hotstar",
                duration_ms=duration_ms
            )

        logger.info(f"[BROWSER][SEARCH] Hotstar search query='{query}'")

        # Navigate directly to Hotstar search explore URL
        search_url = HOTSTAR_SEARCH_URL.format(query=urllib.parse.quote_plus(query))
        nav_ok = session.navigate_to(search_url)

        session.check_cancelled()
        page = session.active_page

        if not nav_ok or not page:
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            return create_browser_failure(
                action="browser_search",
                error_type=BrowserErrorType.NAVIGATION_FAILED.value,
                message=f"Failed to navigate Hotstar search for '{query}'.",
                site="hotstar",
                duration_ms=duration_ms
            )

        # Check friction state
        friction = session.detect_friction_state(page)
        if friction:
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            return create_browser_failure(
                action="browser_search",
                error_type=friction.value,
                message="Hotstar requires authentication or verification.",
                site="hotstar",
                duration_ms=duration_ms
            )

        # Wait for tray cards / search items
        card_selectors = [
            "[data-testid='tray-card']",
            ".tray-container",
            "a[href*='/movies/']",
            "a[href*='/shows/']",
            "a[href*='/sports/']",
            "[data-testid='search-card']",
            ".search-wrap"
        ]

        def find_cards():
            for sel in card_selectors:
                try:
                    cards = page.locator(sel).all()
                    if len(cards) > 0:
                        return cards
                except Exception:
                    pass
            return None

        cards = wait_until(find_cards, timeout_sec=8.0, poll_interval_sec=0.2)
        duration_ms = round((time.time() - start_time) * 1000.0, 1)

        result_items: List[str] = []
        if cards:
            for c in cards[:8]:
                try:
                    title_text = c.inner_text().strip().split("\n")[0]
                    if title_text and title_text not in result_items:
                        result_items.append(title_text)
                except Exception:
                    pass

        is_verified = len(result_items) > 0 or (page and "hotstar.com" in page.url)
        return create_browser_success(
            action="browser_search",
            message=f"Found Hotstar results for '{query}'.",
            site="hotstar",
            data={
                "query": query,
                "items": result_items[:5],
                "result_count": len(result_items)
            },
            duration_ms=duration_ms,
            verified=is_verified,
            verification_status="RESULTS_FOUND" if result_items else "DOMAIN_MATCH"
        )
