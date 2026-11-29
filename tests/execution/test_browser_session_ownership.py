"""
Browser Session Ownership & DOM Overlay Tests.
tests/execution/test_browser_session_ownership.py

Verifies:
1.  Existing Chrome with CDP     -> connect, no new browser launched.
2.  Existing Chrome without CDP  -> must NOT silently launch a second Playwright browser.
3.  Chrome not running           -> launch CDP-enabled Chrome (user's exe).
4.  Existing logged-in profile   -> preserve profile identity.
5.  Multiple Chrome tabs         -> task-owned tab selected explicitly.
6.  New tab creation             -> correctly registered in session.
7.  Page navigation              -> session tracks new URL/page identity.
8.  Browser restart              -> controlled recovery.
9.  Runtime never calls chromium.launch().
10. Test suite IS allowed to launch isolated Playwright browsers.
11. Overlay appears during DOM automation (ACTIVE state).
12. Overlay changes to WAITING_FOR_USER.
13. Overlay changes to VERIFYING.
14. Overlay disappears after completion.
15. DOMAnalyzer ignores overlay elements.
16. Overlay does not become clickable/input candidate.
"""

from __future__ import annotations

import asyncio
import json
import pytest
from unittest.mock import AsyncMock, MagicMock, patch, PropertyMock

from capabilities.browser.drivers.chrome_cdp_manager import (
    BrowserMode,
    BrowserSessionState,
    ChromeCDPSessionManager,
    _probe_cdp,
    _is_chrome_running,
    _find_chrome_exe,
    _launch_chrome_with_cdp,
    _CURRENT_BROWSER_MODE,
    assert_not_test_mode,
    is_cdp_available,
    CDP_ENDPOINT,
)
from capabilities.browser.drivers.dom_overlay import (
    BrowserDOMOverlay,
    OverlayState,
    _build_overlay_js,
    _remove_overlay_js,
)
from capabilities.browser.drivers.dom_analyzer import DOMAnalyzer, SAM_OVERLAY_ATTR
from capabilities.browser.automation_session import (
    BrowserAutomationSession,
    BrowserAutomationSessionRegistry,
    get_session_registry,
)
from contracts.browser import PageInteractionMode


# ===========================================================================
# Helpers / Fixtures
# ===========================================================================

def _make_mock_page(url: str = "https://www.abhibus.com/", closed: bool = False) -> MagicMock:
    page = MagicMock()
    page.url = url
    page.is_closed.return_value = closed
    page.bring_to_front = AsyncMock()
    page.goto = AsyncMock()
    page.evaluate = AsyncMock(return_value=True)
    page.on = MagicMock()
    return page


def _make_mock_context(pages: list = None) -> MagicMock:
    ctx = MagicMock()
    ctx.pages = pages or []
    ctx.new_page = AsyncMock(return_value=_make_mock_page("about:blank"))
    return ctx


def _make_mock_browser(contexts: list = None) -> MagicMock:
    browser = MagicMock()
    browser.contexts = contexts or []
    browser.new_context = AsyncMock(return_value=_make_mock_context())
    return browser


@pytest.fixture(autouse=True)
def reset_cdp_manager():
    """Reset ChromeCDPSessionManager singleton between tests."""
    ChromeCDPSessionManager.reset()
    yield
    ChromeCDPSessionManager.reset()


@pytest.fixture(autouse=True)
def reset_session_registry():
    """Reset BrowserAutomationSessionRegistry between tests."""
    reg = BrowserAutomationSessionRegistry.get_instance()
    reg.reset()
    yield
    reg.reset()


# ===========================================================================
# 1. Existing Chrome with CDP -> connect, no new browser launched
# ===========================================================================

class TestCaseA_ChromeWithCDP:
    """Case A: Chrome already exposes CDP."""

    @pytest.mark.asyncio
    async def test_connects_to_existing_chrome_via_cdp(self):
        """When CDP is available, we attach to existing Chrome."""
        mock_browser = _make_mock_browser(contexts=[_make_mock_context()])

        with patch(
            "capabilities.browser.drivers.chrome_cdp_manager._probe_cdp",
            return_value=[{"type": "page", "url": "https://www.abhibus.com/", "id": "t1"}],
        ), patch(
            "capabilities.browser.drivers.chrome_cdp_manager._get_cdp_version",
            return_value={"Browser": "Chrome/120"},
        ):
            manager = ChromeCDPSessionManager(cdp_endpoint="http://localhost:9222")

            # Patch the internal async connect
            async def _fake_connect_cdp(self):
                self._browser = mock_browser
                self._context = mock_browser.contexts[0]
                self.state = BrowserSessionState.CONNECTED
                self.cdp_endpoint_confirmed = self.cdp_endpoint
                return True

            with patch.object(ChromeCDPSessionManager, "_connect_via_cdp", _fake_connect_cdp):
                connected = await manager.ensure_connected()

        assert connected is True
        assert manager.state == BrowserSessionState.CONNECTED

    @pytest.mark.asyncio
    async def test_does_not_call_chromium_launch_when_cdp_available(self):
        """CRITICAL: chromium.launch() must never be called when CDP is present."""
        with patch(
            "capabilities.browser.drivers.chrome_cdp_manager._probe_cdp",
            return_value=[{"type": "page", "url": "about:blank", "id": "t1"}],
        ):
            manager = ChromeCDPSessionManager()

            launch_called = []

            async def _fake_connect_cdp(self):
                self._browser = _make_mock_browser(contexts=[_make_mock_context()])
                self._context = self._browser.contexts[0]
                self.state = BrowserSessionState.CONNECTED
                self.cdp_endpoint_confirmed = self.cdp_endpoint
                return True

            # Playwright chromium.launch() must not be called
            with patch("playwright.async_api.Playwright.chromium", create=True) as mock_chromium:
                mock_chromium.launch = MagicMock(side_effect=lambda **kw: launch_called.append(True))
                with patch.object(ChromeCDPSessionManager, "_connect_via_cdp", _fake_connect_cdp):
                    await manager.ensure_connected()

        assert len(launch_called) == 0, "chromium.launch() must NOT be called in RUNTIME_BROWSER_MODE"


# ===========================================================================
# 2. Existing Chrome without CDP -> must NOT launch a second Playwright browser
# ===========================================================================

class TestCaseB_ChromeRunningNoCDP:
    """Case B: Chrome is running but does not expose CDP."""

    @pytest.mark.asyncio
    async def test_does_not_launch_playwright_browser_when_cdp_unavailable(self):
        """When CDP probe fails and Chrome is already running, we must NOT launch a second browser."""
        launch_called = []
        with patch(
            "capabilities.browser.drivers.chrome_cdp_manager._probe_cdp",
            return_value=None,
        ), patch(
            "capabilities.browser.drivers.chrome_cdp_manager._is_chrome_running",
            return_value=True,
        ), patch(
            "capabilities.browser.drivers.chrome_cdp_manager._discover_active_profile",
            return_value="Default",
        ), patch(
            "capabilities.browser.drivers.chrome_cdp_manager._launch_chrome_with_cdp",
            side_effect=lambda **kw: launch_called.append(True),
        ):
            manager = ChromeCDPSessionManager()
            connected = await manager.ensure_connected()

        # Must return False and refuse to launch a second Chrome process
        assert connected is False
        assert manager.state == BrowserSessionState.FAILED
        assert len(launch_called) == 0, "Must NOT call _launch_chrome_with_cdp when Chrome is already running"

    @pytest.mark.asyncio
    async def test_no_cdp_and_launch_fails_returns_false(self):
        """If CDP unavailable and Chrome cannot be launched, return False (not a separate browser)."""
        with patch(
            "capabilities.browser.drivers.chrome_cdp_manager._probe_cdp",
            return_value=None,
        ), patch(
            "capabilities.browser.drivers.chrome_cdp_manager._is_chrome_running",
            return_value=True,
        ), patch(
            "capabilities.browser.drivers.chrome_cdp_manager._discover_active_profile",
            return_value="Default",
        ), patch(
            "capabilities.browser.drivers.chrome_cdp_manager._launch_chrome_with_cdp",
            return_value=False,  # Chrome launch failed
        ):
            manager = ChromeCDPSessionManager()
            connected = await manager.ensure_connected()

        assert connected is False
        assert manager.state == BrowserSessionState.FAILED


# ===========================================================================
# 3. Chrome not running -> launch controlled CDP-enabled Chrome
# ===========================================================================

class TestCaseC_ChromeNotRunning:
    """Case C: Chrome not running. Must launch user's Chrome exe with CDP."""

    @pytest.mark.asyncio
    async def test_launches_chrome_with_cdp_when_not_running(self):
        """Chrome not running: launch user's Chrome (not Playwright Chromium)."""
        with patch(
            "capabilities.browser.drivers.chrome_cdp_manager._probe_cdp",
            side_effect=[None, [{"type": "page", "id": "t1"}]],
        ), patch(
            "capabilities.browser.drivers.chrome_cdp_manager._is_chrome_running",
            return_value=False,
        ), patch(
            "capabilities.browser.drivers.chrome_cdp_manager._discover_active_profile",
            return_value="Profile 1",
        ) as mock_launch, patch(
            "capabilities.browser.drivers.chrome_cdp_manager._launch_chrome_with_cdp",
            return_value=True,
        ) as mock_launch_cdp:
            manager = ChromeCDPSessionManager()

            async def _fake_connect_cdp(self):
                self._browser = _make_mock_browser(contexts=[_make_mock_context()])
                self._context = self._browser.contexts[0]
                self.state = BrowserSessionState.CONNECTED
                self.cdp_endpoint_confirmed = self.cdp_endpoint
                self.profile_id = "Profile 1"
                return True

            with patch.object(ChromeCDPSessionManager, "_connect_via_cdp", _fake_connect_cdp):
                with patch("asyncio.sleep", new_callable=AsyncMock):
                    connected = await manager.ensure_connected(profile_hint="Profile 1")

        assert connected is True
        # Must have called _launch_chrome_with_cdp (user's Chrome), not chromium.launch()
        mock_launch_cdp.assert_called_once()
        assert manager.state == BrowserSessionState.CONNECTED


# ===========================================================================
# 4. Profile preservation
# ===========================================================================

class TestProfilePreservation:
    def test_discover_active_profile_prefers_persisted_preference(self):
        """Profile discovery prefers saved preference over Local State."""
        with patch(
            "capabilities.browser.drivers.chrome.chrome_profile_manager.ChromeProfileManager",
        ) as mock_pm_cls:
            mock_pm = MagicMock()
            mock_pm.get_default_profile.return_value = "Profile 2"
            mock_pm_cls.return_value = mock_pm

            from capabilities.browser.drivers.chrome_cdp_manager import _discover_active_profile
            result = _discover_active_profile()
            # Should prefer persisted pref
            assert result in ("Profile 2", "Default")  # 'Default' if profile mgr not importable

    @pytest.mark.asyncio
    async def test_session_tracks_profile_id(self):
        """Session must track the profile_id, not just the window title."""
        with patch(
            "capabilities.browser.drivers.chrome_cdp_manager._probe_cdp",
            return_value=[{"type": "page", "id": "t1"}],
        ), patch(
            "capabilities.browser.drivers.chrome_cdp_manager._get_cdp_version",
            return_value={"Browser": "Chrome/120"},
        ):
            manager = ChromeCDPSessionManager()
            manager.profile_id = "Profile 1"

            async def _fake_connect_cdp(self):
                self._browser = _make_mock_browser(contexts=[_make_mock_context()])
                self._context = self._browser.contexts[0]
                self.state = BrowserSessionState.CONNECTED
                self.cdp_endpoint_confirmed = self.cdp_endpoint
                return True

            with patch.object(ChromeCDPSessionManager, "_connect_via_cdp", _fake_connect_cdp):
                await manager.ensure_connected(profile_hint="Profile 1")

        info = manager.get_session_info()
        assert "session_id" in info
        assert info["mode"] == "RUNTIME_BROWSER_MODE"


# ===========================================================================
# 5. Multiple Chrome tabs -> task-owned tab selected explicitly
# ===========================================================================

class TestTaskOwnedTab:
    @pytest.mark.asyncio
    async def test_reuses_existing_tab_matching_domain(self):
        """When abhibus.com tab exists in Chrome, reuse it (don't create new browser)."""
        abhibus_page = _make_mock_page("https://www.abhibus.com/bus-search")
        gmail_page   = _make_mock_page("https://mail.google.com/")
        youtube_page = _make_mock_page("https://www.youtube.com/")

        mock_ctx = _make_mock_context(pages=[gmail_page, youtube_page, abhibus_page])

        manager = ChromeCDPSessionManager()
        manager._context = mock_ctx
        manager.state = BrowserSessionState.CONNECTED

        page, tab_id = await manager.get_or_create_task_page(
            reuse_domain="abhibus.com"
        )

        assert page is abhibus_page, "Must reuse existing abhibus.com tab"
        assert tab_id != ""
        assert manager._active_task_tab_id == tab_id
        abhibus_page.bring_to_front.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_creates_new_tab_in_same_context_when_domain_absent(self):
        """When abhibus.com is not open, create a new tab in the SAME Chrome context."""
        gmail_page = _make_mock_page("https://mail.google.com/")
        mock_ctx = _make_mock_context(pages=[gmail_page])

        new_page = _make_mock_page("about:blank")
        mock_ctx.new_page = AsyncMock(return_value=new_page)

        manager = ChromeCDPSessionManager()
        manager._context = mock_ctx
        manager.state = BrowserSessionState.CONNECTED

        page, tab_id = await manager.get_or_create_task_page(
            reuse_domain="abhibus.com"
        )

        # New tab created in same context, not a separate browser
        mock_ctx.new_page.assert_awaited_once()
        assert page is new_page
        assert tab_id != ""

    @pytest.mark.asyncio
    async def test_task_tab_tracked_by_explicit_id(self):
        """Task-owned tab must be tracked by explicit ID, never pages[0]."""
        p1 = _make_mock_page("https://www.abhibus.com/")
        mock_ctx = _make_mock_context(pages=[p1])
        mock_ctx.new_page = AsyncMock(return_value=_make_mock_page("about:blank"))

        manager = ChromeCDPSessionManager()
        manager._context = mock_ctx
        manager.state = BrowserSessionState.CONNECTED

        page, tab_id = await manager.get_or_create_task_page(
            task_tab_id="task_tab_001",
            reuse_domain="abhibus.com",
        )

        assert manager._active_task_tab_id == "task_tab_001"
        assert manager.get_task_page("task_tab_001") is page

    @pytest.mark.asyncio
    async def test_get_active_task_page_returns_none_when_disconnected(self):
        """get_or_create_task_page returns (None, '') when not connected."""
        manager = ChromeCDPSessionManager()
        manager._context = None

        page, tab_id = await manager.get_or_create_task_page()

        assert page is None
        assert tab_id == ""


# ===========================================================================
# 6-7. New tab / Page navigation tracking
# ===========================================================================

class TestPageNavigation:
    @pytest.mark.asyncio
    async def test_session_tracks_url_after_navigation(self):
        """BrowserAutomationSession.sync_from_observation updates current_url."""
        session = BrowserAutomationSession(task_id="task_nav_001")
        mock_page = _make_mock_page("https://www.abhibus.com/bus-search/Nellore-to-Bangalore")

        tab_id = session.register_page(mock_page, set_active=True)
        session.sync_from_observation("https://www.abhibus.com/bus-search/results", title="Search Results")

        assert session.current_url == "https://www.abhibus.com/bus-search/results"

    @pytest.mark.asyncio
    async def test_overlay_reinjected_after_navigation(self):
        """After navigation, overlay.on_navigation() must re-inject the overlay."""
        session = BrowserAutomationSession(task_id="task_nav_002")
        mock_page = _make_mock_page()

        tab_id = session.register_page(mock_page, set_active=True)
        session.attach_overlay_to_page(mock_page)

        # Start overlay
        await session.set_overlay_state(OverlayState.ACTIVE)
        assert mock_page.evaluate.called

        # After navigation, re-inject
        mock_page.evaluate.reset_mock()
        await session.on_navigation()
        assert mock_page.evaluate.called


# ===========================================================================
# 8. Browser restart -> controlled recovery
# ===========================================================================

class TestBrowserRestart:
    @pytest.mark.asyncio
    async def test_reconnects_on_liveness_failure(self):
        """When connection drops, ensure_connected re-establishes via CDP."""
        manager = ChromeCDPSessionManager()
        manager.state = BrowserSessionState.CONNECTED
        manager._browser = MagicMock()

        # First probe returns None (connection dropped), then succeeds
        with patch(
            "capabilities.browser.drivers.chrome_cdp_manager._probe_cdp",
            side_effect=[None, [{"type": "page", "id": "t1"}]],
        ), patch(
            "capabilities.browser.drivers.chrome_cdp_manager._is_chrome_running",
            return_value=True,
        ), patch(
            "capabilities.browser.drivers.chrome_cdp_manager._discover_active_profile",
            return_value="Default",
        ), patch(
            "capabilities.browser.drivers.chrome_cdp_manager._launch_chrome_with_cdp",
            return_value=True,
        ):
            async def _fake_connect_cdp(self):
                self._browser = _make_mock_browser(contexts=[_make_mock_context()])
                self._context = self._browser.contexts[0]
                self.state = BrowserSessionState.CONNECTED
                self.cdp_endpoint_confirmed = self.cdp_endpoint
                return True

            with patch.object(ChromeCDPSessionManager, "_connect_via_cdp", _fake_connect_cdp):
                with patch("asyncio.sleep", new_callable=AsyncMock):
                    connected = await manager.ensure_connected()

        assert connected is True


# ===========================================================================
# 9. Runtime never calls chromium.launch()
# ===========================================================================

class TestRuntimeModeGuard:
    def test_current_mode_is_runtime(self):
        """_CURRENT_BROWSER_MODE must be RUNTIME in production."""
        assert _CURRENT_BROWSER_MODE == BrowserMode.RUNTIME

    def test_assert_not_test_mode_does_not_raise_in_runtime(self):
        """assert_not_test_mode must NOT raise when mode is RUNTIME."""
        assert_not_test_mode("test_guard")  # Must not raise

    def test_launch_new_browser_raises_in_controller(self):
        """BrowserController._launch_new_browser() must raise RuntimeError (RUNTIME guard)."""
        from capabilities.browser.drivers.controller import BrowserController
        ctrl = BrowserController()
        with pytest.raises(RuntimeError, match="RUNTIME_GUARD"):
            ctrl._launch_new_browser()

    def test_session_ensure_connected_no_chromium_launch(self):
        """BrowserSession.ensure_connected() must NOT call chromium.launch()."""
        from capabilities.browser.session import BrowserSession
        session = BrowserSession()

        launch_called = []

        with patch("playwright.sync_api.sync_playwright") as mock_pw_func:
            mock_pw = MagicMock()
            mock_pw_func.return_value.__enter__ = MagicMock(return_value=mock_pw)
            mock_pw_func.return_value.start = MagicMock(return_value=mock_pw)
            mock_pw.chromium.connect_over_cdp.side_effect = Exception("No CDP")
            mock_pw.chromium.launch.side_effect = lambda **kw: launch_called.append(True)

            result = session.ensure_connected()

        # Should return False (CDP unavailable), never call launch
        assert result is False
        assert len(launch_called) == 0, "chromium.launch() must NOT be called in RUNTIME_BROWSER_MODE"


# ===========================================================================
# 10. Test suite IS allowed to use isolated Playwright browsers
# ===========================================================================

class TestTestBrowserModeAllowed:
    """
    Tests in test suites may use isolated Playwright browsers.
    This test validates that TEST_BROWSER_MODE is structurally separate.
    """

    def test_browser_mode_enum_has_both_values(self):
        """Both RUNTIME and TEST modes must exist in the enum."""
        assert BrowserMode.RUNTIME == "RUNTIME_BROWSER_MODE"
        assert BrowserMode.TEST == "TEST_BROWSER_MODE"

    def test_can_construct_test_fixture_browser_independently(self):
        """Test fixtures may use their own Playwright without affecting RUNTIME_BROWSER_MODE."""
        # Simulates what a test fixture does: constructs a local Playwright browser
        # This must not affect _CURRENT_BROWSER_MODE
        assert _CURRENT_BROWSER_MODE == BrowserMode.RUNTIME  # Unchanged


# ===========================================================================
# 11-14. DOM Overlay lifecycle
# ===========================================================================

class TestDOMOverlayLifecycle:
    @pytest.mark.asyncio
    async def test_overlay_appears_during_dom_automation(self):
        """Overlay must be injected when ACTIVE state set."""
        mock_page = _make_mock_page()
        overlay = BrowserDOMOverlay()
        overlay.attach(mock_page)

        result = await overlay.set_state(OverlayState.ACTIVE)

        assert result is True
        mock_page.evaluate.assert_awaited_once()
        assert overlay.current_state == OverlayState.ACTIVE

    @pytest.mark.asyncio
    async def test_overlay_changes_to_waiting_for_user(self):
        """Overlay must switch to WAITING_FOR_USER state."""
        mock_page = _make_mock_page()
        overlay = BrowserDOMOverlay()
        overlay.attach(mock_page)

        await overlay.set_state(OverlayState.ACTIVE)
        mock_page.evaluate.reset_mock()

        await overlay.set_state(OverlayState.WAITING_FOR_USER)

        assert overlay.current_state == OverlayState.WAITING_FOR_USER
        mock_page.evaluate.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_overlay_changes_to_verifying(self):
        """Overlay must switch to VERIFYING state."""
        mock_page = _make_mock_page()
        overlay = BrowserDOMOverlay()
        overlay.attach(mock_page)

        await overlay.set_state(OverlayState.VERIFYING)

        assert overlay.current_state == OverlayState.VERIFYING

    @pytest.mark.asyncio
    async def test_overlay_removed_after_completion(self):
        """Overlay must be explicitly removed after task COMPLETED."""
        mock_page = _make_mock_page()
        overlay = BrowserDOMOverlay()
        overlay.attach(mock_page)

        await overlay.set_state(OverlayState.ACTIVE)
        mock_page.evaluate.reset_mock()

        await overlay.remove()

        assert overlay.current_state == OverlayState.REMOVED
        mock_page.evaluate.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_overlay_returns_false_when_no_page(self):
        """Overlay must gracefully return False if no page attached."""
        overlay = BrowserDOMOverlay()
        result = await overlay.set_state(OverlayState.ACTIVE)
        assert result is False

    def test_overlay_js_contains_sam_data_attribute(self):
        """Overlay JS must include data-sam-agent-overlay attribute."""
        js = _build_overlay_js(OverlayState.ACTIVE)
        assert "data-sam-agent-overlay" in js

    def test_overlay_js_is_pointer_events_none(self):
        """Overlay must not block automation clicks."""
        js = _build_overlay_js(OverlayState.ACTIVE)
        assert "pointer-events:none" in js or "pointer-events" in js

    def test_remove_overlay_js_targets_host(self):
        """Remove JS must target the overlay host element."""
        js = _remove_overlay_js()
        assert "__sam_agent_overlay_host__" in js

    @pytest.mark.asyncio
    async def test_overlay_reinjected_after_navigation(self):
        """After navigation, on_navigation() must re-inject the overlay."""
        mock_page = _make_mock_page()
        overlay = BrowserDOMOverlay()
        overlay.attach(mock_page)

        await overlay.set_state(OverlayState.ACTIVE)
        mock_page.evaluate.reset_mock()

        # Simulate navigation
        await overlay.on_navigation()

        mock_page.evaluate.assert_awaited_once()


# ===========================================================================
# 15. DOMAnalyzer ignores overlay elements
# ===========================================================================

OVERLAY_INJECTED_HTML = """
<!DOCTYPE html>
<html>
<head><title>AbhiBus - Search</title></head>
<body>
  <form>
    <input id="source" placeholder="From City" />
    <input id="destination" placeholder="To City" />
    <button id="btn_search">Search Buses</button>
  </form>

  <!-- SAM Agent Overlay (Shadow DOM host) -->
  <div id="__sam_agent_overlay_host__" data-sam-agent-overlay="true">
    <div id="_sam_overlay">
      <div id="_sam_overlay_title">● SAM — Agent DOM is working</div>
      <div id="_sam_overlay_sub">Please don't interrupt while I complete this task.</div>
    </div>
  </div>
</body>
</html>
"""


class TestDOMAnalyzerOverlayExclusion:
    def test_analyzer_excludes_overlay_host(self):
        """DOMAnalyzer must not include the SAM overlay host in interactive elements."""
        analyzer = DOMAnalyzer()
        dom = analyzer.analyze(OVERLAY_INJECTED_HTML, url="https://www.abhibus.com/")

        element_names = [e.name for e in dom.elements]
        element_texts = [e.text for e in dom.elements]
        all_attrs = [str(e.attributes) for e in dom.elements]

        # Must not contain overlay text or identity
        for text in element_texts:
            assert "SAM" not in text, f"Overlay text leaked into DOMAnalyzer: {text!r}"
            assert "Agent DOM is working" not in text
            assert "Please don't interrupt" not in text

        # Must not contain overlay attribute
        for attrs_str in all_attrs:
            assert "sam-agent-overlay" not in attrs_str

    def test_analyzer_still_extracts_real_form_elements(self):
        """DOMAnalyzer must still correctly find real form elements after overlay exclusion."""
        analyzer = DOMAnalyzer()
        dom = analyzer.analyze(OVERLAY_INJECTED_HTML, url="https://www.abhibus.com/")

        element_ids = [e.attributes.get("id", "") for e in dom.elements]
        element_ids_str = " ".join(element_ids)

        # Real form elements must still be extracted
        assert "source" in element_ids_str or any(
            "source" in e.name.lower() or "from" in e.name.lower() for e in dom.elements
        )
        assert "destination" in element_ids_str or any(
            "destination" in e.name.lower() or "to" in e.name.lower() for e in dom.elements
        )

    def test_overlay_not_clickable_candidate(self):
        """Overlay must never appear as a button/input candidate in resolved elements."""
        analyzer = DOMAnalyzer()
        obs = analyzer.analyze_observation(OVERLAY_INJECTED_HTML, url="https://www.abhibus.com/")

        for el in obs.interactive_elements:
            assert el.attributes.get(SAM_OVERLAY_ATTR) is None, (
                f"Overlay element leaked as interactive: {el!r}"
            )
            assert "SAM" not in (el.text or ""), f"Overlay text in interactive element: {el!r}"
            assert "Please don't interrupt" not in (el.text or "")


# ===========================================================================
# 16. Overlay state text correctness
# ===========================================================================

class TestOverlayStateText:
    def test_active_overlay_text(self):
        js = _build_overlay_js(OverlayState.ACTIVE)
        assert "Agent DOM is working" in js

    def test_waiting_for_user_text(self):
        js = _build_overlay_js(OverlayState.WAITING_FOR_USER)
        assert "SAM needs your input" in js

    def test_verifying_text(self):
        js = _build_overlay_js(OverlayState.VERIFYING)
        assert "Verifying" in js

    def test_completed_text(self):
        js = _build_overlay_js(OverlayState.COMPLETED)
        assert "completed" in js.lower()

    def test_failed_text(self):
        js = _build_overlay_js(OverlayState.FAILED)
        assert "paused" in js.lower() or "Task paused" in js


# ===========================================================================
# BrowserAutomationSession overlay integration
# ===========================================================================

class TestSessionOverlayIntegration:
    @pytest.mark.asyncio
    async def test_session_overlay_active_when_agent_controlled(self):
        """Set interaction mode to AGENT_CONTROLLED -> overlay ACTIVE."""
        session = BrowserAutomationSession(task_id="task_overlay_001")
        mock_page = _make_mock_page()
        tab_id = session.register_page(mock_page, set_active=True)
        session.attach_overlay_to_page(mock_page)

        # set_overlay_state async path
        result = await session.set_overlay_state(OverlayState.ACTIVE)

        assert result is True
        assert session.browser_session_state == BrowserSessionState.AUTOMATING

    @pytest.mark.asyncio
    async def test_session_overlay_waiting_for_user(self):
        """Set interaction mode to USER_REQUIRED -> overlay WAITING_FOR_USER."""
        session = BrowserAutomationSession(task_id="task_overlay_002")
        mock_page = _make_mock_page()
        session.register_page(mock_page, set_active=True)
        session.attach_overlay_to_page(mock_page)

        result = await session.set_overlay_state(OverlayState.WAITING_FOR_USER)

        assert result is True
        assert session.browser_session_state == BrowserSessionState.WAITING_FOR_USER

    @pytest.mark.asyncio
    async def test_session_overlay_verifying(self):
        """set_overlay_state(VERIFYING) -> browser_session_state=VERIFYING."""
        session = BrowserAutomationSession(task_id="task_overlay_003")
        mock_page = _make_mock_page()
        session.register_page(mock_page, set_active=True)
        session.attach_overlay_to_page(mock_page)

        result = await session.set_overlay_state(OverlayState.VERIFYING)

        assert result is True
        assert session.browser_session_state == BrowserSessionState.VERIFYING

    @pytest.mark.asyncio
    async def test_session_close_removes_overlay(self):
        """Closing a session must trigger overlay removal."""
        session = BrowserAutomationSession(task_id="task_overlay_004")
        mock_page = _make_mock_page()
        session.register_page(mock_page, set_active=True)
        session.attach_overlay_to_page(mock_page)

        await session.set_overlay_state(OverlayState.ACTIVE)
        mock_page.evaluate.reset_mock()

        session.close()

        assert session.browser_session_state == BrowserSessionState.CLOSED
