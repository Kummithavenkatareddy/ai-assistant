"""
Browser Session Manager for sam P1.0.

Manages persistent browser sessions, Playwright CDP connections, tab deduplication,
anti-bot/login friction detection, and task interruption.
"""

from __future__ import annotations

import os
import time
import json
import threading
import subprocess
import urllib.request
import urllib.parse
from typing import Optional, Dict, Any, List, Tuple
from logs.logger import logger

from capabilities.browser.result import BrowserErrorType

CDP_ENDPOINT = os.getenv("CHROME_CDP_URL", "http://localhost:9222")


class BrowserSession:
    """
    Encapsulates a managed browser session, tracking the active tab,
    underlying Playwright context, CDP connection status, and cancellation tokens.
    """

    _instance: Optional["BrowserSession"] = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        self.playwright: Any = None
        self.browser: Any = None
        self.context: Any = None
        self.active_page: Any = None
        self.is_cdp_connected: bool = False
        self.active_tab_id: Optional[str] = None
        self.active_domain: str = ""
        self.active_url: str = ""
        self.active_title: str = ""
        self.hwnd: int = 0
        self.last_activity: float = time.time()
        self.page_ready_state: str = "uninitialized"
        self._cancelled: bool = False

    @classmethod
    def get_instance(cls) -> "BrowserSession":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def cancel(self) -> None:
        """Sets the task cancellation flag for active browser actions."""
        self._cancelled = True
        logger.info("[BROWSER][SESSION] Action cancellation requested.")

    def reset_cancellation(self) -> None:
        self._cancelled = False

    def is_cancelled(self) -> bool:
        return self._cancelled

    def check_cancelled(self) -> None:
        if self._cancelled:
            raise InterruptedError("Browser operation was cancelled by user.")

    def ensure_connected(self) -> bool:
        """
        Ensures a Playwright/CDP session is active.

        RUNTIME_BROWSER_MODE:
          Only connects to Chrome via CDP (connect_over_cdp).
          Never calls chromium.launch() — that is TEST_BROWSER_MODE.
          Returns False if CDP is not reachable; caller must surface a controlled error.
        """
        if self.context:
            try:
                if self.active_page:
                    _ = self.active_page.url
                return True
            except Exception:
                logger.debug("[BROWSER][SESSION] Active page disconnected, re-establishing session.")

        # Connect via Playwright connect_over_cdp (RUNTIME_BROWSER_MODE only)
        try:
            from playwright.sync_api import sync_playwright
            if not self.playwright:
                self.playwright = sync_playwright().start()

            try:
                self.browser = self.playwright.chromium.connect_over_cdp(CDP_ENDPOINT)
                contexts = self.browser.contexts
                self.context = contexts[0] if contexts else self.browser.new_context()
                pages = self.context.pages
                # Use last visible page — never pages[0] blindly; prefer non-blank
                for p in reversed(pages):
                    try:
                        if p.url not in ("about:blank", "", "data:,"):
                            self.active_page = p
                            break
                    except Exception:
                        pass
                if not self.active_page and pages:
                    self.active_page = pages[-1]
                if not self.active_page:
                    self.active_page = self.context.new_page()
                self.is_cdp_connected = True
                logger.info("[BROWSER][SESSION] Connected to Chrome via CDP.")
                return True
            except Exception as cdp_err:
                logger.debug(f"[BROWSER][SESSION] Direct CDP connect failed: {cdp_err}")

            # RUNTIME_BROWSER_MODE: Do NOT fall back to chromium.launch().
            # If CDP is unavailable, the caller should surface the failure
            # and let ChromeCDPSessionManager handle Case B/C recovery.
            logger.error(
                "[BROWSER][SESSION] RUNTIME_BROWSER_MODE: CDP not available. "
                "Not launching a separate Playwright Chromium. "
                "Ensure Chrome is running with --remote-debugging-port=9222 "
                f"or set CHROME_CDP_URL (currently: {CDP_ENDPOINT})."
            )
            if self.playwright:
                try:
                    self.playwright.stop()
                except Exception:
                    pass
                self.playwright = None
            return False

        except Exception as exc:
            logger.error(f"[BROWSER][SESSION] Failed to ensure browser connection: {exc}")
            if self.playwright:
                try:
                    self.playwright.stop()
                except Exception:
                    pass
                self.playwright = None
            return False

    def find_or_reuse_tab(self, target_domain: str) -> Tuple[Any, bool]:
        """
        Finds an open tab matching target_domain. If found, switches to it.
        Otherwise opens a new tab or uses the current blank tab.
        Returns: (page, is_reused)
        """
        self.check_cancelled()
        if not self.ensure_connected():
            return None, False

        clean_domain = target_domain.lower().replace("https://", "").replace("http://", "").split("/")[0].replace("www.", "")

        # A. Check open pages in Playwright context
        try:
            for p in self.context.pages:
                try:
                    p_url = p.url.lower()
                    if clean_domain in p_url:
                        p.bring_to_front()
                        self.active_page = p
                        self.active_url = p.url
                        self.active_domain = clean_domain
                        logger.info(f"[BROWSER][SESSION] Reusing existing tab for '{clean_domain}': {p.url}")
                        return p, True
                except Exception:
                    pass
        except Exception as e:
            logger.debug(f"[BROWSER][SESSION] Page search error: {e}")

        # B. Check CDP HTTP targets
        try:
            req = urllib.request.Request(f"{CDP_ENDPOINT}/json", headers={"User-Agent": "sam-Assistant"})
            with urllib.request.urlopen(req, timeout=0.8) as resp:
                if resp.status == 200:
                    cdp_tabs = json.loads(resp.read().decode("utf-8"))
                    for tab in cdp_tabs:
                        if tab.get("type") == "page":
                            tab_url = tab.get("url", "").lower()
                            if clean_domain in tab_url and tab.get("id"):
                                # Activate tab via CDP endpoint
                                activate_url = f"{CDP_ENDPOINT}/json/activate/{tab['id']}"
                                try:
                                    urllib.request.urlopen(urllib.request.Request(activate_url), timeout=0.5)
                                    logger.info(f"[BROWSER][SESSION] Activated existing CDP tab: {tab_url}")
                                except Exception:
                                    pass
        except Exception:
            pass

        # C. Re-use current active page if it is blank or about:blank
        try:
            if self.active_page and self.active_page.url in ("about:blank", "", "data:,"):
                logger.info(f"[BROWSER][SESSION] Using existing blank page for '{clean_domain}'")
                return self.active_page, False
        except Exception:
            pass

        # D. Open new tab in existing context
        try:
            new_page = self.context.new_page()
            self.active_page = new_page
            logger.info(f"[BROWSER][SESSION] Opened exactly one new tab for '{clean_domain}'")
            return new_page, False
        except Exception as exc:
            logger.error(f"[BROWSER][SESSION] Error opening new tab: {exc}")
            return self.active_page, False

    def navigate_to(self, url: str, wait_until: str = "domcontentloaded", timeout_ms: int = 15000) -> bool:
        """Navigates active tab to target URL with cancellation and state check."""
        self.check_cancelled()
        from capabilities.browser.url_normalizer import normalize_url
        norm_url = normalize_url(url)

        domain = norm_url.split("://")[-1].split("/")[0].replace("www.", "").lower()
        page, is_reused = self.find_or_reuse_tab(domain)

        if page is None:
            # OS fallback
            try:
                os.startfile(norm_url)
                logger.info(f"[BROWSER][NAVIGATION] OS startfile launched: {norm_url}")
                return True
            except Exception as exc:
                logger.error(f"[BROWSER][NAVIGATION] Failed to launch OS url: {exc}")
                return False

        # If already on the exact URL and reused, skip reload
        try:
            if is_reused and (page.url == norm_url or norm_url in page.url):
                logger.info(f"[BROWSER][NAVIGATION] Tab already on target URL: {norm_url}")
                return True

            logger.info(f"[BROWSER][NAVIGATION] Navigating to url={norm_url}")
            page.goto(norm_url, wait_until=wait_until, timeout=timeout_ms)
            self.active_url = page.url
            self.active_domain = domain
            self.active_title = page.title()
            self.last_activity = time.time()
            return True
        except Exception as exc:
            logger.warning(f"[BROWSER][NAVIGATION] Navigation warning/error: {exc}")
            # Still return True if page landed on domain
            try:
                if domain in page.url:
                    return True
            except Exception:
                pass
            return False

    def detect_friction_state(self, page: Any) -> Optional[BrowserErrorType]:
        """
        Detects anti-bot checks, CAPTCHAs, or required logins.
        Returns BrowserErrorType if friction detected, else None.
        """
        if not page:
            return None

        try:
            url_lower = page.url.lower()
            title_lower = page.title().lower()

            # 1. Cloudflare / Bot checks
            if any(term in title_lower for term in ["just a moment", "security check", "cloudflare", "attention required"]):
                logger.warning(f"[BROWSER][FRICTION] Cloudflare/Anti-bot detected: '{page.title()}'")
                return BrowserErrorType.CAPTCHA_REQUIRED

            # 2. CAPTCHA verification
            body_text = page.evaluate("() => document.body ? document.body.innerText.toLowerCase().slice(0, 2000) : ''")
            if any(c in body_text for c in ["verify you are human", "enter captcha", "solve the puzzle", "recaptcha"]):
                logger.warning("[BROWSER][FRICTION] CAPTCHA challenge detected.")
                return BrowserErrorType.CAPTCHA_REQUIRED

            # 3. Mandatory Login required
            if "login" in url_lower or "signin" in url_lower:
                if any(k in body_text for k in ["sign in to continue", "log in to your account", "please sign in"]):
                    logger.warning("[BROWSER][FRICTION] Mandatory login required.")
                    return BrowserErrorType.LOGIN_REQUIRED

        except Exception:
            pass

        return None
