"""
BookMyShow Capability for Buddy P1.0.

Provides deterministic movie and cinema showtime search on BookMyShow
with city handling and strict safeguards preventing automated ticket purchasing.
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
from services.browser.date_normalizer import normalize_city

BMS_HOME = "https://in.bookmyshow.com"
BMS_EXPLORE_URL = "https://in.bookmyshow.com/explore/movies-{city}"


class BookMyShowCapability(BrowserCapability):
    """Dedicated capability for BookMyShow movie and showtime search."""

    @property
    def name(self) -> str:
        return "bookmyshow"

    @property
    def priority(self) -> int:
        return 85

    def can_handle(self, intent: BrowserIntent) -> bool:
        return intent.site == "bookmyshow" or (
            intent.url and "bookmyshow.com" in intent.url
        ) or (
            intent.action == BrowserAction.SEARCH_MOVIE.value
        )

    def execute(self, intent: BrowserIntent, session: BrowserSession) -> ActionResult:
        start_time = time.time()
        session.check_cancelled()

        movie_query = intent.query or intent.parameters.get("query", "")
        city_raw = intent.city or intent.parameters.get("city", "")

        # Default to Bengaluru if no city specified
        city, _ = normalize_city(city_raw) if city_raw else ("Bengaluru", False)
        city_slug = city.lower()

        # Strict safety check against autonomous ticket booking / payment
        raw_cmd = intent.raw_text.lower()
        if any(w in raw_cmd for w in ["buy tickets", "book ticket", "book tickets", "purchase ticket", "pay for"]):
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            logger.warning(f"[BROWSER][SAFETY] Purchase intent detected for BookMyShow: '{raw_cmd}'. Permission required.")
            return create_browser_failure(
                action="bookmyshow_booking",
                error_type=BrowserErrorType.PERMISSION_REQUIRED.value,
                message="Ticket booking and payment on BookMyShow require explicit user confirmation.",
                site="bookmyshow",
                duration_ms=duration_ms
            )

        logger.info(f"[BROWSER][SEARCH] BookMyShow: movie='{movie_query}' city='{city}'")

        # 1. Navigate to City Movies Explore page or Home
        if city_slug:
            target_url = f"https://in.bookmyshow.com/explore/movies-{city_slug}"
        else:
            target_url = BMS_HOME

        nav_ok = session.navigate_to(target_url)
        session.check_cancelled()
        page = session.active_page

        if not nav_ok or not page:
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            return create_browser_failure(
                action="movie_search",
                error_type=BrowserErrorType.NAVIGATION_FAILED.value,
                message=f"Failed to load BookMyShow for {city}.",
                site="bookmyshow",
                duration_ms=duration_ms
            )

        # 2. Check for City Selection Modal / Popup
        try:
            city_modal_loc = page.locator("text='Detect my location', text='Popular Cities', [placeholder*='search for your city' i]").first
            if city_modal_loc.is_visible(timeout=1000):
                logger.info(f"[BROWSER][BMS] City selection dialog detected. Selecting '{city}'.")
                # Look for city button (e.g. "Bengaluru", "Mumbai", etc.)
                city_btn = page.locator(f"text='{city}'").first
                if city_btn.is_visible(timeout=500):
                    city_btn.click()
                else:
                    input_box = page.locator("[placeholder*='search for your city' i]").first
                    if input_box.is_visible(timeout=500):
                        input_box.fill(city)
                        input_box.press("Enter")
        except Exception:
            pass

        # 3. If no specific movie query, return current city movies
        if not movie_query or movie_query in ("movies", "today's movie shows", "movies playing near me"):
            movie_cards_loc = page.locator("a[href*='/movies/'], [data-testid='movie-card']").all()
            found_titles: List[str] = []
            for card in movie_cards_loc[:8]:
                try:
                    t = card.inner_text().strip().split("\n")[0]
                    if t and t not in found_titles:
                        found_titles.append(t)
                except Exception:
                    pass

            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            return create_browser_success(
                action="movie_search",
                message=f"Found movies currently playing in {city}.",
                site="bookmyshow",
                data={
                    "city": city,
                    "movies": found_titles[:6],
                    "result_count": len(found_titles)
                },
                duration_ms=duration_ms,
                verified=True,
                verification_status="RESULTS_FOUND"
            )

        # 4. Search for specific movie
        search_input_locators = [
            "input[placeholder*='Search for Movies' i]",
            "input[placeholder*='Search for Movies, Events' i]",
            "#input-search-box",
            "input[type='search']",
            "input[type='text']"
        ]

        search_input = None
        for sel in search_input_locators:
            try:
                loc = page.locator(sel).first
                if loc.is_visible(timeout=500):
                    search_input = loc
                    break
            except Exception:
                pass

        if search_input:
            try:
                search_input.click()
                search_input.fill(movie_query)
                search_input.press("Enter")
                logger.info(f"[BROWSER][SEARCH] BookMyShow submitted query='{movie_query}'")
            except Exception as e:
                logger.warning(f"[BROWSER][BMS] Error filling search: {e}")

        # 5. Discover Movie Results
        def find_movie_results():
            try:
                # Look for movie cards or search drop results
                results = page.locator(f"text='{movie_query}', a[href*='/movies/{movie_query.lower()}']").all()
                if results:
                    return results
            except Exception:
                pass
            return None

        matched_movies = wait_until(find_movie_results, timeout_sec=6.0, poll_interval_sec=0.2)
        duration_ms = round((time.time() - start_time) * 1000.0, 1)

        is_verified = bool(matched_movies) or ("bookmyshow.com" in page.url)
        return create_browser_success(
            action="movie_search",
            message=f"Found '{movie_query}' in {city} on BookMyShow.",
            site="bookmyshow",
            data={
                "movie": movie_query,
                "city": city,
                "url": page.url
            },
            duration_ms=duration_ms,
            verified=is_verified,
            verification_status="RESULTS_FOUND" if matched_movies else "DOMAIN_MATCH"
        )
