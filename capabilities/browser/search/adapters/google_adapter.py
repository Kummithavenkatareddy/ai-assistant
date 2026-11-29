"""
Google search adapter.
"""

from __future__ import annotations

import time
import urllib.parse
from contracts.action_result import ActionResult
from capabilities.browser.search.website_adapter import WebsiteAdapter
from capabilities.browser.drivers.chrome.chrome_controller import ChromeController


class GoogleAdapter(WebsiteAdapter):
    site_id = "google"
    domains = ["google.com", "google.co.in"]

    def search(self, query: str, **kwargs) -> ActionResult:
        start_time = time.time()
        clean = query.strip()
        encoded = urllib.parse.quote(clean)
        url = f"https://www.google.com/search?q={encoded}"

        chrome = ChromeController.get()
        res = chrome.navigate_url(url, reuse_tab=False)
        duration_ms = (time.time() - start_time) * 1000

        return ActionResult(
            success=res.success,
            action="google_search",
            message=f"Searched Google for '{clean}'",
            data={"query": clean, "url": url},
            duration_ms=duration_ms,
            verified=res.verified,
            verification_status=res.verification_status,
            error_type=res.error_type
        )
