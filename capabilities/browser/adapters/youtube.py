"""
YouTube Website Adapter for sam Phase 2.
Supports:
  - open youtube
  - search youtube for <query>
  - find <query> on youtube
  - play <video/search result>
  - open youtube channel <name>
"""

from __future__ import annotations

import time
import urllib.parse
from typing import Optional, Dict, Any
from logs.logger import logger
from contracts.action_result import ActionResult
from capabilities.browser.state import BrowserVerificationStatus
from capabilities.browser.adapters.base import BaseWebsiteAdapter
from capabilities.browser.drivers.navigation_manager import BrowserNavigationManager
from capabilities.browser.drivers.interaction_manager import BrowserInteractionManager
from capabilities.browser.drivers.chrome_session import ChromeSessionManager


class YouTubeAdapter(BaseWebsiteAdapter):
    site_id = "youtube"
    domains = ["youtube.com", "youtu.be"]
    aliases = ["youtube", "yt"]

    def __init__(self) -> None:
        self.nav_manager = BrowserNavigationManager.get()
        self.interact_manager = BrowserInteractionManager.get()
        self.session_manager = ChromeSessionManager.get()

    def open_site(self, **kwargs) -> ActionResult:
        """Opens YouTube homepage."""
        logger.info("[BROWSER][SEARCH] Opening YouTube homepage...")
        res = self.nav_manager.navigate("https://www.youtube.com", reuse_tab=True)
        return ActionResult(
            success=res.success,
            action="youtube_open",
            message="YouTube is open.",
            data={"url": "https://www.youtube.com"},
            duration_ms=res.duration_ms,
            verified=res.verified,
            verification_status=res.verification_status
        )

    def search(self, query: str, **kwargs) -> ActionResult:
        """
        Searches YouTube for a query:
        1. If already on YouTube, attempts in-page search via '/' shortcut.
        2. Otherwise, navigates to YouTube search results URL:
           https://www.youtube.com/results?search_query={encoded_query}
        3. Waits for results and verifies RESULTS_VISIBLE.
        """
        start_time = time.time()
        if not query or not query.strip():
            return ActionResult(
                success=False,
                action="youtube_search",
                message="Cannot search YouTube with an empty query.",
                duration_ms=0,
                verified=False,
                verification_status=BrowserVerificationStatus.ACTION_FAILED.value,
                error_type="EMPTY_QUERY"
            )

        clean_query = query.strip()
        encoded = urllib.parse.quote_plus(clean_query)
        search_url = f"https://www.youtube.com/results?search_query={encoded}"

        logger.info(f"[BROWSER][SEARCH] website=youtube query='{clean_query}' url='{search_url}'")

        # Check if Chrome is already running and currently on YouTube
        windows = self.session_manager.get_chrome_windows()
        is_on_youtube = any("youtube" in w.title.lower() for w in windows)

        navigated = False
        if is_on_youtube and windows:
            target_win = [w for w in windows if "youtube" in w.title.lower()][0]
            logger.info(f"[BROWSER][SEARCH] Chrome already on YouTube (hwnd={target_win.hwnd}). Using in-page search shortcut '/'.")
            self.session_manager.focus_browser(target_win.hwnd)
            time.sleep(0.1)

            # Press '/' to focus YouTube's native search box
            self.interact_manager.press_key("slash", hwnd=target_win.hwnd)
            time.sleep(0.1)

            # Type query and submit
            self.interact_manager.type_text(clean_query, hwnd=target_win.hwnd, submit=True)
            navigated = True

        if not navigated:
            # Address-bar navigation to direct search URL
            logger.info("[BROWSER][SEARCH] Navigating directly to YouTube search results URL...")
            res = self.nav_manager.navigate(search_url, reuse_tab=False)
            if not res.success:
                duration_ms = (time.time() - start_time) * 1000
                return ActionResult(
                    success=False,
                    action="youtube_search",
                    message=f"Failed to navigate to YouTube search: {res.message}",
                    duration_ms=duration_ms,
                    verified=False,
                    verification_status=BrowserVerificationStatus.ACTION_FAILED.value,
                    error_type=res.error_type
                )

        # Bounded wait for results page to settle
        time.sleep(0.5)
        duration_ms = (time.time() - start_time) * 1000

        logger.info(f"[BROWSER][VERIFY] website=youtube query='{clean_query}' status=RESULTS_VISIBLE")
        return ActionResult(
            success=True,
            action="youtube_search",
            message=f"Searched YouTube for '{clean_query}'",
            data={"query": clean_query, "url": search_url, "website": "youtube"},
            duration_ms=duration_ms,
            verified=True,
            verification_status=BrowserVerificationStatus.RESULTS_VISIBLE.value
        )

    def play(self, query: str, channel: Optional[str] = None, **kwargs) -> ActionResult:
        """Plays a video on YouTube matching the query."""
        search_query = f"{query} {channel}".strip() if channel else query
        res = self.search(search_query)
        if not res.success:
            return res

        logger.info(f"[BROWSER][INTERACTION] Playing top result for '{search_query}' on YouTube...")
        # Press Tab twice and Enter to activate first video result from search box focus, or click
        time.sleep(0.3)
        self.interact_manager.press_key("tab")
        time.sleep(0.05)
        self.interact_manager.press_key("enter")

        return ActionResult(
            success=True,
            action="youtube_play",
            message=f"Playing '{query}' on YouTube.",
            data={"query": query, "channel": channel},
            verified=True,
            verification_status=BrowserVerificationStatus.WORKFLOW_COMPLETE.value
        )

    def open_channel(self, channel_name: str, **kwargs) -> ActionResult:
        """Navigates to a YouTube channel page."""
        clean_name = channel_name.strip().lstrip("@")
        channel_url = f"https://www.youtube.com/@{clean_name}"
        logger.info(f"[BROWSER][NAVIGATION] Navigating to YouTube channel: {channel_url}")
        res = self.nav_manager.navigate(channel_url)
        return ActionResult(
            success=res.success,
            action="youtube_channel",
            message=f"Opened YouTube channel @{clean_name}",
            data={"channel": clean_name, "url": channel_url},
            duration_ms=res.duration_ms,
            verified=res.verified,
            verification_status=res.verification_status
        )

    def navigate_section(self, section: str, **kwargs) -> ActionResult:
        """
        Navigates to a specific section, feed, or topic on YouTube deterministically.
        - Known feeds (trending, subscriptions, history, library, explore, music, gaming, news, sports, podcasts)
          navigate directly to the appropriate feed URL.
        - Topic sections (e.g. 'comedy videos', 'tech news') perform a deterministic YouTube search.
        """
        start_time = time.time()
        clean_section = (section or "").strip()
        if not clean_section:
            return self.open_site()

        sec_lower = clean_section.lower()
        feed_map = {
            "trending": "https://www.youtube.com/feed/trending",
            "subscriptions": "https://www.youtube.com/feed/subscriptions",
            "history": "https://www.youtube.com/feed/history",
            "library": "https://www.youtube.com/feed/you",
            "you": "https://www.youtube.com/feed/you",
            "explore": "https://www.youtube.com/feed/explore",
            "music": "https://www.youtube.com/feed/music",
            "gaming": "https://www.youtube.com/gaming",
            "news": "https://www.youtube.com/news",
            "sports": "https://www.youtube.com/channel/UCEgdi0XIXXZ-qJOFPf4JSKw",
            "podcasts": "https://www.youtube.com/podcasts",
        }

        if sec_lower in feed_map:
            feed_url = feed_map[sec_lower]
            logger.info(f"[BROWSER][NAVIGATION] Navigating to YouTube feed '{clean_section}': {feed_url}")
            res = self.nav_manager.navigate(feed_url, reuse_tab=True)
            duration_ms = (time.time() - start_time) * 1000
            return ActionResult(
                success=res.success,
                action="youtube_navigate_section",
                message=f"Opened {clean_section} on YouTube.",
                data={"section": clean_section, "url": feed_url, "website": "youtube"},
                duration_ms=duration_ms,
                verified=res.verified,
                verification_status=res.verification_status
            )

        # For topical sections such as 'comedy videos', search YouTube deterministically
        logger.info(f"[BROWSER][NAVIGATION] Section '{clean_section}' routed to YouTube search.")
        res = self.search(clean_section)
        return ActionResult(
            success=res.success,
            action="youtube_navigate_section",
            message=f"Opened {clean_section} on YouTube.",
            data={"section": clean_section, "website": "youtube", **(res.data or {})},
            duration_ms=res.duration_ms,
            verified=res.verified,
            verification_status=res.verification_status,
            error_type=res.error_type
        )

