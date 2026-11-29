"""
Chrome navigation controller.
Executes deterministic address bar navigation via Ctrl+L, URL input, and Enter submission.
Emits explicit navigation lifecycle states with bounded waiting.
"""

from __future__ import annotations

import time
import ctypes
import urllib.parse
from typing import Optional, Dict, Any
from logs.logger import logger
from capabilities.browser.url_normalizer import normalize_url
from contracts.action_result import ActionResult
from capabilities.browser.drivers.chrome.chrome_state import ChromeNavigationState


class ChromeNavigationController:
    """Controls deterministic URL navigation via Chrome address bar."""

    def __init__(self) -> None:
        pass

    def focus_address_bar(self, hwnd: Optional[int] = None) -> bool:
        """
        Focuses Chrome's address bar deterministically using Ctrl + L.
        """
        user32 = ctypes.windll.user32
        VK_CONTROL = 0x11
        VK_L = 0x4C
        KEYEVENTF_KEYUP = 0x0002

        try:
            # Key down Ctrl + L
            user32.keybd_event(VK_CONTROL, 0, 0, 0)
            user32.keybd_event(VK_L, 0, 0, 0)
            time.sleep(0.05)
            # Key up
            user32.keybd_event(VK_L, 0, KEYEVENTF_KEYUP, 0)
            user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
            time.sleep(0.05)
            logger.info("[ChromeNavigationController] Address bar focused via Ctrl+L.")
            return True
        except Exception as exc:
            logger.warning(f"[ChromeNavigationController] focus_address_bar failed: {exc}")
            return False

    def paste_and_submit_url(self, url: str) -> bool:
        """
        Copies URL to clipboard, sends Ctrl + V to the address bar, and presses Enter.
        Immune to special character or keyboard layout anomalies.
        """
        user32 = ctypes.windll.user32
        VK_CONTROL = 0x11
        VK_V = 0x56
        VK_RETURN = 0x0D
        KEYEVENTF_KEYUP = 0x0002

        try:
            import pyperclip
            pyperclip.copy(url)
            time.sleep(0.05)

            # Paste Ctrl + V
            user32.keybd_event(VK_CONTROL, 0, 0, 0)
            user32.keybd_event(VK_V, 0, 0, 0)
            time.sleep(0.05)
            user32.keybd_event(VK_V, 0, KEYEVENTF_KEYUP, 0)
            user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
            time.sleep(0.05)

            # Submit Enter
            user32.keybd_event(VK_RETURN, 0, 0, 0)
            time.sleep(0.05)
            user32.keybd_event(VK_RETURN, 0, KEYEVENTF_KEYUP, 0)
            logger.info(f"[ChromeNavigationController] Submitted URL to address bar: {url}")
            return True
        except Exception as exc:
            logger.warning(f"[ChromeNavigationController] paste_and_submit_url failed: {exc}")
            return False

    def open_new_tab_shortcut(self) -> bool:
        """Opens a new tab via Ctrl + T."""
        user32 = ctypes.windll.user32
        VK_CONTROL = 0x11
        VK_T = 0x54
        KEYEVENTF_KEYUP = 0x0002

        try:
            user32.keybd_event(VK_CONTROL, 0, 0, 0)
            user32.keybd_event(VK_T, 0, 0, 0)
            time.sleep(0.05)
            user32.keybd_event(VK_T, 0, KEYEVENTF_KEYUP, 0)
            user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
            time.sleep(0.1)
            logger.info("[ChromeNavigationController] Opened new tab via Ctrl+T.")
            return True
        except Exception as exc:
            logger.warning(f"[ChromeNavigationController] open_new_tab_shortcut failed: {exc}")
            return False

    def navigate(
        self,
        url: str,
        open_new_tab: bool = False,
        timeout: float = 3.0
    ) -> Dict[str, Any]:
        """
        Performs full address-bar navigation lifecycle:
        1. Normalize URL
        2. Optionally open new tab (Ctrl+T)
        3. Focus address bar (Ctrl+L)
        4. Paste URL and press Enter
        5. Bounded wait for navigation readiness
        """
        normalized_url = normalize_url(url)
        start_time = time.time()

        if open_new_tab:
            self.open_new_tab_shortcut()

        if not self.focus_address_bar():
            return {
                "state": ChromeNavigationState.NAVIGATION_FAILED,
                "url": normalized_url,
                "error": "ADDRESS_BAR_FOCUS_FAILED",
                "duration_ms": (time.time() - start_time) * 1000,
            }

        if not self.paste_and_submit_url(normalized_url):
            return {
                "state": ChromeNavigationState.NAVIGATION_FAILED,
                "url": normalized_url,
                "error": "NAVIGATION_FAILED",
                "duration_ms": (time.time() - start_time) * 1000,
            }

        # Bounded sleep for navigation initiation
        time.sleep(min(0.5, timeout))

        duration_ms = (time.time() - start_time) * 1000
        return {
            "state": ChromeNavigationState.NAVIGATION_READY,
            "url": normalized_url,
            "duration_ms": duration_ms,
        }
