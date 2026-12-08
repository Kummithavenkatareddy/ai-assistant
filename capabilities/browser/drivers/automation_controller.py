"""
Browser Automation Controller for Sam V2.
Consolidated into execution/drivers/browser/automation_controller.py during Phase E5.

High-level browser automation coordinator.
Coordinates ChromeController and WebsiteSearchController, maintains persistent browser_context across actions,
and enforces deterministic multi-step browser command execution.
"""

from __future__ import annotations

import time
from typing import Dict, Any, Optional, List
from logs.logger import logger
from contracts.action_result import ActionResult
from capabilities.browser.drivers.chrome_window import ChromeController
from capabilities.browser.drivers.chrome.chrome_state import ChromeState, ChromeWindowState
from capabilities.browser.search.website_search_controller import WebsiteSearchController


class BrowserAutomationController:
    """High-level browser automation coordinator for sam."""

    _instance: Optional["BrowserAutomationController"] = None

    def __init__(self) -> None:
        self.chrome_controller = ChromeController.get()
        self.search_controller = WebsiteSearchController()
        self.browser_context: Dict[str, Any] = {
            "browser": "chrome",
            "window_id": 0,
            "profile": None,
            "current_url": "",
            "current_site": "",
            "current_page": "",
            "focused": False,
            "last_action": None,
            "last_search": None,
        }

    @classmethod
    def get(cls) -> "BrowserAutomationController":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def get_state(self) -> ChromeState:
        """Returns the structured Chrome state."""
        return self.chrome_controller.get_chrome_state()

    def open_url(
        self,
        url: str,
        requested_profile: Optional[str] = None
    ) -> ActionResult:
        """
        Opens or navigates to a URL in Chrome:
        1. Ensures Chrome is ready and focused.
        2. Reuses existing tab if matching domain is open.
        3. Otherwise performs address-bar navigation.
        4. Updates browser_context.
        """
        start_time = time.time()
        res = self.chrome_controller.navigate_url(
            url=url,
            requested_profile=requested_profile
        )

        # Update context on success
        if res.success:
            state = self.chrome_controller.get_chrome_state()
            domain = url.split("://")[-1].split("/")[0].replace("www.", "").lower()
            self.browser_context.update({
                "window_id": state.hwnd,
                "profile": requested_profile or self.browser_context.get("profile"),
                "current_url": url,
                "current_site": domain,
                "focused": state.focused,
                "last_action": "browser_open",
            })
            logger.info(f"[BrowserAutomationController] Updated browser_context: site='{domain}' hwnd={state.hwnd}")

        return res

    def search(
        self,
        site: str,
        query: str,
        **kwargs
    ) -> ActionResult:
        """
        Executes a deterministic website or web search:
        1. Uses existing browser state if site is already focused.
        2. Routes to appropriate website adapter.
        3. Updates browser_context.
        """
        start_time = time.time()
        res = self.search_controller.search(site=site, query=query, **kwargs)

        if res.success:
            state = self.chrome_controller.get_chrome_state()
            self.browser_context.update({
                "window_id": state.hwnd,
                "current_site": site.lower(),
                "focused": state.focused,
                "last_action": "website_search",
                "last_search": query,
            })
            logger.info(f"[BrowserAutomationController] Updated browser_context after search: query='{query}' site='{site}'")

        return res

    def focus_browser(self) -> bool:
        """Brings the current browser window to the foreground."""
        state = self.chrome_controller.get_chrome_state()
        if not state.window_found:
            return False
        res = self.chrome_controller.window_manager.focus_chrome(state.hwnd)
        self.browser_context["focused"] = (res == self.chrome_controller.window_manager.FOCUS_SUCCESS)
        return self.browser_context["focused"]

    def get_context(self) -> Dict[str, Any]:
        """Returns the current execution browser context."""
        return dict(self.browser_context)


__all__ = ["BrowserAutomationController"]
