"""
AbhiBus travel adapter.
Supports bus schedule discovery; ticket purchasing returns CAPABILITY_NOT_SUPPORTED.
"""

from __future__ import annotations

import time
import urllib.parse
from contracts.action_result import ActionResult
from capabilities.browser.search.website_adapter import WebsiteAdapter
from capabilities.browser.drivers.chrome.chrome_controller import ChromeController
from capabilities.browser.date_normalizer import normalize_city_name, normalize_date


class AbhiBusAdapter(WebsiteAdapter):
    site_id = "abhibus"
    domains = ["abhibus.com"]

    def search(self, query: str = "", **kwargs) -> ActionResult:
        start_time = time.time()
        origin = kwargs.get("origin") or ""
        destination = kwargs.get("destination") or ""
        travel_date = kwargs.get("travel_date") or "today"

        # If origin and destination provided in kwargs or extracted
        if origin and destination:
            norm_origin = normalize_city_name(origin)
            norm_dest = normalize_city_name(destination)
            norm_date = normalize_date(travel_date)
            url = f"https://www.abhibus.com/bus-search/{norm_origin.lower()}/{norm_dest.lower()}/{norm_date}"
            msg = f"Showing buses from {norm_origin} to {norm_dest} for {norm_date} on AbhiBus"
        elif query:
            clean = query.strip()
            encoded = urllib.parse.quote(clean)
            url = f"https://www.abhibus.com/bus-search?q={encoded}"
            msg = f"Searched AbhiBus for '{clean}'"
        else:
            url = "https://www.abhibus.com"
            msg = "Opened AbhiBus"

        chrome = ChromeController.get()
        res = chrome.navigate_url(url, reuse_tab=False)
        duration_ms = (time.time() - start_time) * 1000

        return ActionResult(
            success=res.success,
            action="abhibus_search",
            message=msg,
            data={"origin": origin, "destination": destination, "url": url},
            duration_ms=duration_ms,
            verified=res.verified,
            verification_status=res.verification_status,
            error_type=res.error_type
        )

    def book_ticket(self, *args, **kwargs) -> ActionResult:
        """Booking tickets is gated and not autonomously executable."""
        return ActionResult(
            success=False,
            action="abhibus_book",
            message="Autonomous bus ticket booking and payment is not supported in this phase.",
            verified=False,
            verification_status="CAPABILITY_NOT_SUPPORTED",
            error_type="CAPABILITY_NOT_SUPPORTED"
        )
