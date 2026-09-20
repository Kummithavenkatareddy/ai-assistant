"""
Amazon Prime Video Capability for Buddy P1.0.

Provides deterministic Prime Video navigation, search, and title discovery
with strict safeguards preventing automated purchases, rentals, or subscriptions.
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

PRIME_HOME = "https://www.primevideo.com"
PRIME_SEARCH_URL = "https://www.primevideo.com/search/ref=atv_nb_sr?phrase={query}"


class PrimeVideoCapability(BrowserCapability):
    """Dedicated capability for Amazon Prime Video."""

    @property
    def name(self) -> str:
        return "prime"

    @property
    def priority(self) -> int:
        return 85

    def can_handle(self, intent: BrowserIntent) -> bool:
        return intent.site == "prime" or (
            intent.url and "primevideo.com" in intent.url
        )

    def execute(self, intent: BrowserIntent, session: BrowserSession) -> ActionResult:
        start_time = time.time()
        session.check_cancelled()

        action = intent.action
        query = intent.query or intent.parameters.get("query", "")

        # Strict safety check on transaction keywords
        raw_cmd = intent.raw_text.lower()
        if any(w in raw_cmd for w in ["buy", "rent", "subscribe", "pay", "order"]):
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            logger.warning(f"[BROWSER][SAFETY] Transaction action detected for Prime Video: '{raw_cmd}'. Permission required.")
            return create_browser_failure(
                action="prime_video_transaction",
                error_type=BrowserErrorType.PERMISSION_REQUIRED.value,
                message="Prime Video purchases, rentals, or subscriptions require explicit confirmation.",
                site="prime",
                duration_ms=duration_ms
            )

        # A. Open Prime Video Home
        if action == BrowserAction.OPEN_WEBSITE.value and not query:
            nav_ok = session.navigate_to(PRIME_HOME)
            duration_ms = round((time.time() - start_time) * 1000.0, 1)

            if not nav_ok:
                return create_browser_failure(
                    action="browser_open",
                    error_type=BrowserErrorType.NAVIGATION_FAILED.value,
                    message="Failed to open Prime Video.",
                    site="prime",
                    duration_ms=duration_ms
                )

            verif_res = BrowserVerifier.verify_domain_match("primevideo.com", session.active_url)
            return create_browser_success(
                action="browser_open",
                message="Opened Prime Video.",
                site="prime",
                data={"url": PRIME_HOME},
                duration_ms=duration_ms,
                verified=verif_res.verified,
                verification_status=verif_res.verification_status
            )

        # B. Search Content on Prime Video
        if not query and intent.parameters.get("target"):
            query = intent.parameters["target"]

        if not query:
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            return create_browser_failure(
                action="browser_search",
                error_type=BrowserErrorType.AMBIGUOUS.value,
                message="No search query provided for Prime Video.",
                site="prime",
                duration_ms=duration_ms
            )

        logger.info(f"[BROWSER][SEARCH] Prime Video search query='{query}'")

        # Navigate directly to search URL
        search_url = PRIME_SEARCH_URL.format(query=urllib.parse.quote_plus(query))
        nav_ok = session.navigate_to(search_url)

        session.check_cancelled()
        page = session.active_page

        if not nav_ok or not page:
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            return create_browser_failure(
                action="browser_search",
                error_type=BrowserErrorType.NAVIGATION_FAILED.value,
                message=f"Failed to navigate Prime Video search for '{query}'.",
                site="prime",
                duration_ms=duration_ms
            )

        # Check friction state (login / bot check)
        friction = session.detect_friction_state(page)
        if friction:
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            return create_browser_failure(
                action="browser_search",
                error_type=friction.value,
                message="Prime Video requires authentication or bot check.",
                site="prime",
                duration_ms=duration_ms
            )

        # Wait for title cards / result elements
        card_selectors = [
            "[data-card-title]",
            "article[data-testid='card']",
            ".av-hover-wrapper",
            "a[href*='/detail/']",
            ".tst-packshot",
            "main"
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

        result_titles: List[str] = []
        if cards:
            for c in cards[:8]:
                try:
                    title_text = c.inner_text().strip().split("\n")[0]
                    if title_text and title_text not in result_titles:
                        result_titles.append(title_text)
                except Exception:
                    pass

        is_verified = len(result_titles) > 0 or (page and "primevideo.com" in page.url)
        return create_browser_success(
            action="browser_search",
            message=f"Found Prime Video results for '{query}'.",
            site="prime",
            data={
                "query": query,
                "titles": result_titles[:5],
                "result_count": len(result_titles)
            },
            duration_ms=duration_ms,
            verified=is_verified,
            verification_status="RESULTS_FOUND" if result_titles else "DOMAIN_MATCH"
        )
