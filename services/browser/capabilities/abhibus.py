"""
AbhiBus Capability for Buddy P1.0.

Provides deterministic bus search on AbhiBus with city/date normalization
and strict safeguards preventing automated booking or payments.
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
from services.browser.date_normalizer import normalize_city, normalize_date

ABHIBUS_HOME = "https://www.abhibus.com"


class AbhiBusCapability(BrowserCapability):
    """Dedicated capability for AbhiBus bus search and schedule discovery."""

    @property
    def name(self) -> str:
        return "abhibus"

    @property
    def priority(self) -> int:
        return 85

    def can_handle(self, intent: BrowserIntent) -> bool:
        return intent.site == "abhibus" or (
            intent.url and "abhibus.com" in intent.url
        ) or (
            intent.action == BrowserAction.SEARCH_BUS.value and intent.site != "redbus"
        )

    def execute(self, intent: BrowserIntent, session: BrowserSession) -> ActionResult:
        start_time = time.time()
        session.check_cancelled()

        origin = intent.origin or intent.parameters.get("origin", "")
        dest = intent.destination or intent.parameters.get("destination", "")
        travel_date = intent.travel_date or intent.parameters.get("travel_date", "")

        norm_origin, origin_ambig = normalize_city(origin)
        norm_dest, dest_ambig = normalize_city(dest)
        date_clean = normalize_date(travel_date) if travel_date else normalize_date("today")

        # Safety check against booking / payment commits
        raw_cmd = intent.raw_text.lower()
        if any(w in raw_cmd for w in ["book the", "pay for", "reserve seat", "checkout"]):
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            logger.warning(f"[BROWSER][SAFETY] Booking payment commit detected for AbhiBus: '{raw_cmd}'. Permission required.")
            return create_browser_failure(
                action="abhibus_booking",
                error_type=BrowserErrorType.PERMISSION_REQUIRED.value,
                message="Committing a bus booking or payment requires explicit user confirmation.",
                site="abhibus",
                duration_ms=duration_ms
            )

        # Ambiguous cities check
        if origin_ambig or dest_ambig or (not norm_origin and not norm_dest):
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            return create_browser_failure(
                action="bus_search",
                error_type=BrowserErrorType.AMBIGUOUS.value,
                message="Please specify both the starting city and destination for bus search.",
                site="abhibus",
                duration_ms=duration_ms
            )

        # Default origin to Bengaluru if only destination provided
        if not norm_origin and norm_dest:
            norm_origin = "Bengaluru"

        logger.info(f"[BROWSER][SEARCH] AbhiBus: from='{norm_origin}' to='{norm_dest}' date='{date_clean}'")

        # 1. Format Search URL: https://www.abhibus.com/bus_search/{Origin}/{Destination}/{Date}/O
        search_url = f"https://www.abhibus.com/bus_search/{norm_origin}/{norm_dest}/{date_clean}/O"
        nav_ok = session.navigate_to(search_url)

        session.check_cancelled()
        page = session.active_page

        if not nav_ok or not page:
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            return create_browser_failure(
                action="bus_search",
                error_type=BrowserErrorType.NAVIGATION_FAILED.value,
                message=f"Failed to navigate AbhiBus search for {norm_origin} to {norm_dest}.",
                site="abhibus",
                duration_ms=duration_ms
            )

        # 2. Check friction state (bot detection / captcha)
        friction = session.detect_friction_state(page)
        if friction:
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            return create_browser_failure(
                action="bus_search",
                error_type=friction.value,
                message="AbhiBus requires verification.",
                site="abhibus",
                duration_ms=duration_ms
            )

        # 3. Wait for bus service cards to render
        card_selectors = [
            "[id*='service-unit-']",
            ".card-body",
            ".bus-card",
            "[data-testid='service-item']",
            "text='Buses Found'",
            "text='Select Seat'"
        ]

        def find_buses():
            for sel in card_selectors:
                try:
                    cards = page.locator(sel).all()
                    if len(cards) > 0:
                        return cards
                except Exception:
                    pass
            return None

        bus_cards = wait_until(find_buses, timeout_sec=8.0, poll_interval_sec=0.25)
        duration_ms = round((time.time() - start_time) * 1000.0, 1)

        bus_count = len(bus_cards) if bus_cards else 0
        is_verified = bus_count > 0 or ("abhibus.com" in page.url)

        return create_browser_success(
            action="bus_search",
            message=f"Found buses from {norm_origin} to {norm_dest} on {date_clean}.",
            site="abhibus",
            data={
                "origin": norm_origin,
                "destination": norm_dest,
                "date": date_clean,
                "bus_count": bus_count,
                "search_url": page.url
            },
            duration_ms=duration_ms,
            verified=is_verified,
            verification_status="RESULTS_FOUND" if bus_count > 0 else "DOMAIN_MATCH"
        )
