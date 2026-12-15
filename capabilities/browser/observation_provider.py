"""
Authoritative Browser Observation Provider for Sam.
capabilities/browser/observation_provider.py

Enforces strict separation between production live browser execution and
test-only synthetic browser observation.

Architecture:
- RealBrowserObservationProvider: Default production provider.
  Directly inspects the genuine Playwright Page attached via Chrome DevTools Protocol (CDP).
  FAILS CLOSED if CDP or the active page is unavailable. Never uses synthetic HTML.
- TestBrowserObservationProvider: Test-only observation provider.
  Explicitly injected in deterministic tests to provide synthetic HTML, simulated tabs,
  and mock field tracking without live browser dependencies.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from typing import Optional, Dict, Tuple, Any

from contracts.browser import (
    BrowserAction,
    BrowserActionType,
    BrowserActionResult,
)
from logs.logger import logger


class NoUsableCDPSessionError(RuntimeError):
    """Raised when real browser observation cannot be obtained due to missing or disconnected CDP session."""
    pass


class BrowserObservationProvider(ABC):
    """Abstract base contract for browser page observation providers."""

    @abstractmethod
    def get_page_content(
        self,
        context: Optional[Any] = None,
        session: Optional[Any] = None,
    ) -> Tuple[str, str, str]:
        """
        Retrieves page content as (html_content, current_url, page_title).
        Must fail closed if live observation is requested without an active browser.
        """
        pass

    @abstractmethod
    def is_live(self) -> bool:
        """Returns True if this provider connects to a genuine browser instance."""
        pass

    @abstractmethod
    def navigate(self, url: str) -> BrowserActionResult:
        """Navigates to the specified URL."""
        pass

    @abstractmethod
    def wait_for(self, condition: str = "domcontentloaded", timeout_s: float = 2.0) -> BrowserActionResult:
        """Waits for page condition or DOM stabilization."""
        pass


class RealBrowserObservationProvider(BrowserObservationProvider):
    """
    Authoritative production observation provider.
    Directly queries the active Playwright Page attached through Chrome DevTools Protocol (CDP).
    Fails closed with NoUsableCDPSessionError if no real browser session is active.
    """

    def is_live(self) -> bool:
        return True

    def get_page_content(
        self,
        context: Optional[Any] = None,
        session: Optional[Any] = None,
    ) -> Tuple[str, str, str]:
        # 1. Inspect session-registered active page
        if session is not None:
            active_page = session.get_active_page()
            if active_page is not None and hasattr(active_page, "content") and callable(active_page.content):
                from capabilities.browser.drivers.controller import BrowserController
                ctrl = BrowserController.get()
                def _extract_session_page():
                    try:
                        return active_page.content(), active_page.url, active_page.title()
                    except Exception as err:
                        logger.debug(f"[RealBrowserObservationProvider] Session page extraction error: {err}")
                        return "", "", ""
                html, url, title = ctrl.run_on_thread(_extract_session_page)
                if html:
                    return html, url, title

        # 2. Inspect active page from global BrowserController
        from capabilities.browser.drivers.controller import BrowserController
        controller = BrowserController.get()
        if controller._context is not None or getattr(controller, "_started", False):
            active_tab_id = getattr(context, "active_tab_id", None) if context else None
            def _extract_controller_page():
                try:
                    p = controller._get_active_page(tab_id=active_tab_id)
                    if p is not None and hasattr(p, "content") and callable(p.content):
                        return p.content(), p.url, p.title()
                except Exception as err:
                    logger.debug(f"[RealBrowserObservationProvider] Controller page extraction error: {err}")
                return "", "", ""
            html, url, title = controller.run_on_thread(_extract_controller_page)
            if html:
                return html, url, title

        # 3. Fail closed: No live CDP session or page available
        raise NoUsableCDPSessionError(
            "No active Playwright page available for real browser observation. "
            "RealBrowserObservationProvider requires a running Chrome CDP session."
        )

    def observe_dom(
        self,
        *,
        obs_id: Optional[str] = None,
        context: Optional[Any] = None,
        session: Optional[Any] = None,
    ) -> Any:
        """Captures live BrowserObservation directly from Playwright page + shadow DOM + frames."""
        from capabilities.browser.drivers.controller import BrowserController
        from capabilities.browser.drivers.dom_analyzer import get_dom_analyzer

        analyzer = get_dom_analyzer()
        ctrl = BrowserController.get()
        tab_id = (getattr(context, "active_tab_id", None) if context else None) or (
            getattr(session, "active_tab_id", None) if session else None
        ) or ""
        sess_id = (getattr(session, "session_id", None) if session else None) or (
            getattr(context, "browser_session_id", None) if context else None
        ) or ""
        ctx_id = getattr(session, "context_id", "") if session else ""

        goal_txt = str(getattr(context, "goal", "") or "") if context else ""
        vars_dict = dict(getattr(context, "variables", {}) or {}) if context else None
        prev_fps = getattr(context, "_prev_element_fingerprints", None) if context else None

        if session is not None:
            active_page = session.get_active_page()
            if active_page is not None and hasattr(active_page, "evaluate"):
                def _obs_session():
                    return analyzer.observe_live_page(
                        active_page,
                        obs_id=obs_id,
                        browser_session_id=sess_id,
                        context_id=ctx_id,
                        tab_id=tab_id,
                        goal=goal_txt,
                        variables=vars_dict,
                        previous_fingerprints=prev_fps,
                    )
                return ctrl.run_on_thread(_obs_session)

        if ctrl._context is not None or getattr(ctrl, "_started", False):
            def _obs_ctrl():
                p = ctrl._get_active_page(tab_id=tab_id or None)
                if p is None:
                    raise NoUsableCDPSessionError("No active Playwright page available for live DOM observation.")
                return analyzer.observe_live_page(
                    p,
                    obs_id=obs_id,
                    browser_session_id=sess_id,
                    context_id=ctx_id,
                    tab_id=tab_id,
                    goal=goal_txt,
                    variables=vars_dict,
                    previous_fingerprints=prev_fps,
                )
            return ctrl.run_on_thread(_obs_ctrl)

        raise NoUsableCDPSessionError(
            "No active Playwright page available for real browser observation."
        )

    def navigate(self, url: str) -> BrowserActionResult:
        from capabilities.browser.generic_engine import get_generic_browser_engine
        return get_generic_browser_engine().navigate(url)

    def wait_for(self, condition: str = "domcontentloaded", timeout_s: float = 2.0) -> BrowserActionResult:
        from capabilities.browser.generic_engine import get_generic_browser_engine
        return get_generic_browser_engine().wait_for(condition, timeout_s=timeout_s)


class TestBrowserObservationProvider(BrowserObservationProvider):
    """
    Test-only observation provider.
    Supplies deterministic synthetic HTML observations, in-memory tabs,
    and field value simulations for testing without requiring a live browser.
    """
    __test__ = False

    def __init__(
        self,
        html: str = "",
        url: str = "https://mocksite.com",
        title: str = "Mock Booking",
        tabs: Optional[Dict[str, Dict[str, str]]] = None,
    ) -> None:
        self._html = html
        self._url = url
        self._title = title
        self._tabs: Dict[str, Dict[str, str]] = dict(tabs or {})
        self._field_values: Dict[str, str] = {}

    def is_live(self) -> bool:
        return False

    def set_content(
        self,
        html: str,
        url: str = "https://mocksite.com",
        title: str = "Mock Booking",
    ) -> None:
        """Sets synthetic HTML and metadata for the active test observation."""
        self._html = html
        self._url = url
        self._title = title

    def open_tab(self, tab_id: str, html: str, url: str, title: str) -> None:
        """Registers a simulated secondary browser tab."""
        self._tabs[tab_id] = {"html": html, "url": url, "title": title}

    def switch_tab(self, tab_id: str) -> bool:
        """Switches simulated active tab content."""
        if tab_id in self._tabs:
            tab = self._tabs[tab_id]
            self._html = tab["html"]
            self._url = tab["url"]
            self._title = tab["title"]
            return True
        return False

    def get_open_tabs(self) -> Dict[str, Dict[str, str]]:
        return dict(self._tabs)

    def get_page_content(
        self,
        context: Optional[Any] = None,
        session: Optional[Any] = None,
    ) -> Tuple[str, str, str]:
        # If context has active tab that matches simulated tabs, return tab content
        if context and getattr(context, "active_tab_id", None) in self._tabs:
            tab = self._tabs[context.active_tab_id]
            return tab["html"], tab["url"], tab["title"]
        return self._html, self._url, self._title

    def record_field_value(self, target_id: str, value: str, element: Optional[Any] = None) -> None:
        self._field_values[target_id] = value
        if element:
            attrs = getattr(element, "attributes", {}) or {}
            if "id" in attrs:
                self._field_values[attrs["id"]] = value
            name = getattr(element, "name", "") or ""
            if name:
                self._field_values[name] = value

    def apply_field_values(self, obs: Any) -> None:
        if not self._field_values or not hasattr(obs, "interactive_elements"):
            return
        for el in obs.interactive_elements:
            cand_keys = [
                getattr(el, "element_id", ""),
                (getattr(el, "attributes", {}) or {}).get("id", ""),
                getattr(el, "name", ""),
                el.element_id.split("_e")[-1] if "_e" in getattr(el, "element_id", "") else "",
                el.element_id.rsplit("_", 1)[-1] if "_" in getattr(el, "element_id", "") else "",
            ]
            for k in cand_keys:
                if k and k in self._field_values:
                    el.value = self._field_values[k]
                    break
                if k and k.isdigit() and f"e{k}" in self._field_values:
                    el.value = self._field_values[f"e{k}"]
                    break

    def navigate(self, url: str) -> BrowserActionResult:
        self._url = url
        return BrowserActionResult(action="navigate", success=True, verified=True)

    def wait_for(self, condition: str = "domcontentloaded", timeout_s: float = 2.0) -> BrowserActionResult:
        return BrowserActionResult(action="wait", success=True, verified=True)

    def execute_action(self, action: BrowserAction, obs: Any) -> BrowserActionResult:
        """Executes synthetic actions against test observation state."""
        act_type = action.action
        if act_type == BrowserActionType.NAVIGATE:
            self._url = str(action.target)
            return BrowserActionResult(action="navigate", success=True, verified=True)
        elif act_type == BrowserActionType.CLICK:
            target_id = str(action.target)
            el = obs.get_element_by_id(target_id) if hasattr(obs, "get_element_by_id") else None
            if el:
                el.selected = True
            return BrowserActionResult(action="click", success=True, verified=True, dom_changed=True)
        elif act_type in (BrowserActionType.TYPE, BrowserActionType.FILL):
            target_id = str(action.target)
            val_str = str(action.value or "")
            el = obs.get_element_by_id(target_id) if hasattr(obs, "get_element_by_id") else None
            if el:
                el.value = val_str
                self.record_field_value(target_id, val_str, el)
            return BrowserActionResult(action="type", success=True, verified=True)
        elif act_type in (BrowserActionType.WAIT, BrowserActionType.WAIT_FOR):
            return BrowserActionResult(action="wait", success=True, verified=True)
        elif act_type == BrowserActionType.REQUEST_USER:
            return BrowserActionResult(action="request_user", success=True, verified=True)
        elif act_type == BrowserActionType.COMPLETE:
            return BrowserActionResult(action="complete", success=True, verified=True)

        return BrowserActionResult(
            action=act_type.value if hasattr(act_type, "value") else str(act_type),
            success=True,
            verified=True,
        )

    def clear_field_values(self) -> None:
        self._field_values.clear()

    def clear(self) -> None:
        self._html = ""
        self._url = ""
        self._title = ""
        self._tabs.clear()
        self._field_values.clear()


__all__ = [
    "BrowserObservationProvider",
    "RealBrowserObservationProvider",
    "TestBrowserObservationProvider",
    "NoUsableCDPSessionError",
]
