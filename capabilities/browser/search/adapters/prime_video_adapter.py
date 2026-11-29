"""
Prime Video streaming adapter.
"""

from __future__ import annotations

import time
import urllib.parse
from contracts.action_result import ActionResult
from capabilities.browser.search.website_adapter import WebsiteAdapter
from capabilities.browser.drivers.chrome.chrome_controller import ChromeController


class PrimeVideoAdapter(WebsiteAdapter):
    site_id = "prime"
    domains = ["primevideo.com", "amazon.com/primevideo"]

    def search(self, query: str, **kwargs) -> ActionResult:
        start_time = time.time()
        clean = query.strip()
        encoded = urllib.parse.quote(clean)
        url = f"https://www.primevideo.com/search/ref=atv_nb_sr?phrase={encoded}"

        chrome = ChromeController.get()
        res = chrome.navigate_url(url, reuse_tab=False)
        duration_ms = (time.time() - start_time) * 1000

        return ActionResult(
            success=res.success,
            action="prime_video_search",
            message=f"Searched Prime Video for '{clean}'",
            data={"query": clean, "url": url},
            duration_ms=duration_ms,
            verified=res.verified,
            verification_status=res.verification_status,
            error_type=res.error_type
        )
