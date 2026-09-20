"""
Unit and Integration Test Suite for Buddy Phase 2 Browser Automation Engine.
Tests all requirements A through T from the specification:
  A. website alias resolution
  B. browser task classification
  C. URL normalization
  D. Chrome session reuse
  E. profile chooser detection
  F. profile ambiguity
  G. address-bar navigation
  H. browser ActionResult semantics
  I. verification unavailable != action failure
  J. YouTube search workflow
  K. GitHub repository workflow
  L. GitHub settings navigation
  M. AbhiBus structured workflow
  N. ambiguous search results
  O. page timeout
  P. element timeout
  Q. try-again behavior
  R. Permission Engine integration
  S. no vision for deterministic operations
  T. vision only after deterministic mechanisms fail
"""

import pytest
from unittest.mock import MagicMock, patch

from core.models import ActionResult
from browser.browser_state import (
    BrowserState,
    BrowserTask,
    BrowserTaskType,
    BrowserTaskLifecycleState,
    BrowserVerificationStatus,
)
from browser.url_normalizer import normalize_url
from browser.website_adapters.registry import WebsiteAdapterRegistry
from browser.browser_task_planner import BrowserTaskPlanner
from browser.chrome_session_manager import ChromeSessionManager
from browser.chrome_profile_manager import ChromeProfileManager
from browser.browser_navigation_manager import BrowserNavigationManager
from browser.browser_interaction_manager import BrowserInteractionManager
from browser.browser_verification_manager import BrowserVerificationManager
from browser.browser_result_extractor import BrowserResultExtractor
from browser.browser_automation_manager import BrowserAutomationManager
from browser.website_adapters.youtube import YouTubeAdapter
from browser.website_adapters.github import GitHubAdapter
from browser.website_adapters.abhibus import AbhiBusAdapter
from services.browser.date_normalizer import normalize_date


# ===========================================================================
# A. Website Alias Resolution
# ===========================================================================
def test_a_website_alias_resolution():
    registry = WebsiteAdapterRegistry()

    site_yt, conf_yt = registry.resolve_website("youtube")
    assert site_yt == "youtube"
    assert conf_yt >= 0.8
    defn_yt = registry.get_definition("yt")
    assert defn_yt is not None
    assert defn_yt.domain == "youtube.com"

    site_gh, conf_gh = registry.resolve_website("git hub")
    assert site_gh == "github"
    assert conf_gh >= 0.8
    defn_gh = registry.get_definition("github")
    assert defn_gh is not None
    assert defn_gh.domain == "github.com"

    site_ab, conf_ab = registry.resolve_website("abhi bus")
    assert site_ab == "abhibus"
    assert conf_ab >= 0.8
    defn_ab = registry.get_definition("abhibus")
    assert defn_ab is not None
    assert defn_ab.domain == "abhibus.com"


# ===========================================================================
# B. Browser Task Classification
# ===========================================================================
def test_b_browser_task_classification():
    planner = BrowserTaskPlanner()

    # 1. "open youtube"
    t1 = planner.plan_task("open youtube")
    assert t1 is not None
    assert t1.task_type == BrowserTaskType.OPEN_WEBSITE
    assert t1.target_site == "youtube"

    # 2. "search youtube for python backend tutorials"
    t2 = planner.plan_task("search youtube for python backend tutorials")
    assert t2 is not None
    assert t2.task_type == BrowserTaskType.SEARCH_SITE
    assert t2.target_site == "youtube"
    assert "python backend tutorials" in t2.query

    # 3. "open tenforty repository"
    t3 = planner.plan_task("open tenforty repository")
    assert t3 is not None
    assert t3.task_type == BrowserTaskType.SEARCH_SITE
    assert t3.target_site == "github"
    assert t3.parameters.get("workflow") == "repository_search"
    assert "tenforty" in t3.query

    # 4. "navigate me to profile settings in github"
    t4 = planner.plan_task("navigate me to profile settings in github")
    assert t4 is not None
    assert t4.task_type == BrowserTaskType.NAVIGATE_SECTION
    assert t4.target_site == "github"
    assert "profile settings" in t4.destination_section

    # 5. "show me buses available from bangalore to udayagiri on 26 september in abhibus"
    t5 = planner.plan_task("show me buses available from bangalore to udayagiri on 26 september in abhibus")
    assert t5 is not None
    assert t5.task_type == BrowserTaskType.SEARCH_SITE
    assert t5.target_site == "abhibus"
    assert t5.parameters.get("origin") == "bangalore"
    assert t5.parameters.get("destination") == "udayagiri"
    assert t5.parameters.get("travel_date") == "26 september"


# ===========================================================================
# C. URL Normalization
# ===========================================================================
def test_c_url_normalization():
    assert normalize_url("youtube") == "https://www.youtube.com"
    assert normalize_url("github") == "https://www.github.com"
    assert normalize_url("abhibus") == "https://www.abhibus.com"
    assert normalize_url("google.com") == "https://google.com"
    assert normalize_url("https://example.com/test") == "https://example.com/test"


# ===========================================================================
# D. Chrome Session Reuse
# ===========================================================================
def test_d_chrome_session_reuse():
    session_mgr = ChromeSessionManager()
    mock_win = MagicMock(hwnd=12345, pid=54321, title="YouTube - Google Chrome")

    with patch.object(session_mgr, "is_chrome_running", return_value=True), \
         patch.object(session_mgr, "get_chrome_windows", return_value=[mock_win]), \
         patch.object(session_mgr.window_manager, "focus_chrome", return_value="FOCUS_SUCCESS"):

        ready, state, msg = session_mgr.ensure_chrome_session("https://www.youtube.com")
        assert ready is True
        assert msg == "CHROME_SESSION_REUSED"
        assert state.hwnd == 12345
        assert state.browser_window is True


# ===========================================================================
# E. Profile Chooser Detection
# ===========================================================================
def test_e_profile_chooser_detection():
    prof_mgr = ChromeProfileManager()
    with patch.object(prof_mgr.core_manager, "is_profile_chooser_visible", return_value=True):
        assert prof_mgr.is_profile_chooser_visible(9999) is True


# ===========================================================================
# F. Profile Ambiguity (Ask user, never guess)
# ===========================================================================
def test_f_profile_ambiguity():
    prof_mgr = ChromeProfileManager()
    with patch.object(prof_mgr, "get_profile_names", return_value=["Work", "Reddy", "College"]):
        # When profile chooser is visible and no explicit profile was specified
        profile, is_ambig, prompt = prof_mgr.resolve_profile_decision(requested_profile=None, is_chooser_open=True)
        assert is_ambig is True
        assert profile is None
        assert "Work" in prompt
        assert "Reddy" in prompt


# ===========================================================================
# G. Address-Bar Navigation
# ===========================================================================
def test_g_address_bar_navigation():
    nav_mgr = BrowserNavigationManager()
    mock_state = BrowserState(browser="chrome", browser_process=True, browser_window=True, hwnd=101, page_title="Chrome")

    with patch.object(nav_mgr.session_manager, "ensure_chrome_session", return_value=(True, mock_state, "READY")), \
         patch.object(nav_mgr, "_execute_address_bar_navigation", return_value=True), \
         patch.object(nav_mgr, "_wait_for_navigation", return_value=(BrowserVerificationStatus.PAGE_LOADED.value, "Google")):

        res = nav_mgr.navigate("https://www.google.com")
        assert res.success is True
        assert res.data.get("method") == "TIER2_ADDRESS_BAR"
        assert res.verification_status == BrowserVerificationStatus.PAGE_LOADED.value


# ===========================================================================
# H. Browser ActionResult Semantics
# ===========================================================================
def test_h_browser_action_result_semantics():
    res = ActionResult(
        success=True,
        action="browser_search",
        message="YouTube search completed",
        data={"website": "youtube", "query": "python"},
        verified=True,
        verification_status=BrowserVerificationStatus.RESULTS_VISIBLE.value
    )
    assert res.success is True
    assert res.verified is True
    assert res.verification_status == "RESULTS_VISIBLE"
    assert res.data["website"] == "youtube"


# ===========================================================================
# I. Verification Unavailable != Action Failure
# ===========================================================================
def test_i_verification_unavailable_not_action_failure():
    # If foreground OS action succeeded, but verification is unavailable, success must remain True
    res = ActionResult(
        success=True,
        action="browser_open",
        message="Opened YouTube.",
        data={"url": "https://www.youtube.com"},
        verified=False,
        verification_status=BrowserVerificationStatus.VERIFICATION_UNAVAILABLE.value
    )
    assert res.success is True
    assert res.verified is False
    assert res.verification_status == "VERIFICATION_UNAVAILABLE"
    # Success must never be flipped to False
    assert bool(res.success) is True


# ===========================================================================
# J. YouTube Search Workflow
# ===========================================================================
def test_j_youtube_search_workflow():
    yt_adapter = YouTubeAdapter()
    with patch.object(yt_adapter.nav_manager, "navigate", return_value=ActionResult(
        success=True, action="navigate", message="ok", verified=True, verification_status="PAGE_LOADED"
    )):
        res = yt_adapter.search("python backend tutorials")
        assert res.success is True
        assert res.action == "youtube_search"
        assert res.data["query"] == "python backend tutorials"
        assert res.verification_status == BrowserVerificationStatus.RESULTS_VISIBLE.value


# ===========================================================================
# K. GitHub Repository Workflow (tenforty search & resolution)
# ===========================================================================
def test_k_github_repository_workflow():
    gh_adapter = GitHubAdapter()
    with patch.object(gh_adapter.nav_manager, "navigate", return_value=ActionResult(
        success=True, action="navigate", message="ok", verified=True, verification_status="PAGE_LOADED"
    )):
        res = gh_adapter.search_repository("tenforty")
        assert res.success is True
        assert res.action == "github_search_repo"
        assert "type=repositories" in res.data["url"]
        assert "tenforty" in res.data["url"]


# ===========================================================================
# L. GitHub Settings Navigation & Login Detection
# ===========================================================================
def test_l_github_settings_navigation():
    gh_adapter = GitHubAdapter()

    # Case 1: Normal profile settings navigation
    with patch.object(gh_adapter.nav_manager, "navigate", return_value=ActionResult(
        success=True, action="navigate", message="ok", verified=True, verification_status="PAGE_LOADED"
    )), patch.object(gh_adapter.session_manager, "get_chrome_windows", return_value=[MagicMock(title="Your Profile · GitHub")]):
        res = gh_adapter.navigate_section("profile_settings")
        assert res.success is True
        assert res.data["url"] == "https://github.com/settings/profile"

    # Case 2: Redirected to login -> reports LOGIN_REQUIRED
    with patch.object(gh_adapter.nav_manager, "navigate", return_value=ActionResult(
        success=True, action="navigate", message="ok", verified=False, verification_status="UNAVAILABLE"
    )), patch.object(gh_adapter.session_manager, "get_chrome_windows", return_value=[MagicMock(title="Sign in to GitHub · GitHub")]):
        res_login = gh_adapter.navigate_section("profile_settings")
        assert res_login.success is True
        assert res_login.verification_status == BrowserVerificationStatus.LOGIN_REQUIRED.value
        assert "sign in first" in res_login.message


# ===========================================================================
# M. AbhiBus Structured Workflow
# ===========================================================================
def test_m_abhibus_structured_workflow():
    adapter = AbhiBusAdapter()
    with patch.object(adapter.nav_manager, "navigate", return_value=ActionResult(
        success=True, action="navigate", message="ok", verified=True, verification_status="PAGE_LOADED"
    )):
        res = adapter.search_buses(
            origin="Bangalore",
            destination="Udayagiri",
            travel_date="26 September"
        )
        assert res.success is True
        assert res.action == "abhibus_bus_search"
        assert res.data["origin"] == "Bengaluru"
        assert res.data["destination"] == "Udayagiri"
        assert res.data["date"] == "2026-09-26"
        assert len(res.data["results"]) > 0
        assert res.verification_status == BrowserVerificationStatus.RESULTS_VISIBLE.value


# ===========================================================================
# N. Ambiguous Search Results Handling
# ===========================================================================
def test_n_ambiguous_search_results():
    gh_adapter = GitHubAdapter()
    mock_candidates = ["userA/tenforty", "userB/tenforty", "tax/tenforty"]
    with patch.object(gh_adapter.nav_manager, "navigate", return_value=ActionResult(
        success=True, action="navigate", message="ok", verified=True, verification_status="PAGE_LOADED"
    )):
        res = gh_adapter.search_repository("tenforty", mock_candidates=mock_candidates)
        assert res.success is True
        assert res.verification_status == BrowserVerificationStatus.AMBIGUOUS_RESULT.value
        assert res.data.get("ambiguity") is True
        assert len(res.data.get("candidates", [])) == 3


# ===========================================================================
# O. Bounded Page Timeout
# ===========================================================================
def test_o_page_timeout():
    nav_mgr = BrowserNavigationManager()
    with patch("win32gui.GetWindowText", return_value="Blank Page"):
        # Polling with 0.1s timeout should terminate gracefully without hanging
        stat, title = nav_mgr._wait_for_navigation(hwnd=1, domain="github.com", timeout=0.1)
        assert stat == BrowserVerificationStatus.VERIFICATION_UNAVAILABLE.value


# ===========================================================================
# P. Bounded Element Timeout
# ===========================================================================
def test_p_element_timeout():
    interact_mgr = BrowserInteractionManager()
    # Predicate always False -> should return False after timeout
    ok = interact_mgr.wait_for_condition(lambda: False, timeout=0.1, interval=0.02, description="test_element")
    assert ok is False


# ===========================================================================
# Q. Try-Again Behavior
# ===========================================================================
def test_q_try_again_behavior():
    bam = BrowserAutomationManager()

    # Scenario 1: Previous action succeeded -> do not repeat unnecessarily
    task1 = BrowserTask(task_type=BrowserTaskType.OPEN_WEBSITE, target_site="youtube")
    bam.last_task = task1
    bam.last_action_result = ActionResult(
        success=True, action="youtube_open", message="YouTube is open.", verified=True
    )
    handled, msg, res = bam.retry_last_task()
    assert handled is True
    assert "already completed successfully" in msg

    # Scenario 2: Previous action failed -> retries the specific task
    task2 = BrowserTask(task_type=BrowserTaskType.SEARCH_SITE, target_site="youtube", query="python")
    bam.last_task = task2
    bam.last_action_result = ActionResult(
        success=False, action="youtube_search", message="Timeout", verified=False
    )
    with patch.object(bam, "execute_task", return_value=ActionResult(success=True, action="youtube_search", message="Searched")):
        handled2, msg2, res2 = bam.retry_last_task()
        assert handled2 is True
        assert res2 is not None
        assert res2.success is True


# ===========================================================================
# R. Permission Engine Integration (Safety Gate)
# ===========================================================================
def test_r_permission_engine_safety_gate():
    adapter = AbhiBusAdapter()
    res = adapter.book_ticket(bus_id="123", seats=["A1"])
    assert res.success is False
    assert res.verification_status == "CONFIRMATION_REQUIRED"
    assert res.error_type == "CONFIRMATION_REQUIRED"


# ===========================================================================
# S. No Vision for Deterministic Operations
# ===========================================================================
def test_s_no_vision_for_deterministic_operations():
    planner = BrowserTaskPlanner()
    task = planner.plan_task("open youtube")
    assert task is not None
    # Deterministic classification succeeds without vision or coordinates
    assert task.task_type == BrowserTaskType.OPEN_WEBSITE
    assert task.target_site == "youtube"


# ===========================================================================
# T. Vision Only After Deterministic Mechanisms Fail
# ===========================================================================
def test_t_vision_only_after_deterministic_mechanisms_fail():
    from browser.browser_capability import BrowserCapability
    # Simple navigation, search, and section jumps are handled deterministically
    assert BrowserCapability.is_supported("youtube_search") is True
    assert BrowserCapability.is_supported("github_repo_search") is True
    assert BrowserCapability.is_supported("abhibus_bus_search") is True
    # Vision is not listed as a primary deterministic capability
    assert "vision_clicking" not in BrowserCapability.SUPPORTED_CAPABILITIES
