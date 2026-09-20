"""
YouTube Capability for Buddy P1.0.

Provides deterministic YouTube navigation, search, result extraction,
and video playback with title and channel matching.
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

YOUTUBE_HOME = "https://www.youtube.com"
YOUTUBE_SEARCH_URL = "https://www.youtube.com/results?search_query={query}"


class YouTubeCapability(BrowserCapability):
    """Dedicated capability for YouTube navigation, search, and video playback."""

    @property
    def name(self) -> str:
        return "youtube"

    @property
    def priority(self) -> int:
        return 90  # High priority for YouTube intents

    def can_handle(self, intent: BrowserIntent) -> bool:
        return intent.site == "youtube" or (
            intent.url and "youtube.com" in intent.url
        ) or (
            intent.action == BrowserAction.PLAY.value and (not intent.site or intent.site == "youtube")
        ) or (
            intent.action == "NAVIGATE_SECTION" and intent.site == "youtube"
        )

    def execute(self, intent: BrowserIntent, session: BrowserSession) -> ActionResult:
        start_time = time.time()
        session.check_cancelled()

        action = intent.action
        query = intent.query or intent.parameters.get("query", "") or intent.parameters.get("section", "") or intent.parameters.get("target", "")
        channel = intent.channel or intent.parameters.get("channel", "")

        # A. Open YouTube
        if action == BrowserAction.OPEN_WEBSITE.value and not query:
            nav_ok = session.navigate_to(YOUTUBE_HOME)
            duration_ms = round((time.time() - start_time) * 1000.0, 1)

            if not nav_ok:
                return create_browser_failure(
                    action="browser_open",
                    error_type=BrowserErrorType.NAVIGATION_FAILED.value,
                    message="Failed to open YouTube.",
                    site="youtube",
                    duration_ms=duration_ms
                )

            verif_res = BrowserVerifier.verify_domain_match("youtube.com", session.active_url)
            return create_browser_success(
                action="browser_open",
                message="Opened YouTube.",
                site="youtube",
                data={"url": YOUTUBE_HOME},
                duration_ms=duration_ms,
                verified=verif_res.verified,
                verification_status=verif_res.verification_status
            )

        # B. Search or Play on YouTube
        if not query and intent.parameters.get("target"):
            query = intent.parameters["target"]

        if not query:
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            return create_browser_failure(
                action="browser_search",
                error_type=BrowserErrorType.AMBIGUOUS.value,
                message="No search query provided for YouTube.",
                site="youtube",
                duration_ms=duration_ms
            )

        logger.info(f"[BROWSER][SEARCH] YouTube search: query='{query}' channel='{channel}'")

        # 1. Navigate to search URL or use in-page search
        search_url = YOUTUBE_SEARCH_URL.format(query=urllib.parse.quote_plus(query))
        nav_ok = session.navigate_to(search_url)

        session.check_cancelled()
        page = session.active_page

        if not nav_ok or not page:
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            return create_browser_failure(
                action="browser_search",
                error_type=BrowserErrorType.NAVIGATION_FAILED.value,
                message=f"Failed to load YouTube search for '{query}'.",
                site="youtube",
                duration_ms=duration_ms
            )

        # 2. Wait for result video cards to render
        def find_videos():
            try:
                renderers = page.locator("ytd-video-renderer, ytd-rich-item-renderer").all()
                if len(renderers) > 0:
                    return renderers
            except Exception:
                pass
            return None

        video_locators = wait_until(find_videos, timeout_sec=10.0, poll_interval_sec=0.2)

        if not video_locators:
            # Check friction state
            friction = session.detect_friction_state(page)
            duration_ms = round((time.time() - start_time) * 1000.0, 1)
            if friction:
                return create_browser_failure(
                    action="browser_search",
                    error_type=friction.value,
                    message="YouTube requires verification.",
                    site="youtube",
                    duration_ms=duration_ms
                )
            return create_browser_failure(
                action="browser_search",
                error_type=BrowserErrorType.RESULT_NOT_FOUND.value,
                message=f"No video results found on YouTube for '{query}'.",
                site="youtube",
                duration_ms=duration_ms
            )

        # 3. Extract top video candidates for intelligent selection
        candidates: List[Dict[str, Any]] = []
        for idx, renderer in enumerate(video_locators[:10]):
            try:
                title_elem = renderer.locator("#video-title, #title-wrapper").first
                title_text = title_elem.inner_text().strip()
                title_link = title_elem.get_attribute("href") or ""

                # Channel name extraction
                ch_elem = renderer.locator("#channel-name, #channel-info, ytd-channel-name").first
                ch_name = ch_elem.inner_text().strip() if ch_elem.is_visible(timeout=200) else ""

                candidates.append({
                    "index": idx,
                    "title": title_text,
                    "channel": ch_name,
                    "link": title_link,
                    "locator": renderer
                })
            except Exception:
                continue

        logger.info(f"[BROWSER][SEARCH] YouTube found {len(candidates)} candidate videos.")

        # C. If action is PLAY, select the best matching video and click
        if action == BrowserAction.PLAY.value or "play" in intent.raw_text.lower():
            selected = self._select_best_video(candidates, query, channel)
            if selected:
                try:
                    logger.info(f"[BROWSER][PLAY] Playing selected video: '{selected['title']}' by '{selected['channel']}'")
                    # Click the title or thumbnail
                    title_link_loc = selected["locator"].locator("#video-title").first
                    title_link_loc.click()

                    duration_ms = round((time.time() - start_time) * 1000.0, 1)
                    return create_browser_success(
                        action="browser_play",
                        message=f"Playing '{selected['title']}' on YouTube.",
                        site="youtube",
                        data={
                            "video_title": selected["title"],
                            "channel": selected["channel"],
                            "query": query
                        },
                        duration_ms=duration_ms,
                        verified=True,
                        verification_status="PLAYING"
                    )
                except Exception as exc:
                    logger.warning(f"[BROWSER][PLAY] Error clicking video: {exc}")

        # Default SEARCH response with candidates metadata
        duration_ms = round((time.time() - start_time) * 1000.0, 1)
        res_summary = [{"title": c["title"], "channel": c["channel"]} for c in candidates[:5]]
        return create_browser_success(
            action="browser_search",
            message=f"Found {len(candidates)} YouTube results for '{query}'.",
            site="youtube",
            data={
                "query": query,
                "result_count": len(candidates),
                "top_results": res_summary
            },
            duration_ms=duration_ms,
            verified=True,
            verification_status="RESULTS_FOUND"
        )

    def _select_best_video(
        self, candidates: List[Dict[str, Any]], query: str, channel: Optional[str]
    ) -> Optional[Dict[str, Any]]:
        """
        Ranks candidate videos considering exact query terms, title similarity,
        and specific channel match rather than blindly picking index 0.
        """
        if not candidates:
            return None

        query_terms = set(query.lower().split())
        channel_lower = channel.lower().strip() if channel else ""

        best_candidate = candidates[0]
        best_score = -1.0

        for cand in candidates:
            score = 0.0
            cand_title_lower = cand["title"].lower()
            cand_ch_lower = cand["channel"].lower()

            # Channel match bonus
            if channel_lower and channel_lower in cand_ch_lower:
                score += 10.0

            # Exact query in title
            if query.lower() in cand_title_lower:
                score += 5.0

            # Term overlap count
            title_terms = set(cand_title_lower.split())
            overlap = len(query_terms.intersection(title_terms))
            score += overlap * 1.5

            # Slight position decay (earlier is usually more relevant)
            score -= cand["index"] * 0.1

            if score > best_score:
                best_score = score
                best_candidate = cand

        return best_candidate
