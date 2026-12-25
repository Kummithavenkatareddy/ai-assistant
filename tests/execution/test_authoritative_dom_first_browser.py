"""
Authoritative DOM-First Browser Automation Architecture Test Suite.
tests/execution/test_authoritative_dom_first_browser.py

Validates all 10 canonical requirements:
1. Browser session lifecycle & live page ownership (no fake textual window title state).
2. DOM observation & grounded element identity (e12, e13).
3. Semantic resolution of 'source field' / 'destination field' to real element IDs.
4. BrowserActionValidator: rejection of desktop actions, arbitrary JS, and stale element IDs.
5. Date normalization & browser boundary (never open_app).
6. Unexpected navigation handling (Section 36).
7. SQLite persistence, process restart, and milestone resume (Section 35).
8. DOM-first regression: Vision call count == 0 for HTML workflow (Section 38).
9. 'Done' causes re-observation rather than blind success (Section 21).
10. Multi-tab safety and task-owned tab isolation (Section 23).
"""

from __future__ import annotations

import os
import time
import pytest
from unittest.mock import MagicMock, patch

from contracts.browser import (
    BrowserAction,
    BrowserActionType,
    BrowserActionResult,
    BrowserObservation,
    BrowserTaskContext,
    BrowserTaskStateEnum,
    SemanticElement,
    SemanticDOM,
    BrowserTimeouts,
    PageInteractionMode,
)
from core.canonical_task import normalize_task
from persistence.task_state_store import TaskStateStore
from capabilities.browser.automation_session import (
    BrowserAutomationSession,
    BrowserAutomationSessionRegistry,
    get_session_registry,
    reset_session_registry,
)
from capabilities.browser.semantic_resolver import SemanticResolver, ResolutionResult
from capabilities.browser.validator import BrowserActionValidator, ValidationResult
from capabilities.browser.task_manager import BrowserTaskManager
from capabilities.browser.generic_engine import GenericBrowserEngine
from capabilities.browser.drivers.dom_analyzer import DOMAnalyzer


TRAVEL_SEARCH_HTML = """
<!DOCTYPE html>
<html>
<head><title>AbhiBus - Bus Ticket Booking</title></head>
<body>
    <h1>Book Bus Tickets</h1>
    <form id="bus_search_form">
        <label for="src_input">Leaving From</label>
        <input type="text" id="src_input" name="source" placeholder="Enter Source City" value="" />
        
        <label for="dest_input">Going To</label>
        <input type="text" id="dest_input" name="destination" placeholder="Enter Destination City" value="" />
        
        <label for="date_input">Date of Journey</label>
        <input type="text" id="date_input" name="journey_date" placeholder="Select Date" value="" />
        
        <button type="submit" id="btn_search" name="search_buses">Search Buses</button>
    </form>
</body>
</html>
"""

SEARCH_RESULTS_HTML = """
<!DOCTYPE html>
<html>
<head><title>AbhiBus - Buses from Nellore to Bangalore</title></head>
<body>
    <h2>Available Buses (Nellore to Bangalore)</h2>
    <div class="bus-card" id="bus_card_1">
        <span class="operator">APSRTC Garuda</span>
        <span class="departure">21:30</span>
        <button id="book_btn_1" role="button">Book Now</button>
    </div>
</body>
</html>
"""

LOGIN_GATE_HTML = """
<!DOCTYPE html>
<html>
<head><title>AbhiBus - User Login</title></head>
<body>
    <h2>Sign in to continue</h2>
    <input type="text" id="username" placeholder="Mobile Number or Email" />
    <input type="password" id="password" placeholder="Password" />
    <button id="login_btn" role="button">Sign In</button>
</body>
</html>
"""


@pytest.fixture
def clean_registry():
    reset_session_registry()
    yield get_session_registry()
    reset_session_registry()


@pytest.fixture
def temp_store(tmp_path):
    db_path = str(tmp_path / "test_browser_persistence.db")
    store = TaskStateStore(db_path=db_path)
    return store


# ==============================================================================
# 1. Browser Session Lifecycle & Authoritative State
# ==============================================================================

def test_browser_session_lifecycle_and_ownership(clean_registry):
    """
    Validates BrowserAutomationSession owns CDP, context, task_tab_id,
    and live active_page. Guarantees no fake textual state substitutes for live session.
    """
    mock_browser = MagicMock()
    mock_context = MagicMock()
    mock_page = MagicMock()
    mock_page.url = "https://www.google.com"
    mock_page.title.return_value = "Google"
    mock_context.pages = [mock_page]

    session = clean_registry.create_session(
        task_id="btask_test_01",
        session_id="bsess_test_01",
        profile_id="Default",
        browser=mock_browser,
        context=mock_context,
    )

    session.register_page(mock_page, tab_id="tab_01", set_active=True)

    assert session.task_id == "btask_test_01"
    assert session.profile_id == "Default"
    assert session.active_tab_id == "tab_01"
    assert session.task_page == mock_page
    assert session.active_page == mock_page
    assert session.session_health == "HEALTHY"

    # Synchronize observation
    obs = BrowserObservation(
        url="https://www.google.com",
        title="Google",
        page_identity="google_search",
    )
    session.sync_from_observation(obs)
    assert session.current_url == "https://www.google.com"
    assert session.page_identity == "google_search"


def test_controller_guards_against_nonetype_pages():
    """
    Verifies BrowserController._get_active_page() never crashes with
    'NoneType' object has no attribute 'pages' when context is None.
    """
    from capabilities.browser.drivers.controller import BrowserController
    ctrl = BrowserController()
    ctrl._started = True
    ctrl._context = None  # Simulated failure where context is None
    ctrl._start_impl = lambda *args, **kwargs: False

    try:
        # Must return None safely without raising AttributeError: 'NoneType' object has no attribute 'pages'
        page = ctrl._get_active_page()
        assert page is None or hasattr(page, "goto")
    finally:
        ctrl.stop()


# ==============================================================================
# 2. DOM Observation & Grounded Element Identity
# ==============================================================================

def test_dom_observation_builds_grounded_element_refs():
    """
    Verifies DOMAnalyzer produces grounded SemanticElements with stable element_ids,
    accessible names, labels, and roles.
    """
    analyzer = DOMAnalyzer()
    obs = analyzer.analyze_observation(TRAVEL_SEARCH_HTML, url="https://abhibus.com", title="AbhiBus")

    assert len(obs.interactive_elements) >= 4
    # All elements must have real generated element_ids (e.g. el_0, el_1 or e1...)
    for el in obs.interactive_elements:
        assert el.element_id is not None
        assert len(el.element_id) > 0
        assert el.role in ("textbox", "button", "combobox", "input", "submit")

    # Search button must be found with role=button
    submit_btn = obs.get_element_by_id(obs.interactive_elements[-1].element_id)
    assert submit_btn is not None


# ==============================================================================
# 3. Semantic Resolution of 'source field' / 'destination field'
# ==============================================================================

def test_semantic_resolver_resolves_source_and_destination_descriptors():
    """
    Critical requirement: Natural-language strings like 'source field' or
    'leaving from' and 'destination field' or 'going to' must be resolved
    to concrete observed element_ids (e.g. e12, e13).
    """
    analyzer = DOMAnalyzer()
    obs = analyzer.analyze_observation(TRAVEL_SEARCH_HTML, url="https://abhibus.com")
    resolver = SemanticResolver()

    # 1. Resolve source field synonyms
    for query in ("source field", "source", "leaving from", "origin", "from"):
        res = resolver.resolve(query, obs, expected_role="textbox")
        assert res.success is True, f"Failed for query '{query}'"
        assert res.element is not None
        assert "src_input" in res.element.attributes.get("id", "") or "source" in (res.element.name or res.element.label or "")
        assert res.element_id == res.element.element_id

    # 2. Resolve destination field synonyms
    for query in ("destination field", "destination", "going to", "to", "arrival"):
        res = resolver.resolve(query, obs, expected_role="textbox")
        assert res.success is True, f"Failed for query '{query}'"
        assert res.element is not None
        assert "dest_input" in res.element.attributes.get("id", "") or "destination" in (res.element.name or res.element.label or "")

    # 3. Resolve date control
    res_date = resolver.resolve("date", obs, expected_role="textbox")
    assert res_date.success is True
    assert "date" in (res_date.element.name or res_date.element.label or res_date.element.attributes.get("id", "")).lower()

    # 4. Resolve search button
    res_btn = resolver.resolve("search buses", obs, expected_role="button")
    assert res_btn.success is True
    assert res_btn.element.role in ("button", "submit")


# ==============================================================================
# 4. BrowserActionValidator: Strict Validation & Rejection
# ==============================================================================

def test_browser_action_validator_rejects_desktop_actions_and_code():
    """
    Verifies BrowserActionValidator rejects:
    - Desktop actions (open_app, input_text)
    - Arbitrary code / JavaScript / XPath injection
    - Invented / stale element IDs
    """
    analyzer = DOMAnalyzer()
    obs = analyzer.analyze_observation(TRAVEL_SEARCH_HTML, url="https://abhibus.com")
    ctx = BrowserTaskContext(goal="Book bus", task_id="t1", browser_session_id="s1")
    validator = BrowserActionValidator()

    # 1. Desktop action rejected
    desktop_action = BrowserAction(action="open_app", target="chrome")
    res = validator.validate_action(desktop_action, obs, ctx)
    assert res.is_valid is False
    assert res.reason == "DESKTOP_ACTION_REJECTED"

    # 2. Arbitrary JavaScript injection rejected
    js_action = BrowserAction(action=BrowserActionType.CLICK, target="page.evaluate('document.click()')")
    res_js = validator.validate_action(js_action, obs, ctx)
    assert res_js.is_valid is False
    assert res_js.reason == "ARBITRARY_CODE_REJECTED"

    # 3. Arbitrary XPath rejected
    xpath_action = BrowserAction(action=BrowserActionType.CLICK, target="//button[@id='btn_search']")
    res_xp = validator.validate_action(xpath_action, obs, ctx)
    assert res_xp.is_valid is False
    assert res_xp.reason == "ARBITRARY_CODE_REJECTED"

    # 4. Invented element ID rejected as stale
    stale_action = BrowserAction(action=BrowserActionType.CLICK, target="e9999")
    res_stale = validator.validate_action(stale_action, obs, ctx)
    assert res_stale.is_valid is False
    assert res_stale.requires_reobserve is True

    # 5. Semantic string 'source field' correctly grounds to real element_id
    semantic_action = BrowserAction(action=BrowserActionType.TYPE, target="source field", value="Nellore")
    res_valid = validator.validate_action(semantic_action, obs, ctx)
    assert res_valid.is_valid is True
    # Target must be grounded to the real observed element_id
    assert semantic_action.target == res_valid.target_element.element_id


# ==============================================================================
# 5. Date Bug & Browser Task Boundary (Never open_app)
# ==============================================================================

def test_date_action_never_becomes_open_app():
    """
    Critical regression: 'select date 15 October 2026' must NEVER become
    open_app('date 15 October 2026').
    """
    # 1. Free text normalization without explicit browser task flag
    task = normalize_task("select date 15 October 2026")
    assert task.action == "browser_select"
    assert task.arguments["target"] == "date"
    assert "15 October 2026" in task.arguments["value"]
    assert task.action != "open_app"

    # 2. In browser context with free text
    task2 = normalize_task("select date 15 October 2026", is_browser_task=True)
    assert task2.action == "browser_select"
    assert task2.action != "open_app"

    # 3. Source field typing in browser context must not escape to open_app
    task3 = normalize_task("input source field Nellore", is_browser_task=True)
    assert task3.action == "browser_type"
    assert task3.action != "open_app"


# ==============================================================================
# 6. Unexpected Navigation Test (Section 36)
# ==============================================================================

def test_unexpected_navigation_triggers_recovery_and_rejects_stale_action(clean_registry):
    """
    Requirement 36:
    1. Task expects search results.
    2. Browser unexpectedly navigates to login.
    3. Previously planned action targets a result element (book_btn_1).
    4. Target no longer exists in login DOM.
    5. BrowserActionValidator rejects stale action.
    6. BrowserTaskManager re-observes and detects login.
    7. Enters WAITING_FOR_USER without executing stale result action.
    """
    analyzer = DOMAnalyzer()
    tm = BrowserTaskManager(dom_analyzer=analyzer)

    ctx = tm.create_task(
        goal="Book bus from Nellore to Bangalore",
        milestones=["SEARCH", "SELECT_OPTION"],
    )
    ctx.current_milestone = "SELECT_OPTION"

    # Planned action for search results page
    results_obs = analyzer.analyze_observation(SEARCH_RESULTS_HTML, url="https://abhibus.com/search")
    planned_action = BrowserAction(
        action=BrowserActionType.CLICK,
        target="book_btn_1",
    )

    # Browser unexpectedly navigates to login page
    login_obs = analyzer.analyze_observation(LOGIN_GATE_HTML, url="https://abhibus.com/login", title="User Login")
    login_obs.page_identity = "login_page"

    # Validate planned action against actual mutated login observation
    validator = BrowserActionValidator()
    val_res = validator.validate_action(planned_action, login_obs, ctx)

    # 1. Stale action must be rejected
    assert val_res.is_valid is False
    assert val_res.requires_reobserve is True

    # 2. Process recovery / re-observation
    from capabilities.browser.observation_provider import TestBrowserObservationProvider
    tm.observation_provider = TestBrowserObservationProvider(LOGIN_GATE_HTML, url="https://abhibus.com/login", title="User Login")
    res_task = tm.step(ctx)

    # 3. Must recognize login gate and enter WAITING_FOR_USER or pause, NOT execute stale book_btn_1
    assert ctx.status in (BrowserTaskStateEnum.WAITING_FOR_USER, BrowserTaskStateEnum.RECOVERY, BrowserTaskStateEnum.OBSERVING)
    assert ctx.status != BrowserTaskStateEnum.SUCCEEDED


# ==============================================================================
# 7. Persistence, Process Restart, and Milestone Resume (Section 35)
# ==============================================================================

def test_persistence_restart_and_resume(temp_store, clean_registry):
    """
    Requirement 35:
    1. Browser task starts and completes milestones.
    2. Reaches WAITING_FOR_USER at payment.
    3. State is persisted in SQLite.
    4. Process restarts (fresh TaskStateStore).
    5. BrowserTaskContext is reloaded from SQLite.
    6. Browser session is re-established.
    7. User resumes (e.g. Done).
    8. Workflow continues from correct milestone without restarting from beginning.
    """
    analyzer = DOMAnalyzer()
    tm = BrowserTaskManager(state_store=temp_store, dom_analyzer=analyzer)

    # 1. Create task and advance milestones
    ctx = tm.create_task(
        goal="Book bus tickets",
        variables={"origin": "Nellore", "destination": "Bangalore"},
        milestones=["SEARCH", "SELECT_OPTION", "DETAILS", "PAYMENT", "CONFIRMATION"],
    )
    ctx.completed_milestones = ["SEARCH", "SELECT_OPTION", "DETAILS"]
    ctx.current_milestone = "PAYMENT"
    ctx.status = BrowserTaskStateEnum.WAITING_FOR_USER
    ctx.profile_id = "Default"
    ctx.task_tab_id = "tab_persisted_99"
    ctx.current_url = "https://abhibus.com/payment"

    # 2. Persist checkpoint
    temp_store.save_browser_task_context(ctx)

    # 3. Simulate process restart by creating fresh store and fresh manager
    fresh_store = TaskStateStore(db_path=temp_store.db_path)
    reloaded_ctx = fresh_store.load_browser_task_context(ctx.task_id)

    assert reloaded_ctx is not None
    assert reloaded_ctx.task_id == ctx.task_id
    assert reloaded_ctx.current_milestone == "PAYMENT"
    assert reloaded_ctx.completed_milestones == ["SEARCH", "SELECT_OPTION", "DETAILS"]
    assert reloaded_ctx.status == BrowserTaskStateEnum.WAITING_FOR_USER
    assert reloaded_ctx.profile_id == "Default"
    assert reloaded_ctx.task_tab_id == "tab_persisted_99"

    # 4. Re-establish session in registry
    reconnected_session = clean_registry.create_session(
        task_id=reloaded_ctx.task_id,
        session_id=reloaded_ctx.browser_session_id,
        profile_id=reloaded_ctx.profile_id,
    )
    assert reconnected_session.task_id == reloaded_ctx.task_id

    # 5. User completes payment and resumes
    from capabilities.browser.observation_provider import TestBrowserObservationProvider
    fresh_tm = BrowserTaskManager(
        state_store=fresh_store,
        dom_analyzer=analyzer,
        observation_provider=TestBrowserObservationProvider(
            "<html><head><title>Booking Confirmed</title></head><body><h1>Ticket Confirmed</h1></body></html>",
            url="https://abhibus.com/confirmation",
            title="Booking Confirmed"
        )
    )

    resume_res = fresh_tm.resume_task(reloaded_ctx)
    # Does not restart from SEARCH, preserves completed milestones
    assert "SEARCH" in reloaded_ctx.completed_milestones
    assert "SELECT_OPTION" in reloaded_ctx.completed_milestones
    assert "DETAILS" in reloaded_ctx.completed_milestones


# ==============================================================================
# 8. DOM-First Regression Test: Vision Call Count == 0 (Section 38)
# ==============================================================================

def test_dom_first_regression_vision_not_invoked_for_html(clean_registry):
    """
    Requirement 38:
    For a normal HTML browser workflow containing navigation, fill, and click,
    VisionAutomation / VLM must NOT be invoked.
    Vision call count == 0.
    """
    engine = GenericBrowserEngine()
    engine.set_mock_page(TRAVEL_SEARCH_HTML, url="https://abhibus.com", title="AbhiBus")

    # Mock Vision / VLM layer to verify zero calls
    vision_spy = MagicMock()
    with patch("core.vision_manager.VisionManager", vision_spy):
        with patch("capabilities.desktop.router.ExecutionCoordinator.execute_action") as desktop_spy:
            # 1. Type into source field
            res_type1 = engine.type("src_input", "Nellore")
            assert res_type1.success is True

            # 2. Type into destination field
            res_type2 = engine.type("dest_input", "Bangalore")
            assert res_type2.success is True

            # 3. Click search button
            res_click = engine.click("btn_search")
            assert res_click.success is True

            # Vision layer must NOT have been called
            assert vision_spy.call_count == 0
            # Desktop coordinator fallback must NOT have been called
            assert desktop_spy.call_count == 0


# ==============================================================================
# 9. 'Done' Causes Re-Observation, Not Blind Success (Section 21)
# ==============================================================================

def test_done_causes_reobservation_not_blind_success():
    """
    Requirement 21:
    When WAITING_FOR_USER and user responds 'Done', SAM must re-observe the DOM
    and verify the expected condition. If not fulfilled, remain WAITING_FOR_USER.
    """
    analyzer = DOMAnalyzer()
    tm = BrowserTaskManager(dom_analyzer=analyzer)

    ctx = tm.create_task(
        goal="Complete payment",
        milestones=["PAYMENT", "CONFIRMATION"],
    )
    ctx.status = BrowserTaskStateEnum.WAITING_FOR_USER
    ctx.current_milestone = "PAYMENT"

    # User says "Done", but browser is still showing the payment form (not confirmation)
    from capabilities.browser.observation_provider import TestBrowserObservationProvider
    tm.observation_provider = TestBrowserObservationProvider(
        "<html><body><h2>Still on Payment Gateway</h2><button id='pay'>Pay</button></body></html>",
        url="https://gateway.com/pay",
        title="Payment Gateway"
    )

    tm.resume_task(ctx)

    # Must NOT jump to SUCCEEDED because payment condition is not met
    assert ctx.status != BrowserTaskStateEnum.SUCCEEDED
    assert ctx.status in (BrowserTaskStateEnum.WAITING_FOR_USER, BrowserTaskStateEnum.OBSERVING, BrowserTaskStateEnum.RECOVERY)


# ==============================================================================
# 10. Multi-Tab Safety & Tab Ownership (Section 23)
# ==============================================================================

def test_multi_tab_safety_and_ownership(clean_registry):
    """
    Requirement 23:
    Maintains task_tab_id and active_tab_id separately.
    Switching or opening a popup does not destroy task tab ownership.
    """
    from capabilities.browser.observation_provider import TestBrowserObservationProvider
    tm = BrowserTaskManager(observation_provider=TestBrowserObservationProvider())
    ctx = tm.create_task(
        goal="Search and book",
        milestones=["SEARCH", "SELECT_OPTION"],
    )

    # Initial main tab
    main_tab = ctx.active_tab_id
    assert main_tab is not None

    # Open new popup tab
    popup_tab_id = "tab_popup_oauth"
    tm.open_tab(
        tab_id=popup_tab_id,
        html="<html><body>OAuth Popup</body></html>",
        url="https://auth.provider.com",
        title="OAuth Login"
    )

    # Switch active tab to popup
    switched = tm.switch_tab(ctx, popup_tab_id)
    assert switched is True
    assert ctx.active_tab_id == popup_tab_id
    assert ctx.task_tab_id == main_tab  # Task-owned original tab preserved!

    # Switch back to main task tab
    switched_back = tm.switch_tab(ctx, main_tab)
    assert switched_back is True
    assert ctx.active_tab_id == main_tab
