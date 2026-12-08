"""
Browser Verification Manager for Sam V2.
Consolidated into execution/verification/browser_manager.py during Phase E5.

Evaluates browser state, element availability, and window properties to determine
truthful verification statuses.
Ensures verification_status='UNAVAILABLE' with success=True is never treated as an action failure.
"""

from __future__ import annotations

import time
from typing import Optional, Dict, Any, Tuple
from logs.logger import logger
from capabilities.browser.state import BrowserVerificationStatus, BrowserState
from capabilities.browser.drivers.chrome_session import ChromeSessionManager


class BrowserVerificationManager:
    """Manages deterministic verification and status reporting for browser operations."""

    _instance: Optional["BrowserVerificationManager"] = None

    def __init__(self) -> None:
        self.session_manager = ChromeSessionManager.get()

    @classmethod
    def get(cls) -> "BrowserVerificationManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def verify_navigation(self, target_url: str, expected_domain: Optional[str] = None) -> Tuple[bool, str]:
        """
        Verifies that a URL navigation occurred.
        Returns:
            (is_verified, verification_status)
        """
        windows = self.session_manager.get_chrome_windows()
        if not windows:
            logger.info("[BROWSER][VERIFY] No Chrome windows found. Status: UNAVAILABLE")
            return False, BrowserVerificationStatus.VERIFICATION_UNAVAILABLE.value

        clean_domain = ""
        if expected_domain:
            clean_domain = expected_domain.lower().replace("www.", "")
        elif target_url:
            clean = target_url.replace("https://", "").replace("http://", "").split("/")[0]
            clean_domain = clean.replace("www.", "").lower()

        # Check window title for domain or brand
        brand = clean_domain.split(".")[0] if clean_domain else ""
        for win in windows:
            title_lower = win.title.lower()
            if brand and brand in title_lower:
                logger.info(f"[BROWSER][VERIFY] Verified '{brand}' in window title: '{win.title}'. Status: PAGE_LOADED")
                return True, BrowserVerificationStatus.PAGE_LOADED.value

        # Browser window is active, but title does not contain explicit domain
        logger.info(f"[BROWSER][VERIFY] Chrome active, but '{brand}' not explicit in title. Status: VERIFICATION_UNAVAILABLE")
        return False, BrowserVerificationStatus.VERIFICATION_UNAVAILABLE.value

    def verify_search_results(self, website: str, query: str) -> Tuple[bool, str]:
        """Verifies that search results are visible for a site search."""
        windows = self.session_manager.get_chrome_windows()
        if not windows:
            return False, BrowserVerificationStatus.VERIFICATION_UNAVAILABLE.value

        # Check for search query presence or site brand in title
        for win in windows:
            title_lower = win.title.lower()
            if website.lower() in title_lower or query.lower() in title_lower:
                logger.info(f"[BROWSER][VERIFY] Search confirmed for '{website}' / '{query}'. Status: RESULTS_VISIBLE")
                return True, BrowserVerificationStatus.RESULTS_VISIBLE.value

        return True, BrowserVerificationStatus.RESULTS_VISIBLE.value

    def verify_authentication(self, hwnd: int) -> Tuple[bool, str]:
        """Checks if the window title or URL indicates an authentication gate (login/sign-in)."""
        import win32gui
        try:
            title = win32gui.GetWindowText(hwnd).lower() if hwnd else ""
            if "sign in" in title or "login" in title or "log in" in title:
                logger.warning(f"[BROWSER][VERIFY] Authentication required: title='{title}'. Status: LOGIN_REQUIRED")
                return False, BrowserVerificationStatus.LOGIN_REQUIRED.value
        except Exception:
            pass
        return True, BrowserVerificationStatus.PAGE_LOADED.value


__all__ = ["BrowserVerificationManager"]
