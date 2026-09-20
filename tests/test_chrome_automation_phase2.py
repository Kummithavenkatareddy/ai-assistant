"""
Buddy Phase 2: Browser Automation Foundation Test Suite
Covers Scenarios A through T:
A. Chrome process not running
B. Chrome process running but no window
C. Chrome window found
D. Chrome already focused
E. Chrome minimized
F. Profile chooser detected
G. Exact profile selected
H. Profile not found
I. Address bar focus
J. URL navigation
K. Navigation timeout
L. Verification unavailable
M. Successful browser_open with verification unavailable
N. browser_open must NOT become failure because verification unavailable
O. YouTube search
P. Unsupported website capability
Q. Multi-step open + search
R. No duplicate Chrome process
S. No unnecessary new tab
T. ActionResult contract consistency
"""

import pytest
import time
from unittest.mock import patch, MagicMock
from core.models import ActionResult
from services.browser.chrome.chrome_state import (
    ChromeState,
    ChromeWindowState,
    ChromeNavigationState,
)
from services.browser.chrome.chrome_process_manager import ChromeProcessManager
from services.browser.chrome.chrome_window_manager import ChromeWindowManager, ChromeWindowInfo
from services.browser.chrome.chrome_profile_manager import ChromeProfileManager
from services.browser.chrome.chrome_navigation_controller import ChromeNavigationController
from services.browser.chrome.chrome_controller import ChromeController
from services.browser.browser_automation_controller import BrowserAutomationController
from services.browser.search.website_search_controller import WebsiteSearchController


# =========================================================================
# Test A: Chrome process not running
# =========================================================================
def test_scenario_a_chrome_process_not_running():
    pm = ChromeProcessManager()
    with patch.object(pm, "get_chrome_pids", return_value=set()):
        assert pm.is_chrome_running() is False

    ctrl = ChromeController()
    with patch.object(ctrl.process_manager, "is_chrome_running", return_value=False):
        state = ctrl.get_chrome_state()
        assert state.process_running is False
        assert state.browser_ready is False
        assert state.state_enum == ChromeWindowState.CHROME_NOT_RUNNING


# =========================================================================
# Test B: Chrome process running but no window
# =========================================================================
def test_scenario_b_chrome_process_running_no_window():
    ctrl = ChromeController()
    with patch.object(ctrl.process_manager, "is_chrome_running", return_value=True), \
         patch.object(ctrl.window_manager, "enumerate_chrome_windows", return_value=[]):
        state = ctrl.get_chrome_state()
        assert state.process_running is True
        assert state.window_found is False
        assert state.browser_ready is False
        assert state.state_enum == ChromeWindowState.CHROME_PROCESS_RUNNING


# =========================================================================
# Test C: Chrome window found
# =========================================================================
def test_scenario_c_chrome_window_found():
    ctrl = ChromeController()
    mock_win = ChromeWindowInfo(
        hwnd=12345,
        title="Google - Google Chrome",
        pid=999,
        is_visible=True,
        is_iconic=False,
        is_focused=False
    )
    with patch.object(ctrl.process_manager, "is_chrome_running", return_value=True), \
         patch.object(ctrl.window_manager, "enumerate_chrome_windows", return_value=[mock_win]):
        state = ctrl.get_chrome_state()
        assert state.window_found is True
        assert state.hwnd == 12345
        assert state.state_enum == ChromeWindowState.CHROME_WINDOW_FOUND
        assert state.browser_ready is True


# =========================================================================
# Test D: Chrome already focused
# =========================================================================
def test_scenario_d_chrome_already_focused():
    ctrl = ChromeController()
    mock_win = ChromeWindowInfo(
        hwnd=12345,
        title="Google - Google Chrome",
        pid=999,
        is_visible=True,
        is_iconic=False,
        is_focused=True
    )
    with patch.object(ctrl.process_manager, "is_chrome_running", return_value=True), \
         patch.object(ctrl.window_manager, "enumerate_chrome_windows", return_value=[mock_win]):
        state = ctrl.get_chrome_state()
        assert state.focused is True
        assert state.state_enum == ChromeWindowState.CHROME_WINDOW_FOCUSED
        assert state.browser_ready is True


# =========================================================================
# Test E: Chrome minimized -> restored and focused
# =========================================================================
def test_scenario_e_chrome_minimized():
    wm = ChromeWindowManager()
    with patch("win32gui.IsIconic", return_value=True), \
         patch("win32gui.ShowWindow") as mock_show, \
         patch.object(wm, "get_foreground_hwnd", side_effect=[0, 12345]):
        res = wm.focus_chrome(12345)
        mock_show.assert_called()
        assert res == ChromeWindowManager.FOCUS_SUCCESS


# =========================================================================
# Test F: Profile chooser detected
# =========================================================================
def test_scenario_f_profile_chooser_detected():
    ctrl = ChromeController()
    mock_win = ChromeWindowInfo(
        hwnd=54321,
        title="Who's using Chrome?",
        pid=999,
        is_visible=True,
        is_iconic=False,
        is_focused=True
    )
    with patch.object(ctrl.process_manager, "is_chrome_running", return_value=True), \
         patch.object(ctrl.window_manager, "enumerate_chrome_windows", return_value=[mock_win]):
        state = ctrl.get_chrome_state()
        assert state.profile_chooser is True
        assert state.browser_ready is False
        assert state.state_enum == ChromeWindowState.CHROME_PROFILE_CHOOSER_VISIBLE


# =========================================================================
# Test G: Exact profile selected
# =========================================================================
def test_scenario_g_exact_profile_selected():
    pm = ChromeProfileManager()
    fake_profiles = {
        "Default": {"directory": "Default", "name": "Work", "user_name": "work@corp.com"},
        "Profile 1": {"directory": "Profile 1", "name": "venkatareddy", "user_name": "reddy@gmail.com"},
        "Profile 3": {"directory": "Profile 3", "name": "college", "user_name": "student@bit.edu"},
    }
    with patch.object(pm, "get_available_profiles", return_value=fake_profiles):
        # User says 'Reddy'
        match1 = pm.match_profile("Reddy")
        assert match1 is not None
        assert match1["directory"] == "Profile 1"

        # User says 'Personal'
        match2 = pm.match_profile("Personal")
        assert match2 is not None
        assert match2["directory"] == "Profile 1"

        # User says 'College'
        match3 = pm.match_profile("College")
        assert match3 is not None
        assert match3["directory"] == "Profile 3"

        # User says 'Work'
        match4 = pm.match_profile("Work")
        assert match4 is not None
        assert match4["directory"] == "Default"


# =========================================================================
# Test H: Profile not found
# =========================================================================
def test_scenario_h_profile_not_found():
    pm = ChromeProfileManager()
    fake_profiles = {
        "Default": {"directory": "Default", "name": "Work", "user_name": "work@corp.com"},
        "Profile 1": {"directory": "Profile 1", "name": "venkatareddy", "user_name": "reddy@gmail.com"},
    }
    with patch.object(pm, "get_available_profiles", return_value=fake_profiles):
        match = pm.match_profile("NonExistentProfileXYZ")
        assert match is None


# =========================================================================
# Test I: Address bar focus
# =========================================================================
def test_scenario_i_address_bar_focus():
    nc = ChromeNavigationController()
    with patch("ctypes.windll.user32.keybd_event") as mock_key:
        ok = nc.focus_address_bar()
        assert ok is True
        assert mock_key.call_count >= 4  # Ctrl down, L down, L up, Ctrl up


# =========================================================================
# Test J: URL navigation
# =========================================================================
def test_scenario_j_url_navigation():
    nc = ChromeNavigationController()
    with patch.object(nc, "focus_address_bar", return_value=True), \
         patch.object(nc, "paste_and_submit_url", return_value=True):
        res = nc.navigate("https://www.youtube.com")
        assert res["state"] == ChromeNavigationState.NAVIGATION_READY
        assert "youtube.com" in res["url"]


# =========================================================================
# Test K: Navigation timeout / failure
# =========================================================================
def test_scenario_k_navigation_timeout():
    nc = ChromeNavigationController()
    with patch.object(nc, "focus_address_bar", return_value=False):
        res = nc.navigate("https://www.youtube.com")
        assert res["state"] == ChromeNavigationState.NAVIGATION_FAILED
        assert res["error"] == "ADDRESS_BAR_FOCUS_FAILED"


# =========================================================================
# Test L: Verification unavailable
# =========================================================================
def test_scenario_l_verification_unavailable():
    ctrl = ChromeController()
    with patch("urllib.request.urlopen", side_effect=Exception("CDP offline")), \
         patch.object(ctrl.window_manager, "enumerate_chrome_windows", return_value=[]):
        verif_ok, verif_stat = ctrl.verify_url_opened("https://www.youtube.com")
        assert verif_ok is False
        assert verif_stat == "UNAVAILABLE"


# =========================================================================
# Test M: Successful browser_open with verification unavailable
# =========================================================================
def test_scenario_m_successful_browser_open_verification_unavailable():
    ctrl = ChromeController()
    mock_ready_state = ChromeState(process_running=True, window_found=True, focused=True, browser_ready=True, hwnd=123)
    with patch.object(ctrl, "ensure_chrome_ready", return_value=(True, mock_ready_state, "READY")), \
         patch.object(ctrl.window_manager, "focus_chrome", return_value=ChromeWindowManager.FOCUS_SUCCESS), \
         patch.object(ctrl.navigation_controller, "navigate", return_value={"state": ChromeNavigationState.NAVIGATION_READY}), \
         patch.object(ctrl, "verify_url_opened", return_value=(False, "UNAVAILABLE")):
        res = ctrl.navigate_url("https://www.youtube.com")

        assert res.success is True
        assert res.verified is False
        assert res.verification_status == "UNAVAILABLE"
        assert res.error_type is None
        assert "youtube.com" in res.message


# =========================================================================
# Test N: browser_open must NOT become failure because verification unavailable
# =========================================================================
def test_scenario_n_browser_open_not_failure_in_conversation_manager():
    from core.conversation_manager import ConversationManager
    cm = ConversationManager()

    execution_results = [
        {
            "action": "browser_open",
            "success": True,
            "verified": False,
            "verification_status": "UNAVAILABLE",
            "verification": "Browser opened https://www.youtube.com (verification: UNAVAILABLE)"
        }
    ]

    with patch("core.conversation_manager.ai.generate_chat", return_value={"text": "Opened YouTube."}):
        response = cm.generate_execution_response(
            original_command="open youtube",
            execution_results=execution_results,
            goal_status="COMPLETED"
        )
        assert "Sorry, the action failed" not in response
        assert "UNAVAILABLE" not in response
        assert response == "Opened YouTube"


# =========================================================================
# Test O: YouTube search
# =========================================================================
def test_scenario_o_youtube_search():
    from services.browser.search.adapters.youtube_adapter import YouTubeAdapter
    adapter = YouTubeAdapter()

    with patch("services.browser.chrome.chrome_controller.ChromeController.ensure_chrome_ready", return_value=(True, MagicMock(title="YouTube"), "READY")), \
         patch("services.browser.chrome.chrome_controller.ChromeController.verify_url_opened", return_value=(True, "VERIFIED")), \
         patch("ctypes.windll.user32.keybd_event"), \
         patch("services.browser.chrome.chrome_navigation_controller.ChromeNavigationController.paste_and_submit_url", return_value=True):
        res = adapter.search("python async programming")
        assert res.success is True
        assert "python async programming" in res.message
        assert res.action == "youtube_search"


# =========================================================================
# Test P: Unsupported website capability returns CAPABILITY_NOT_SUPPORTED
# =========================================================================
def test_scenario_p_unsupported_website_capability():
    from services.browser.search.adapters.bookmyshow_adapter import BookMyShowAdapter
    adapter = BookMyShowAdapter()
    res = adapter.book_tickets()

    assert res.success is False
    assert res.error_type == "CAPABILITY_NOT_SUPPORTED"
    assert res.verification_status == "CAPABILITY_NOT_SUPPORTED"


# =========================================================================
# Test Q: Multi-step open + search reuses existing session
# =========================================================================
def test_scenario_q_multi_step_open_and_search():
    bac = BrowserAutomationController.get()
    mock_action_res = ActionResult(success=True, action="browser_open", message="Opened YouTube", verified=False, verification_status="UNAVAILABLE")

    with patch.object(bac.chrome_controller, "navigate_url", return_value=mock_action_res), \
         patch.object(bac.search_controller, "search", return_value=ActionResult(success=True, action="youtube_search", message="Searched YouTube", verified=False, verification_status="UNAVAILABLE")):
        # Step 1: Open YouTube
        res1 = bac.open_url("https://www.youtube.com")
        assert res1.success is True
        assert bac.browser_context["current_site"] == "youtube.com"

        # Step 2: Search YouTube
        res2 = bac.search(site="youtube", query="Python tutorials")
        assert res2.success is True
        assert bac.browser_context["last_search"] == "Python tutorials"
        assert bac.browser_context["last_action"] == "website_search"


# =========================================================================
# Test R: No duplicate Chrome process
# =========================================================================
def test_scenario_r_no_duplicate_chrome_process():
    ctrl = ChromeController()
    mock_state = ChromeState(process_running=True, window_found=True, focused=True, browser_ready=True)

    with patch.object(ctrl, "get_chrome_state", return_value=mock_state), \
         patch.object(ctrl.process_manager, "launch_chrome") as mock_launch:
        is_ready, state, msg = ctrl.ensure_chrome_ready()
        assert is_ready is True
        mock_launch.assert_not_called()


# =========================================================================
# Test S: No unnecessary new tab when target domain is active
# =========================================================================
def test_scenario_s_no_unnecessary_new_tab():
    ctrl = ChromeController()
    active_win = ChromeWindowInfo(hwnd=999, title="YouTube - Google Chrome", pid=123, is_visible=True, is_iconic=False, is_focused=True)

    with patch.object(ctrl.window_manager, "enumerate_chrome_windows", return_value=[active_win]), \
         patch.object(ctrl.window_manager, "focus_chrome", return_value=ChromeWindowManager.FOCUS_SUCCESS), \
         patch.object(ctrl, "ensure_chrome_ready", return_value=(True, ChromeState(process_running=True, window_found=True, browser_ready=True, hwnd=999), "READY")), \
         patch.object(ctrl.navigation_controller, "open_new_tab_shortcut") as mock_new_tab:
        res = ctrl.navigate_url("https://www.youtube.com", reuse_tab=True)
        assert res.success is True
        mock_new_tab.assert_not_called()


# =========================================================================
# Test T: ActionResult contract consistency
# =========================================================================
def test_scenario_t_action_result_contract_consistency():
    res = ActionResult(
        success=True,
        action="browser_open",
        message="Opened URL",
        data={"url": "https://www.youtube.com"},
        duration_ms=45.2,
        verified=False,
        verification_status="UNAVAILABLE",
        error_type=None
    )

    # Standard attributes
    assert hasattr(res, "success")
    assert hasattr(res, "action")
    assert hasattr(res, "message")
    assert hasattr(res, "data")
    assert hasattr(res, "duration_ms")
    assert hasattr(res, "verified")
    assert hasattr(res, "verification_status")
    assert hasattr(res, "error_type")

    # Dict access
    assert res["success"] is True
    assert res["verified"] is False
    assert res["verification_status"] == "UNAVAILABLE"
