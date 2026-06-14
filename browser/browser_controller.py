"""
Browser controller for Buddy.

Uses Playwright's sync API to control a Chromium/Chrome browser.

Session strategy (tried in order):
  1. Connect to an existing Chrome instance via CDP on localhost:9222
     (Chrome must be launched with --remote-debugging-port=9222).
  2. Launch a new persistent Chromium instance managed by Playwright.

The controller is a singleton — one browser session is shared across all
browser commands in a single Buddy session.
"""

from __future__ import annotations

import urllib.parse
from datetime import datetime
from typing import Optional

from playwright.sync_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    sync_playwright,
)

from logs.logger import logger

# ---------------------------------------------------------------------------
# URL registry — maps named shortcuts to full URLs
# ---------------------------------------------------------------------------

_NAMED_URLS: dict[str, str] = {
    "youtube":  "https://www.youtube.com",
    "github":   "https://www.github.com",
    "google":   "https://www.google.com",
    "gmail":    "https://mail.google.com",
    "maps":     "https://maps.google.com",
    "reddit":   "https://www.reddit.com",
    "twitter":  "https://www.twitter.com",
    "linkedin": "https://www.linkedin.com",
}

# Search engine URL templates
_SEARCH_ENGINES: dict[str, str] = {
    "google":  "https://www.google.com/search?q={query}",
    "youtube": "https://www.youtube.com/results?search_query={query}",
    "bing":    "https://www.bing.com/search?q={query}",
    "github":  "https://github.com/search?q={query}",
}

CDP_ENDPOINT = "http://localhost:9222"


class BrowserController:
    """
    Singleton browser controller.

    Use `BrowserController.get()` to obtain the shared instance.
    """

    _instance: Optional["BrowserController"] = None

    def __init__(self) -> None:
        self._playwright: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._via_cdp: bool = False
        self._started: bool = False

    # ------------------------------------------------------------------
    # Singleton access
    # ------------------------------------------------------------------

    @classmethod
    def get(cls) -> "BrowserController":
        """Return the shared BrowserController, creating it if needed."""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> bool:
        """
        Start Playwright and obtain a browser session.

        Returns True on success, False on failure.
        """
        if self._started:
            return True
        try:
            self._playwright = sync_playwright().start()
            if self._try_cdp_connect():
                logger.info("[Browser] Connected to existing Chrome via CDP.")
                self._via_cdp = True
            else:
                self._launch_new_browser()
                logger.info("[Browser] Launched new Playwright Chromium instance.")
            self._started = True
            return True
        except Exception as exc:
            logger.error(f"[Browser] Failed to start browser: {exc}")
            return False

    def stop(self) -> None:
        """Close the browser session and stop Playwright."""
        try:
            if self._browser and not self._via_cdp:
                self._browser.close()
            if self._playwright:
                self._playwright.stop()
        except Exception as exc:
            logger.warning(f"[Browser] Error during shutdown: {exc}")
        finally:
            self._started = False
            self._browser = None
            self._context = None
            self._playwright = None

    # ------------------------------------------------------------------
    # Public browser commands
    # ------------------------------------------------------------------

    def open_url(self, url: str) -> bool:
        """
        Navigate the active browser tab to the given URL.

        Args:
            url: A full URL (e.g. 'https://github.com') or a named shortcut
                 (e.g. 'youtube', 'github').

        Returns:
            True on success, False otherwise.
        """
        resolved = _NAMED_URLS.get(url.lower(), url)
        if not resolved.startswith(("http://", "https://")):
            resolved = "https://" + resolved

        logger.info(f"[Browser] open_url => {resolved!r}")
        page = self._get_active_page()
        if page is None:
            return False
        try:
            page.goto(resolved, wait_until="domcontentloaded", timeout=15_000)
            logger.info(f"[Browser] Navigated to {resolved!r} OK")
            return True
        except Exception as exc:
            logger.error(f"[Browser] open_url failed for {resolved!r}: {exc}")
            return False

    def search(self, engine: str, query: str) -> bool:
        """
        Run a search query on the specified engine.

        Args:
            engine: Search engine key (e.g. 'google', 'youtube', 'bing').
            query:  The search query string.

        Returns:
            True on success, False if engine is unsupported.
        """
        template = _SEARCH_ENGINES.get(engine.lower())
        if template is None:
            logger.warning(f"[Browser] Unsupported search engine: {engine!r}")
            return False

        encoded = urllib.parse.quote_plus(query)
        url = template.format(query=encoded)
        logger.info(f"[Browser] search | engine={engine!r}, query={query!r} => {url!r}")
        return self.open_url(url)

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _try_cdp_connect(self) -> bool:
        """
        Attempt to connect to an already-running Chrome via CDP.
        Returns True on success, False if Chrome is not reachable.
        """
        try:
            self._browser = self._playwright.chromium.connect_over_cdp(CDP_ENDPOINT)
            contexts = self._browser.contexts
            self._context = contexts[0] if contexts else self._browser.new_context()
            return True
        except Exception:
            self._browser = None
            self._context = None
            return False

    def _launch_new_browser(self) -> None:
        """Launch a new Playwright-managed Chromium browser."""
        self._browser = self._playwright.chromium.launch(
            headless=False,
            args=["--start-maximized"],
        )
        self._context = self._browser.new_context(no_viewport=True)

    def _get_active_page(self) -> Optional[Page]:
        """
        Return the active page, creating a new one if necessary.
        Ensures the browser is started first.
        """
        if not self._started:
            if not self.start():
                logger.error("[Browser] Cannot get page — browser not started.")
                return None

        try:
            pages = self._context.pages
            if pages:
                page = pages[-1]   # use the most-recently-opened tab
            else:
                page = self._context.new_page()
            return page
        except Exception as exc:
            logger.error(f"[Browser] Failed to get active page: {exc}")
            return None


# ---------------------------------------------------------------------------
# Module-level convenience functions (used by main.py dispatcher)
# ---------------------------------------------------------------------------

def open_url(url: str) -> bool:
    """Open a URL or named site in the browser."""
    controller = BrowserController.get()
    ok = controller.open_url(url)
    _log_action("open_url", {"url": url}, ok)
    return ok


def search(engine: str, query: str) -> bool:
    """Search a query on the given engine."""
    controller = BrowserController.get()
    ok = controller.search(engine, query)
    _log_action("search", {"engine": engine, "query": query}, ok)
    return ok


def stop_browser() -> None:
    """Gracefully close the browser session."""
    BrowserController.get().stop()
    logger.info("[Browser] Session closed.")


def _log_action(action: str, params: dict, success: bool) -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    status = "OK" if success else "FAIL"
    logger.info(f"[Browser][{ts}] {action} {params} => {status}")
