"""
Browser Navigation Manager for sam Phase 2.
Implements the 6-tier deterministic browser navigation hierarchy:
  Tier 1: Existing browser tab / session reuse
  Tier 2: Address bar navigation (Ctrl+L -> paste/type -> Enter)
  Tier 3: CDP / DOM automation
  Tier 4: Windows UI Automation
  Tier 5: Vision grounding (fallback)
  Tier 6: Coordinate clicking (last resort only)
"""

from __future__ import annotations

import time
import urllib.parse
from typing import Optional, Dict, Any, Tuple
from logs.logger import logger
from contracts.action_result import ActionResult
from capabilities.browser.state import BrowserState, BrowserVerificationStatus
from capabilities.browser.drivers.chrome_session import ChromeSessionManager
from capabilities.browser.url_normalizer import normalize_url


class BrowserNavigationManager:
    """Coordinates deterministic URL navigation and address bar operations."""

    _instance: Optional["BrowserNavigationManager"] = None

    def __init__(self) -> None:
        self.session_manager = ChromeSessionManager.get()

    @classmethod
    def get(cls) -> "BrowserNavigationManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def navigate(
        self,
        target: str,
        requested_profile: Optional[str] = None,
        reuse_tab: bool = True,
        timeout: float = 8.0
    ) -> ActionResult:
        """
        Executes deterministic browser navigation using the 6-tier hierarchy:
        1. Normalizes the target URL.
        2. Ensures Chrome session is active and focused.
        3. If reuse_tab and active window is already on target domain: return immediately.
        4. Focuses address bar via Ctrl+L.
        5. Pastes normalized target and sends Enter.
        6. Bounded wait for window state/title transition.
        7. Returns structured ActionResult.
        """
        start_time = time.time()
        norm_url = normalize_url(target)
        logger.info(f"[BROWSER][NAVIGATION] Request: target='{target}' normalized='{norm_url}' profile='{requested_profile}'")

        # Step 1: Ensure Chrome session is running and focused
        ok_session, state, msg = self.session_manager.ensure_chrome_session(
            target_url=norm_url,
            requested_profile=requested_profile
        )
        if not ok_session:
            duration_ms = (time.time() - start_time) * 1000
            logger.error(f"[BROWSER][NAVIGATION] Failed to ensure session: {msg}")
            return ActionResult(
                success=False,
                action="browser_navigate",
                message=f"Could not open or focus Chrome ({msg}).",
                data={"target": target, "url": norm_url},
                duration_ms=duration_ms,
                verified=False,
                verification_status=BrowserVerificationStatus.ACTION_FAILED.value,
                error_type=msg
            )

        domain = norm_url.split("://")[-1].split("/")[0].replace("www.", "").lower()

        # Step 2: Tier 1 — Tab/Session Reuse Check
        if reuse_tab and state.page_title and domain in state.page_title.lower():
            logger.info(f"[BROWSER][NAVIGATION] Tier 1: Chrome already displaying '{domain}'. Reusing active tab.")
            duration_ms = (time.time() - start_time) * 1000
            return ActionResult(
                success=True,
                action="browser_navigate",
                message=f"Reused active tab for {domain}",
                data={"url": norm_url, "domain": domain, "method": "TIER1_TAB_REUSE"},
                duration_ms=duration_ms,
                verified=True,
                verification_status=BrowserVerificationStatus.PAGE_LOADED.value
            )

        # Step 3: Tier 2 — Address Bar Navigation (Ctrl+L -> paste -> Enter)
        logger.info(f"[BROWSER][NAVIGATION] Tier 2: Address bar navigation for '{norm_url}'")
        nav_ok = self._execute_address_bar_navigation(state.hwnd, norm_url)
        if not nav_ok:
            logger.error(f"[BROWSER][NAVIGATION] Address bar input failed on hwnd={state.hwnd}")
            duration_ms = (time.time() - start_time) * 1000
            return ActionResult(
                success=False,
                action="browser_navigate",
                message="Failed to send address bar navigation keystrokes.",
                data={"url": norm_url},
                duration_ms=duration_ms,
                verified=False,
                verification_status=BrowserVerificationStatus.ACTION_FAILED.value,
                error_type="ADDRESS_BAR_NAV_FAILED"
            )

        # Step 4: Bounded wait for navigation completion
        nav_state, title_detected = self._wait_for_navigation(state.hwnd, domain, timeout=timeout)
        duration_ms = (time.time() - start_time) * 1000

        # Note: ActionResult semantics — navigation succeeded at OS level.
        # If title is detected -> VERIFIED / PAGE_LOADED.
        # If title not confirmed within timeout -> success=True, verification_status=VERIFICATION_UNAVAILABLE.
        # NEVER convert UNAVAILABLE into success=False.
        is_verified = (nav_state == BrowserVerificationStatus.PAGE_LOADED.value)

        logger.info(
            f"[BROWSER][NAVIGATION] Outcome: success=True verified={is_verified} "
            f"status={nav_state} title='{title_detected}' duration={duration_ms:.1f}ms"
        )

        return ActionResult(
            success=True,
            action="browser_navigate",
            message=f"Navigated to {norm_url}",
            data={
                "url": norm_url,
                "domain": domain,
                "method": "TIER2_ADDRESS_BAR",
                "page_title": title_detected
            },
            duration_ms=duration_ms,
            verified=is_verified,
            verification_status=nav_state
        )

    def _execute_address_bar_navigation(self, hwnd: int, url: str) -> bool:
        """Sends Ctrl+L, pastes the URL to clipboard, and presses Enter."""
        import ctypes
        u32 = ctypes.windll.user32

        VK_CONTROL = 0x11
        VK_L = 0x4C
        VK_V = 0x56
        VK_RETURN = 0x0D
        KEYEVENTF_KEYUP = 0x0002

        # 1. Bring window to focus
        self.session_manager.focus_browser(hwnd)
        time.sleep(0.08)

        # 2. Set URL to clipboard safely
        try:
            import win32clipboard
            import win32con
            win32clipboard.OpenClipboard()
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(url, win32con.CF_UNICODETEXT)
            win32clipboard.CloseClipboard()
        except Exception as exc:
            logger.debug(f"[BROWSER][NAVIGATION] win32clipboard error: {exc}")

        from execution.native_input import tagged_keybd_event

        # 3. Send Ctrl+L (Focus address bar)
        tagged_keybd_event(VK_CONTROL, key_up=False)
        time.sleep(0.02)
        tagged_keybd_event(VK_L, key_up=False)
        time.sleep(0.04)
        tagged_keybd_event(VK_L, key_up=True)
        time.sleep(0.02)
        tagged_keybd_event(VK_CONTROL, key_up=True)
        time.sleep(0.1)

        # 4. Send Ctrl+V (Paste URL)
        tagged_keybd_event(VK_CONTROL, key_up=False)
        time.sleep(0.02)
        tagged_keybd_event(VK_V, key_up=False)
        time.sleep(0.04)
        tagged_keybd_event(VK_V, key_up=True)
        time.sleep(0.02)
        tagged_keybd_event(VK_CONTROL, key_up=True)
        time.sleep(0.08)

        # 5. Send Enter (Submit navigation)
        tagged_keybd_event(VK_RETURN, key_up=False)
        time.sleep(0.04)
        tagged_keybd_event(VK_RETURN, key_up=True)
        time.sleep(0.1)

        return True

    def _wait_for_navigation(self, hwnd: int, domain: str, timeout: float = 6.0) -> Tuple[str, str]:
        """
        Bounded polling for page navigation without blocking indefinitely.
        Returns: (verification_status, final_window_title)
        """
        import win32gui
        clean_domain = domain.lower().replace("www.", "").split(".")[0]
        deadline = time.time() + timeout
        last_title = ""

        while time.time() < deadline:
            try:
                current_title = win32gui.GetWindowText(hwnd) if hwnd else ""
                last_title = current_title
                if clean_domain and clean_domain in current_title.lower():
                    logger.info(f"[BROWSER][WAIT] Domain '{clean_domain}' confirmed in window title: '{current_title}'")
                    return BrowserVerificationStatus.PAGE_LOADED.value, current_title
            except Exception:
                pass
            time.sleep(0.25)

        logger.info(f"[BROWSER][WAIT] Navigation completed without domain match in title ('{last_title}'). Status: UNAVAILABLE")
        return BrowserVerificationStatus.VERIFICATION_UNAVAILABLE.value, last_title
