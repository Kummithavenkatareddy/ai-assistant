"""
Chrome Window and Process Driver for Sam V2.
Consolidated into execution/drivers/browser/chrome_window.py during Phase E5.

Central coordinator uniting ChromeProcessManager, ChromeWindowManager,
ChromeProfileManager, and ChromeNavigationController into a deterministic Chrome automation engine.
"""

from __future__ import annotations

import time
import urllib.request
import urllib.parse
import json
from typing import Optional, Dict, Any, Tuple, List
from logs.logger import logger
from capabilities.browser.url_normalizer import normalize_url
from contracts.action_result import ActionResult
from capabilities.browser.drivers.chrome.chrome_state import (
    ChromeState,
    ChromeWindowState,
    ChromeNavigationState,
)
from capabilities.browser.drivers.chrome.chrome_process_manager import ChromeProcessManager
from capabilities.browser.drivers.chrome.chrome_window_manager import ChromeWindowManager, ChromeWindowInfo
from capabilities.browser.drivers.chrome.chrome_profile_manager import ChromeProfileManager
from capabilities.browser.drivers.chrome.chrome_navigation_controller import ChromeNavigationController


class ChromeController:
    """Deterministic controller for Google Chrome on Windows."""

    _instance: Optional["ChromeController"] = None

    def __init__(self) -> None:
        self.process_manager = ChromeProcessManager()
        self.window_manager = ChromeWindowManager()
        self.profile_manager = ChromeProfileManager()
        self.navigation_controller = ChromeNavigationController()

    @classmethod
    def get(cls) -> "ChromeController":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def get_chrome_state(self) -> ChromeState:
        """
        Determines current structured state of Chrome:
        - Process running?
        - Window found?
        - Focused?
        - Profile chooser visible?
        - Browser ready?
        """
        is_running = self.process_manager.is_chrome_running()
        if not is_running:
            return ChromeState(
                process_running=False,
                window_found=False,
                focused=False,
                profile_chooser=False,
                browser_ready=False,
                state_enum=ChromeWindowState.CHROME_NOT_RUNNING
            )

        windows = self.window_manager.enumerate_chrome_windows()
        if not windows:
            return ChromeState(
                process_running=True,
                window_found=False,
                focused=False,
                profile_chooser=False,
                browser_ready=False,
                state_enum=ChromeWindowState.CHROME_PROCESS_RUNNING
            )

        # Check for profile chooser window
        profile_chooser_w = None
        for w in windows:
            if self.profile_manager.is_profile_chooser_visible(w.title):
                profile_chooser_w = w
                break

        if profile_chooser_w:
            return ChromeState(
                process_running=True,
                window_found=True,
                focused=profile_chooser_w.is_focused,
                profile_chooser=True,
                browser_ready=False,
                hwnd=profile_chooser_w.hwnd,
                title=profile_chooser_w.title,
                pid=profile_chooser_w.pid,
                state_enum=ChromeWindowState.CHROME_PROFILE_CHOOSER_VISIBLE
            )

        best_w = self.window_manager.get_best_chrome_window() or windows[0]
        is_focused = best_w.is_focused

        state_enum = (
            ChromeWindowState.CHROME_WINDOW_FOCUSED
            if is_focused
            else ChromeWindowState.CHROME_WINDOW_FOUND
        )

        return ChromeState(
            process_running=True,
            window_found=True,
            focused=is_focused,
            profile_chooser=False,
            browser_ready=True,
            hwnd=best_w.hwnd,
            title=best_w.title,
            pid=best_w.pid,
            state_enum=state_enum
        )

    def ensure_chrome_ready(
        self,
        requested_profile: Optional[str] = None,
        target_url: Optional[str] = None
    ) -> Tuple[bool, ChromeState, str]:
        """
        Ensures Chrome is running, profile is resolved, and the browser window is ready.
        Returns:
            Tuple of (is_ready, chrome_state, message)
        """
        state = self.get_chrome_state()

        # Case 1: Chrome not running -> Launch with requested/default profile
        if not state.process_running:
            profile_dir = None
            if requested_profile:
                matched = self.profile_manager.match_profile(requested_profile)
                if not matched:
                    logger.warning(f"[ChromeController] Requested profile '{requested_profile}' not found.")
                    return False, state, "PROFILE_NOT_FOUND"
                profile_dir = matched["directory"]
            else:
                profile_dir = self.profile_manager.get_default_profile()

            launched = self.process_manager.launch_chrome(profile_dir=profile_dir, url=target_url)
            if not launched:
                return False, state, "CHROME_LAUNCH_FAILED"

            # Wait for window to appear (bounded 4s)
            start_wait = time.time()
            while time.time() - start_wait < 4.0:
                state = self.get_chrome_state()
                if state.window_found:
                    break
                time.sleep(0.2)

        # Case 2: Profile Chooser visible
        if state.profile_chooser:
            logger.info("[ChromeController] Profile Chooser detected.")
            if requested_profile:
                matched = self.profile_manager.match_profile(requested_profile)
                if matched:
                    # Relaunch/select profile
                    self.process_manager.launch_chrome(profile_dir=matched["directory"], url=target_url)
                    time.sleep(1.0)
                    state = self.get_chrome_state()
                else:
                    return False, state, "PROFILE_NOT_FOUND"
            else:
                # Return profile chooser detected so conversation/user can choose
                return False, state, "PROFILE_CHOOSER_DETECTED"

        # Case 3: Window found -> Ensure focused
        if state.window_found:
            focus_res = self.window_manager.focus_chrome(state.hwnd)
            if focus_res == self.window_manager.FOCUS_FAILED:
                logger.warning("[ChromeController] Failed to focus Chrome window.")
                # We do not abort completely; address bar automation can still proceed
            state.focused = self.window_manager.is_chrome_focused(state.hwnd)

        state.browser_ready = state.window_found and not state.profile_chooser
        return state.browser_ready, state, "READY" if state.browser_ready else "NOT_READY"

    def navigate_url(
        self,
        url: str,
        requested_profile: Optional[str] = None,
        reuse_tab: bool = True
    ) -> ActionResult:
        """
        Executes full deterministic browser_open flow:
        1. Normalize URL
        2. Ensure Chrome is ready & focused
        3. Handle profile chooser
        4. Focus address bar (Ctrl+L)
        5. Type URL & Enter
        6. Wait for navigation
        7. Verify state
        8. Return structured ActionResult
        """
        start_time = time.time()
        norm_url = normalize_url(url)

        # Check existing window/tab matching domain before opening new tab
        domain = norm_url.split("://")[-1].split("/")[0].replace("www.", "").lower()
        domain_name = domain.split(".")[0] if "." in domain else domain
        active_windows = self.window_manager.enumerate_chrome_windows()
        target_hwnd = None
        open_new_tab = True

        for w in active_windows:
            w_title_low = w.title.lower()
            if (domain and domain in w_title_low) or (domain_name and len(domain_name) > 3 and domain_name in w_title_low):
                target_hwnd = w.hwnd
                open_new_tab = False
                logger.info(f"[ChromeController] Found existing tab matching '{domain}' (HWND={w.hwnd}, title='{w.title}')")
                break

        # Ensure Chrome is ready
        is_ready, state, ready_msg = self.ensure_chrome_ready(
            requested_profile=requested_profile,
            target_url=norm_url if not active_windows else None
        )

        if not is_ready:
            duration_ms = (time.time() - start_time) * 1000
            if ready_msg == "PROFILE_CHOOSER_DETECTED":
                profiles = self.profile_manager.get_profile_names_list()
                return ActionResult(
                    success=False,
                    action="browser_open",
                    message="Chrome profile chooser detected. Please select a profile.",
                    data={"profiles": profiles, "url": norm_url},
                    duration_ms=duration_ms,
                    verified=False,
                    verification_status="PROFILE_CHOOSER_DETECTED",
                    error_type="PROFILE_CHOOSER_DETECTED"
                )
            elif ready_msg == "PROFILE_NOT_FOUND":
                return ActionResult(
                    success=False,
                    action="browser_open",
                    message=f"Profile '{requested_profile}' not found.",
                    data={"requested_profile": requested_profile},
                    duration_ms=duration_ms,
                    verified=False,
                    verification_status="PROFILE_NOT_FOUND",
                    error_type="PROFILE_NOT_FOUND"
                )
            else:
                return ActionResult(
                    success=False,
                    action="browser_open",
                    message=f"Chrome could not be launched or focused ({ready_msg}).",
                    duration_ms=duration_ms,
                    verified=False,
                    verification_status="CHROME_LAUNCH_FAILED",
                    error_type="CHROME_LAUNCH_FAILED"
                )

        # Focus Chrome
        focus_hwnd = target_hwnd or state.hwnd
        self.window_manager.focus_chrome(focus_hwnd)

        # If target window already open and active on target domain, simply focusing is sufficient
        if not open_new_tab and target_hwnd:
            logger.info(f"[ChromeController] Reused existing active Chrome tab for {norm_url}")
            verif_ok, verif_stat = self.verify_url_opened(norm_url)
            duration_ms = (time.time() - start_time) * 1000
            return ActionResult(
                success=True,
                action="browser_open",
                message=f"Focused existing tab for {norm_url}",
                data={"url": norm_url, "hwnd": focus_hwnd, "reused": True},
                duration_ms=duration_ms,
                verified=verif_ok,
                verification_status=verif_stat
            )

        # Navigate via Address Bar (Ctrl+L -> paste -> Enter)
        nav_res = self.navigation_controller.navigate(
            url=norm_url,
            open_new_tab=open_new_tab and state.window_found,
            timeout=3.0
        )

        if nav_res.get("state") == ChromeNavigationState.NAVIGATION_FAILED:
            duration_ms = (time.time() - start_time) * 1000
            err = nav_res.get("error", "NAVIGATION_FAILED")
            return ActionResult(
                success=False,
                action="browser_open",
                message=f"Failed to navigate to {norm_url}",
                duration_ms=duration_ms,
                verified=False,
                verification_status=err,
                error_type=err
            )

        # Verify navigation
        verif_ok, verif_stat = self.verify_url_opened(norm_url)
        duration_ms = (time.time() - start_time) * 1000

        # CRITICAL PRINCIPLE: Action success is separate from verification availability
        return ActionResult(
            success=True,
            action="browser_open",
            message=f"Opened {norm_url}",
            data={"url": norm_url, "hwnd": focus_hwnd},
            duration_ms=duration_ms,
            verified=verif_ok,
            verification_status=verif_stat
        )

    def verify_url_opened(self, url: str) -> Tuple[bool, str]:
        """
        Determines verification status:
        1. CDP check if active
        2. Window title check
        3. Falls back to UNAVAILABLE
        """
        norm_url = normalize_url(url)
        domain = norm_url.split("://")[-1].split("/")[0].replace("www.", "").lower()

        # 1. CDP Check
        try:
            req = urllib.request.Request("http://localhost:9222/json", headers={"User-Agent": "sam-Assistant"})
            with urllib.request.urlopen(req, timeout=0.5) as resp:
                if resp.status == 200:
                    cdp_tabs = json.loads(resp.read().decode("utf-8"))
                    for tab in cdp_tabs:
                        if tab.get("type") == "page":
                            t_url = tab.get("url", "").lower()
                            t_title = tab.get("title", "").lower()
                            if domain and (domain in t_url or domain in t_title):
                                return True, "VERIFIED"
        except Exception:
            pass

        # 2. Window Title Check
        windows = self.window_manager.enumerate_chrome_windows()
        for w in windows:
            if domain and domain in w.title.lower():
                return True, "VERIFIED"
            if "youtube" in domain and "youtube" in w.title.lower():
                return True, "VERIFIED"
            if "google" in domain and "google" in w.title.lower():
                return True, "VERIFIED"

        return False, "UNAVAILABLE"


# Canonical alias
ChromeWindowDriver = ChromeController

__all__ = ["ChromeController", "ChromeWindowDriver"]
