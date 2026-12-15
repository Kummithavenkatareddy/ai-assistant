"""
Authoritative Browser Automation Session for Sam.
capabilities/browser/automation_session.py

Manages browser environment, Playwright BrowserContext, explicit page ownership,
tab isolation, and page interaction policy.

Separation of Concerns:
- BrowserTaskContext: "What am I trying to accomplish?" (Goal, milestones, decisions, memory)
- BrowserAutomationSession: "Which browser environment/page am I controlling?" (Context, owned tabs, active page, policy)
"""

from __future__ import annotations

import time
import uuid
import asyncio
import threading
from typing import Dict, Any, Optional, List, Tuple, Callable
from logs.logger import logger

from contracts.browser import (
    PageInteractionMode,
    BrowserActionResult,
)
from capabilities.browser.drivers.chrome_cdp_manager import BrowserSessionState
from capabilities.browser.drivers.dom_overlay import BrowserDOMOverlay, OverlayState, get_dom_overlay


class BrowserAutomationSession:
    """
    Encapsulates a managed browser automation session for a specific task.
    Ensures strict tab ownership, prevents cross-tab interference,
    and isolates SAM's automation from the user's visible Chrome session.
    """

    def __init__(
        self,
        session_id: Optional[str] = None,
        task_id: Optional[str] = None,
        browser_context: Optional[Any] = None,
        browser: Optional[Any] = None,
        profile_id: Optional[str] = None,
        context_id: Optional[str] = None,
        context: Optional[Any] = None,
    ) -> None:
        self.session_id = session_id or f"bsess_{uuid.uuid4().hex[:10]}"
        self.task_id = task_id or f"task_{uuid.uuid4().hex[:8]}"
        self.browser_context = browser_context or context
        self._browser = browser
        self.profile_id = profile_id or "Default"
        self.context_id = context_id or f"ctx_{uuid.uuid4().hex[:8]}"
        self.cdp_endpoint: str = ""
        self.browser_instance_id: Optional[str] = None
        self.sam_owned_process: bool = False

        # Owned pages/tabs mapped strictly by tab_id
        # tab_id -> Playwright Page or mock page handle
        self._owned_pages: Dict[str, Any] = {}
        self._page_metadata: Dict[str, Dict[str, Any]] = {}
        self.active_tab_id: Optional[str] = None
        self.task_tab_id: Optional[str] = None
        self.current_url: str = ""
        self.current_page_identity: str = ""
        self.session_health: str = "HEALTHY"
        self.interaction_mode: PageInteractionMode = PageInteractionMode.AGENT_CONTROLLED

        # Browser session state (reflects the full CDP/browser lifecycle)
        self.browser_session_state: BrowserSessionState = BrowserSessionState.DISCONNECTED

        # DOM overlay manager — owned exclusively by this session
        self._overlay: BrowserDOMOverlay = BrowserDOMOverlay()

        self.created_at = time.time()
        self.updated_at = time.time()
        self._lock = threading.RLock()

        logger.info(f"[BROWSER_SESSION] created session_id={self.session_id} task_id={self.task_id} profile={self.profile_id}")

    @property
    def browser(self) -> Optional[Any]:
        return self._browser

    @browser.setter
    def browser(self, b: Any) -> None:
        self._browser = b

    @property
    def context(self) -> Optional[Any]:
        return self.browser_context

    @context.setter
    def context(self, c: Any) -> None:
        self.browser_context = c

    @property
    def active_page(self) -> Optional[Any]:
        return self.get_active_page()

    @property
    def task_page(self) -> Optional[Any]:
        return self.get_page(self.task_tab_id or self.active_tab_id)

    @property
    def pages(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._owned_pages)

    @property
    def page_identity(self) -> str:
        return self.current_page_identity

    def check_health(self) -> str:
        """Verifies session responsiveness and returns session health status."""
        with self._lock:
            if not self._owned_pages and not self.browser_context and not self._browser:
                self.session_health = "DISCONNECTED"
                return self.session_health
            # Verify active page if live Playwright Page
            page = self.get_active_page()
            if page and hasattr(page, "is_closed"):
                try:
                    if page.is_closed():
                        self.session_health = "DEGRADED"
                        return self.session_health
                except Exception:
                    self.session_health = "UNHEALTHY"
                    return self.session_health
            self.session_health = "HEALTHY"
            return self.session_health

    def create_tab(self, url: str = "about:blank") -> Tuple[str, Any]:
        """
        Creates a new task-owned tab within the session's browser context.
        Binds ownership, updates active tab, and returns (tab_id, page).
        """
        with self._lock:
            new_tab_id = f"tab_{uuid.uuid4().hex[:8]}"
            if self.browser_context and hasattr(self.browser_context, "new_page"):
                page = self.browser_context.new_page()
                if url and url != "about:blank" and hasattr(page, "goto"):
                    try:
                        page.goto(url)
                    except Exception as e:
                        logger.warning(f"[BROWSER_SESSION] Tab navigation warning: {e}")
            else:
                # Simulated / mock page holder
                page = getattr(self, "_mock_page", None) or self

            self.register_page(page, tab_id=new_tab_id, set_active=True)
            if not self.task_tab_id:
                self.task_tab_id = new_tab_id
            return new_tab_id, page

    def sync_from_observation(self, url_or_obs: Any, title: str = "", page_identity: str = "") -> None:
        """Synchronizes observation metadata into authoritative session memory."""
        with self._lock:
            if hasattr(url_or_obs, "url"):
                u = getattr(url_or_obs, "url", "")
                t = getattr(url_or_obs, "title", "")
                p = getattr(url_or_obs, "page_identity", "")
            else:
                u = str(url_or_obs or "")
                t = title
                p = page_identity

            self.current_url = u
            self.current_page_identity = p
            self.updated_at = time.time()
            if self.active_tab_id and self.active_tab_id in self._page_metadata:
                self._page_metadata[self.active_tab_id]["url"] = u
                self._page_metadata[self.active_tab_id]["title"] = t
                self._page_metadata[self.active_tab_id]["page_identity"] = p


    def register_page(
        self,
        page: Any,
        tab_id: Optional[str] = None,
        opener_tab_id: Optional[str] = None,
        set_active: bool = True,
    ) -> str:
        """
        Registers an explicit page/tab under this session's ownership.
        Never relies on implicit pages[0] or pages[-1].
        """
        with self._lock:
            pid = tab_id or f"tab_{uuid.uuid4().hex[:8]}"
            self._owned_pages[pid] = page
            
            url = ""
            try:
                raw_url = getattr(page, "url", "")
                if callable(raw_url):
                    url = raw_url()
                else:
                    url = str(raw_url or "")
            except Exception:
                url = ""

            title = ""
            try:
                if not hasattr(page, "_impl_obj"):
                    raw_title = getattr(page, "title", "")
                    if callable(raw_title):
                        title = raw_title()
                    else:
                        title = str(raw_title or "")
            except Exception:
                title = ""
            
            self._page_metadata[pid] = {
                "tab_id": pid,
                "session_id": self.session_id,
                "task_id": self.task_id,
                "opener_tab_id": opener_tab_id,
                "url": url,
                "title": title,
                "created_at": time.time(),
            }

            logger.info(f"[BROWSER_PAGE] registered page_id={pid} url='{url}'")
            logger.info(f"[BROWSER_PAGE] attached page_id={pid} url='{url}'")

            if set_active or self.active_tab_id is None:
                self.set_active_page(pid)

            # Auto-hook popup, dialog, and filechooser listeners if supported by Playwright Page
            if hasattr(page, "on"):
                try:
                    from capabilities.browser.drivers.controller import attach_page_safety_listeners
                    attach_page_safety_listeners(page)
                except Exception:
                    pass
                try:
                    def _on_popup(popup_page: Any) -> None:
                        new_id = f"popup_{uuid.uuid4().hex[:8]}"
                        logger.info(f"[BROWSER_PAGE] Detected popup from page_id={pid} -> new page_id={new_id}")
                        self.register_page(popup_page, tab_id=new_id, opener_tab_id=pid, set_active=True)

                    page.on("popup", _on_popup)
                except Exception as e:
                    logger.debug(f"[BROWSER_SESSION] Popup hook note: {e}")

            return pid

    def set_active_page(self, tab_id: str) -> bool:
        """Sets the active tab for this task."""
        with self._lock:
            if tab_id in self._owned_pages:
                self.active_tab_id = tab_id
                self.updated_at = time.time()
                logger.info(f"[BROWSER_PAGE] active page_id={tab_id}")
                logger.info(
                    f"[BROWSER_OWNERSHIP] task_id={self.task_id} page_id={tab_id} mode={self.interaction_mode.value}"
                )
                return True
            logger.warning(f"[BROWSER_SESSION] Cannot set active tab {tab_id}: not owned by session {self.session_id}")
            return False

    def get_page(self, tab_id: Optional[str] = None) -> Optional[Any]:
        """
        Resolves the page strictly through explicit ownership identifiers.
        Never calls browser.pages[0] or browser.pages[-1].
        """
        with self._lock:
            target_id = tab_id or self.active_tab_id
            if target_id and target_id in self._owned_pages:
                return self._owned_pages[target_id]
            return None

    def get_active_page(self) -> Optional[Any]:
        """Returns the currently active page owned by this session."""
        return self.get_page(self.active_tab_id)

    def owns_page(self, page: Any) -> bool:
        """Verifies if the given page instance belongs to this task."""
        with self._lock:
            return any(p is page for p in self._owned_pages.values())

    def get_owned_tab_ids(self) -> List[str]:
        with self._lock:
            return list(self._owned_pages.keys())

    def set_interaction_mode(self, mode: PageInteractionMode) -> None:
        """Transitions page interaction policy and updates the DOM overlay."""
        with self._lock:
            self.interaction_mode = mode
            self.updated_at = time.time()

            # Reflect policy change in overlay
            if mode == PageInteractionMode.USER_REQUIRED:
                logger.info(f"[BROWSER_OWNERSHIP] mode=USER_REQUIRED")
                self._schedule_overlay(OverlayState.WAITING_FOR_USER)
            elif mode == PageInteractionMode.RELEASED:
                self._schedule_overlay_remove()
            else:
                logger.info(
                    f"[BROWSER_OWNERSHIP] task_id={self.task_id} page_id={self.active_tab_id} mode={mode.value}"
                )
                self._schedule_overlay(OverlayState.ACTIVE)

    # ------------------------------------------------------------------
    # Overlay management — BrowserAutomationSession owns the overlay lifecycle
    # ------------------------------------------------------------------

    def attach_overlay_to_page(self, page: Any) -> None:
        """Attaches the DOM overlay to the given page handle."""
        self._overlay.attach(page)

    def _schedule_overlay(self, state: OverlayState) -> None:
        """Fire-and-forget async overlay update in a background thread."""
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.ensure_future(self._overlay.set_state(state))
            else:
                # Sync context — try to run directly
                try:
                    loop.run_until_complete(self._overlay.set_state(state))
                except Exception:
                    pass
        except RuntimeError:
            pass

    def _schedule_overlay_remove(self) -> None:
        """Fire-and-forget async overlay removal."""
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.ensure_future(self._overlay.remove())
            else:
                try:
                    loop.run_until_complete(self._overlay.remove())
                except Exception:
                    pass
        except RuntimeError:
            pass

    async def set_overlay_state(self, state: OverlayState) -> bool:
        """
        Async interface: update the overlay state and structured browser_session_state.
        Called by BrowserTaskManager at each lifecycle transition.
        """
        # Map overlay state to BrowserSessionState
        state_map = {
            OverlayState.ACTIVE:           BrowserSessionState.AUTOMATING,
            OverlayState.WAITING_FOR_USER: BrowserSessionState.WAITING_FOR_USER,
            OverlayState.VERIFYING:        BrowserSessionState.VERIFYING,
            OverlayState.COMPLETED:        BrowserSessionState.COMPLETED,
            OverlayState.FAILED:           BrowserSessionState.FAILED,
            OverlayState.REMOVED:          BrowserSessionState.READY,
        }
        self.browser_session_state = state_map.get(state, self.browser_session_state)
        return await self._overlay.set_state(state)

    async def on_navigation(self) -> None:
        """
        Must be called after any page navigation.
        Re-injects the overlay into the new document so it persists across page transitions.
        """
        await self._overlay.on_navigation()

    def close_page(self, tab_id: str) -> bool:
        """Closes and removes an owned tab."""
        with self._lock:
            page = self._owned_pages.pop(tab_id, None)
            self._page_metadata.pop(tab_id, None)
            if page and hasattr(page, "close"):
                try:
                    page.close()
                except Exception:
                    pass
            if self.active_tab_id == tab_id:
                remaining = list(self._owned_pages.keys())
                self.active_tab_id = remaining[-1] if remaining else None
                if self.active_tab_id:
                    logger.info(f"[BROWSER_PAGE] active page_id={self.active_tab_id}")
            return True

    def close(self) -> None:
        """Releases session, removes overlay, and closes owned resources."""
        with self._lock:
            self.set_interaction_mode(PageInteractionMode.RELEASED)
            # Remove overlay before closing pages
            self._schedule_overlay_remove()
            for pid, page in list(self._owned_pages.items()):
                if page and hasattr(page, "close"):
                    try:
                        page.close()
                    except Exception:
                        pass
            self._owned_pages.clear()
            self._page_metadata.clear()
            self.active_tab_id = None
            self.browser_session_state = BrowserSessionState.CLOSED
            logger.info(f"[BROWSER_SESSION] Closed session_id={self.session_id}")


class BrowserAutomationSessionRegistry:
    """
    Central registry managing active BrowserAutomationSessions.
    Tracks task-to-session mappings and provides lifetime management.
    """

    _instance: Optional["BrowserAutomationSessionRegistry"] = None
    _lock = threading.RLock()

    def __init__(self) -> None:
        self._sessions: Dict[str, BrowserAutomationSession] = {}
        self._task_sessions: Dict[str, str] = {}  # task_id -> session_id

    @classmethod
    def get_instance(cls) -> "BrowserAutomationSessionRegistry":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def create_session(
        self,
        task_id: str,
        session_id: Optional[str] = None,
        browser_context: Optional[Any] = None,
        profile_id: str = "Default",
        browser: Optional[Any] = None,
        context: Optional[Any] = None,
    ) -> BrowserAutomationSession:
        with self._lock:
            # If session already exists for task, return it
            existing_sid = self._task_sessions.get(task_id)
            if existing_sid and existing_sid in self._sessions:
                s = self._sessions[existing_sid]
                if profile_id:
                    s.profile_id = profile_id
                if browser:
                    s.browser = browser
                if context or browser_context:
                    s.context = context or browser_context
                return s

            session = BrowserAutomationSession(
                session_id=session_id,
                task_id=task_id,
                browser_context=context or browser_context,
                profile_id=profile_id,
                browser=browser,
                context=context or browser_context,
            )
            self._sessions[session.session_id] = session
            self._task_sessions[task_id] = session.session_id
            return session

    def get_or_create_session(
        self,
        session_id: str,
        task_id: str,
        browser_context: Optional[Any] = None,
    ) -> BrowserAutomationSession:
        with self._lock:
            if session_id in self._sessions:
                return self._sessions[session_id]
            return self.create_session(task_id=task_id, session_id=session_id, browser_context=browser_context)

    def get_session(self, session_id: str) -> Optional[BrowserAutomationSession]:
        with self._lock:
            return self._sessions.get(session_id)

    def get_active_session(self) -> Optional[BrowserAutomationSession]:
        with self._lock:
            if not self._sessions:
                return None
            return list(self._sessions.values())[-1]

    def get_session_for_task(self, task_id: str) -> Optional[BrowserAutomationSession]:
        with self._lock:
            sid = self._task_sessions.get(task_id)
            return self._sessions.get(sid) if sid else None

    def close_session(self, session_id: str) -> None:
        with self._lock:
            session = self._sessions.pop(session_id, None)
            if session:
                self._task_sessions.pop(session.task_id, None)
                session.close()

    def release_task_session(self, task_id: str, *, set_released_mode: bool = True) -> None:
        """
        Releases a finished or failed task's transient session registration and clears
        its DOM overlay while keeping the healthy managed browser process (and at least
        one live tab) alive for reuse and leaving unrelated user tabs untouched.
        """
        if not task_id:
            return
        with self._lock:
            sid = self._task_sessions.pop(task_id, None)
            if not sid:
                return
            session = self._sessions.pop(sid, None)
            if session is None:
                return
            with session._lock:
                if set_released_mode:
                    session.set_interaction_mode(PageInteractionMode.RELEASED)
                session._schedule_overlay_remove()
                # Close extra task-owned popups/secondary blank tabs only if browser keeps another live page
                ctx = session.browser_context or session.context
                ctx_pages_count = 0
                try:
                    if ctx is not None and hasattr(ctx, "pages"):
                        ctx_pages_count = len(list(ctx.pages or []))
                except Exception:
                    ctx_pages_count = 0
                for pid, page in list(session._owned_pages.items()):
                    if ctx_pages_count > 1 and page is not None and hasattr(page, "close"):
                        try:
                            if pid.startswith("popup_") or getattr(page, "url", "") == "about:blank":
                                page.close()
                                ctx_pages_count = max(1, ctx_pages_count - 1)
                        except Exception:
                            pass
                session._owned_pages.clear()
                session._page_metadata.clear()
                session.active_tab_id = None
                session.browser_session_state = BrowserSessionState.READY
                logger.info(f"[BROWSER_SESSION] Released transient session_id={session.session_id} for task_id={task_id}")

    def reset(self) -> None:
        with self._lock:
            for session in list(self._sessions.values()):
                session.close()
            self._sessions.clear()
            self._task_sessions.clear()


def get_session_registry() -> BrowserAutomationSessionRegistry:
    return BrowserAutomationSessionRegistry.get_instance()


def reset_session_registry() -> None:
    BrowserAutomationSessionRegistry.get_instance().reset()


__all__ = [
    "BrowserAutomationSession",
    "BrowserAutomationSessionRegistry",
    "get_session_registry",
    "reset_session_registry",
]
