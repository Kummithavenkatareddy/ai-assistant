"""
BookMyShow entertainment and movie adapter.
Supports opening and search discovery; ticket booking and checkout return CAPABILITY_NOT_SUPPORTED.
"""

from __future__ import annotations

import time
import urllib.parse
from contracts.action_result import ActionResult
from capabilities.browser.search.website_adapter import WebsiteAdapter
from capabilities.browser.drivers.chrome.chrome_controller import ChromeController


class BookMyShowAdapter(WebsiteAdapter):
    site_id = "bookmyshow"
    domains = ["bookmyshow.com", "in.bookmyshow.com"]

    def search(self, query: str, **kwargs) -> ActionResult:
        start_time = time.time()
        clean = query.strip()
        city = kwargs.get("city", "bengaluru").lower()
        if not city:
            city = "bengaluru"

        encoded = urllib.parse.quote(clean)
        url = f"https://in.bookmyshow.com/explore/movies-{city}?searchQuery={encoded}"

        chrome = ChromeController.get()
        res = chrome.navigate_url(url, reuse_tab=False)
        duration_ms = (time.time() - start_time) * 1000

        return ActionResult(
            success=res.success,
            action="bookmyshow_search",
            message=f"Searched BookMyShow for '{clean}' in {city.capitalize()}",
            data={"query": clean, "city": city, "url": url},
            duration_ms=duration_ms,
            verified=res.verified,
            verification_status=res.verification_status,
            error_type=res.error_type
        )

    def book_tickets(self, *args, **kwargs) -> ActionResult:
        """Booking tickets is gated and not autonomously executable."""
        return ActionResult(
            success=False,
            action="bookmyshow_book",
            message="Autonomous ticket booking and seat purchase is not supported in this phase.",
            verified=False,
            verification_status="CAPABILITY_NOT_SUPPORTED",
            error_type="CAPABILITY_NOT_SUPPORTED"
        )
