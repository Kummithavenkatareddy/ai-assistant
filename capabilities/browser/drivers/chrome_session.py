"""
Chrome Session Manager for sam Phase 2.
Detects running Chrome processes, enumerates and focuses windows, manages tab reuse,
and prevents spawning duplicate browser processes.
"""

from __future__ import annotations

import time
from typing import Optional, List, Dict, Any, Tuple
from logs.logger import logger
from capabilities.browser.state import BrowserState, BrowserVerificationStatus
from capabilities.browser.drivers.chrome.chrome_process_manager import ChromeProcessManager
from capabilities.browser.drivers.chrome.chrome_window_manager import ChromeWindowManager, ChromeWindowInfo


class ChromeSessionManager:
    """Manages active Chrome processes, window states, and tab sessions."""

    _instance: Optional["ChromeSessionManager"] = None

    def __init__(self) -> None:
        self.process_manager = ChromeProcessManager()
        self.window_manager = ChromeWindowManager()
        self.active_session_profile: Optional[str] = None
        self.last_known_hwnd: int = 0
        self.last_known_pid: int = 0
        self.last_target_url: str = ""

    @classmethod
    def get(cls) -> "ChromeSessionManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def is_chrome_running(self) -> bool:
        """Returns True if at least one real chrome.exe process is running."""
        running = self.process_manager.is_chrome_running()
        logger.debug(f"[BROWSER][SESSION] is_chrome_running={running}")
        return running

    def get_chrome_windows(self) -> List[ChromeWindowInfo]:
        """Enumerates visible top-level Chrome windows belonging strictly to chrome.exe."""
        windows = self.window_manager.enumerate_chrome_windows()
        logger.debug(f"[BROWSER][SESSION] Found {len(windows)} active Chrome window(s)")
        return windows

    def find_best_window_for_domain(self, domain: str) -> Optional[ChromeWindowInfo]:
        """Finds an existing Chrome window that matches the target domain in its title."""
        if not domain:
            return None
        clean_domain = domain.lower().replace("www.", "").split(".")[0]
        windows = self.get_chrome_windows()
        for win in windows:
            if clean_domain in win.title.lower():
                logger.info(f"[BROWSER][SESSION] Reusing existing window for '{domain}': hwnd={win.hwnd}, title='{win.title}'")
                return win
        return None

    def ensure_chrome_session(
        self,
        target_url: Optional[str] = None,
        requested_profile: Optional[str] = None
    ) -> Tuple[bool, BrowserState, str]:
        """
        Ensures a usable Chrome session is running and ready.
        1. Checks for running Chrome windows.
        2. If running, focuses the most relevant window (or main window).
        3. If not running, launches Chrome with the requested profile directory.
        4. Returns (is_ready, browser_state, message).
        """
        is_running = self.is_chrome_running()
        windows = self.get_chrome_windows()

        domain = ""
        if target_url:
            clean = target_url.replace("https://", "").replace("http://", "").split("/")[0]
            domain = clean.replace("www.", "").lower()

        # Case 1: Window exists -> reuse existing Chrome window
        if windows:
            # Check for window matching domain
            matched_win = self.find_best_window_for_domain(domain) if domain else None
            target_win = matched_win or windows[0]

            logger.info(f"[BROWSER][SESSION] Existing Chrome window found (hwnd={target_win.hwnd}, title='{target_win.title}'). Reusing session.")
            focus_res = self.window_manager.focus_chrome(target_win.hwnd)
            focused = (focus_res == self.window_manager.FOCUS_SUCCESS)

            self.last_known_hwnd = target_win.hwnd
            self.last_known_pid = target_win.pid
            self.last_target_url = target_url or ""

            state = BrowserState(
                browser="chrome",
                browser_process=True,
                browser_window=True,
                chrome_profile=self.active_session_profile or requested_profile,
                active_tab=target_win.title,
                current_url=target_url or "",
                current_domain=domain,
                page_title=target_win.title,
                focused=focused,
                hwnd=target_win.hwnd,
                pid=target_win.pid,
                verification_status=BrowserVerificationStatus.PAGE_LOADED.value if focused else BrowserVerificationStatus.VERIFICATION_UNAVAILABLE.value
            )
            return True, state, "CHROME_SESSION_REUSED"

        # Case 2: Process running but no visible window (e.g. background or starting)
        if is_running and not windows:
            logger.info("[BROWSER][SESSION] Chrome process running but no window visible. Waiting up to 2.5s...")
            for _ in range(5):
                time.sleep(0.5)
                windows = self.get_chrome_windows()
                if windows:
                    break
            if windows:
                target_win = windows[0]
                self.window_manager.focus_chrome(target_win.hwnd)
                self.last_known_hwnd = target_win.hwnd
                self.last_known_pid = target_win.pid
                state = BrowserState(
                    browser="chrome",
                    browser_process=True,
                    browser_window=True,
                    chrome_profile=requested_profile,
                    focused=True,
                    hwnd=target_win.hwnd,
                    pid=target_win.pid
                )
                return True, state, "CHROME_WINDOW_ACQUIRED"

        # Case 3: Chrome not running -> launch new process
        logger.info(f"[BROWSER][SESSION] Chrome not running. Launching new Chrome process (profile={requested_profile})...")
        launched = self.process_manager.launch_chrome(
            profile_dir=requested_profile,
            url=target_url
        )
        if not launched:
            logger.error("[BROWSER][SESSION] Failed to launch Chrome executable.")
            return False, BrowserState(), "CHROME_LAUNCH_FAILED"

        # Bounded wait for window appearance (up to 6 seconds)
        for _ in range(12):
            time.sleep(0.5)
            windows = self.get_chrome_windows()
            if windows:
                break

        if not windows:
            logger.warning("[BROWSER][SESSION] Chrome launched but window did not appear in time.")
            return False, BrowserState(browser_process=True), "CHROME_WINDOW_TIMEOUT"

        target_win = windows[0]
        self.window_manager.focus_chrome(target_win.hwnd)
        self.last_known_hwnd = target_win.hwnd
        self.last_known_pid = target_win.pid
        if requested_profile:
            self.active_session_profile = requested_profile

        state = BrowserState(
            browser="chrome",
            browser_process=True,
            browser_window=True,
            chrome_profile=requested_profile,
            active_tab=target_win.title,
            current_url=target_url or "",
            current_domain=domain,
            page_title=target_win.title,
            focused=True,
            hwnd=target_win.hwnd,
            pid=target_win.pid
        )
        return True, state, "CHROME_LAUNCHED_AND_FOCUSED"

    def focus_browser(self, hwnd: Optional[int] = None) -> bool:
        """Deterministically brings the Chrome window to the foreground."""
        target_hwnd = hwnd or self.last_known_hwnd
        if not target_hwnd:
            windows = self.get_chrome_windows()
            if windows:
                target_hwnd = windows[0].hwnd

        if not target_hwnd:
            logger.warning("[BROWSER][SESSION] Cannot focus Chrome: No window handle found.")
            return False

        res = self.window_manager.focus_chrome(target_hwnd)
        focused = (res == self.window_manager.FOCUS_SUCCESS)
        logger.info(f"[BROWSER][SESSION] focus_browser hwnd={target_hwnd} result={res} (focused={focused})")
        return focused


# Alias for unified naming convention
BrowserSessionManager = ChromeSessionManager
