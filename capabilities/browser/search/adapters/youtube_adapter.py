"""
YouTube website adapter.
Provides deterministic YouTube search using CDP, in-page search box, or query URL navigation.
"""

from __future__ import annotations

import time
import urllib.parse
from typing import Optional, Any
from logs.logger import logger
from contracts.action_result import ActionResult
from capabilities.browser.search.website_adapter import WebsiteAdapter
from capabilities.browser.drivers.chrome.chrome_controller import ChromeController


class YouTubeAdapter(WebsiteAdapter):
    site_id = "youtube"
    domains = ["youtube.com", "youtu.be"]

    def search(self, query: str, **kwargs) -> ActionResult:
        start_time = time.time()
        if not query or not query.strip():
            return ActionResult(
                success=False,
                action="youtube_search",
                message="Cannot search YouTube with an empty query.",
                duration_ms=0,
                verified=False,
                verification_status="SEARCH_SUBMIT_FAILED",
                error_type="SEARCH_SUBMIT_FAILED"
            )

        clean_query = query.strip()
        encoded = urllib.parse.quote(clean_query)
        search_url = f"https://www.youtube.com/results?search_query={encoded}"

        chrome = ChromeController.get()
        state = chrome.get_chrome_state()

        # 1. Ensure Chrome is running and focused
        is_ready, state, msg = chrome.ensure_chrome_ready(target_url=search_url)
        if not is_ready:
            duration_ms = (time.time() - start_time) * 1000
            return ActionResult(
                success=False,
                action="youtube_search",
                message=f"Failed to focus or launch Chrome for YouTube search ({msg}).",
                duration_ms=duration_ms,
                verified=False,
                verification_status=msg,
                error_type=msg
            )

        # 2. Check if active window is already on YouTube
        is_on_youtube = "youtube" in state.title.lower()

        # If already on YouTube, try in-page search box focus via '/' shortcut or address bar
        navigated = False
        if is_on_youtube:
            logger.info("[YouTubeAdapter] Already on YouTube. Focusing search input via keyboard shortcut '/'...")
            try:
                import ctypes
                u32 = ctypes.windll.user32
                VK_OEM_2 = 0xBF  # '/' key
                KEYEVENTF_KEYUP = 0x0002
                u32.keybd_event(VK_OEM_2, 0, 0, 0)
                time.sleep(0.05)
                u32.keybd_event(VK_OEM_2, 0, KEYEVENTF_KEYUP, 0)
                time.sleep(0.1)

                # Paste query and press Enter
                chrome.navigation_controller.paste_and_submit_url(clean_query)
                navigated = True
            except Exception as exc:
                logger.debug(f"[YouTubeAdapter] In-page search attempt failed: {exc}")

        if not navigated:
            # Fallback to direct URL navigation via address bar
            res = chrome.navigate_url(search_url, reuse_tab=False)
            duration_ms = (time.time() - start_time) * 1000
            return ActionResult(
                success=res.success,
                action="youtube_search",
                message=f"Searched YouTube for '{clean_query}'",
                data={"query": clean_query, "url": search_url},
                duration_ms=duration_ms,
                verified=res.verified,
                verification_status=res.verification_status,
                error_type=res.error_type
            )

        duration_ms = (time.time() - start_time) * 1000
        verif_ok, verif_stat = chrome.verify_url_opened(search_url)
        return ActionResult(
            success=True,
            action="youtube_search",
            message=f"Searched YouTube for '{clean_query}'",
            data={"query": clean_query, "url": search_url},
            duration_ms=duration_ms,
            verified=verif_ok,
            verification_status=verif_stat
        )
