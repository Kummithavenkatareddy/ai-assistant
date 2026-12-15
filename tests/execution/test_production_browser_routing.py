"""
Production Browser Routing & Anti-Bypass Integration Tests.
tests/execution/test_production_browser_routing.py

Mandatory Tests for Production Architecture Invariants:
1. test_production_browser_routing_bus_search:
   - Request: "Search buses on abhibus from Nellore to Bangalore on 10 October 2026"
   - Monkeypatch legacy search_buses / controller path to raise AssertionError("LEGACY SEARCH_BUSES PATH WAS INVOKED")
   - Submit through canonical production entry point
   - Verify BrowserGoal is created with date normalized strictly to "2026-10-10"
   - Verify BrowserTaskManager receives the goal
   - Verify observation loop starts and at least one observation occurs
   - Verify at least one decision occurs
   - Verify legacy path is NOT invoked
   - Verify success cannot occur without goal verification
   - Verify no fake result count is generated (e.g. 4 is never fabricated)

2. test_browser_microstep_bypass_rejected:
   - LLM / caller attempts to directly execute ungrounded browser microsteps
     like {"action": "click", "target": "search button"}
   - Production architecture rejects direct microstep execution
   - Rejects stale/invented element IDs
   - Enforces element grounding through active observation
"""

import pytest
from unittest.mock import patch, MagicMock

from contracts.browser import (
    BrowserGoal,
    BrowserObservation,
    BrowserAction,
    BrowserActionType,
    BrowserTaskResult,
    BrowserTaskStateEnum,
    SemanticDOM,
    SemanticElement,
)
from capabilities.browser.task_manager import BrowserTaskManager, get_browser_task_manager
from capabilities.browser.observation_provider import (
    RealBrowserObservationProvider,
    TestBrowserObservationProvider,
)
from capabilities.browser.tools import (
    BrowserBusSearchTool,
    BrowserClickTool,
    BrowserTypeTool,
)
from capabilities.browser.drivers.automation_controller import BrowserAutomationController
from core.canonical_task import (
    parse_and_normalize_date,
    extract_and_normalize_date_from_text,
    CanonicalTask,
    normalize_task,
)
from orchestration.orchestrator import get_orchestrator


class LegacyPathInvokedError(AssertionError):
    """Raised when legacy executable shortcut is mistakenly invoked."""
    pass


def _legacy_trap(*args, **kwargs):
    raise LegacyPathInvokedError("LEGACY SEARCH_BUSES PATH WAS INVOKED")


def test_date_normalization_invariants():
    """Verify canonical date normalization across all requested variants."""
    variants = [
        "10 October 2026",
        "October 10, 2026",
        "10/10/2026",
        "10-10-2026",
    ]
    for text in variants:
        norm = parse_and_normalize_date(text) or extract_and_normalize_date_from_text(text)
        assert norm == "2026-10-10", f"Failed to normalize '{text}': got '{norm}'"

    # From full natural language sentence
    sentence = "Search buses on abhibus from Nellore to Bangalore on 10 October 2026"
    extracted = extract_and_normalize_date_from_text(sentence)
    assert extracted == "2026-10-10"


def test_production_browser_routing_bus_search():
    """
    Primary Production Routing Test (Requirement 15).
    Submits 'Search buses on abhibus from Nellore to Bangalore on 10 October 2026'.
    Proves:
    1. BrowserGoal created with date="2026-10-10"
    2. BrowserTaskManager.execute_goal receives it
    3. Observation loop executes (at least 1 observation, at least 1 decision)
    4. Legacy search_buses shortcut is NOT invoked (trap monkeypatch)
    5. No fabricated count of 4; result reflects actual browser evidence
    6. Goal verification required for success
    """
    btm = get_browser_task_manager()

    mock_bus_html = """
    <html>
      <head><title>AbhiBus - Nellore to Bangalore</title></head>
      <body>
        <div class="search-summary">Nellore to Bangalore on 10 Oct 2026</div>
        <div class="results-container" id="results_container">
          <div class="bus-card" id="card_1">
            <span class="operator">Kaveri Travels</span>
            <span class="departure">21:00</span>
            <span class="arrival">05:00</span>
            <span class="fare">₹850</span>
          </div>
          <div class="bus-card" id="card_2">
            <span class="operator">VRL Travels</span>
            <span class="departure">22:30</span>
            <span class="arrival">06:00</span>
            <span class="fare">₹900</span>
          </div>
        </div>
      </body>
    </html>
    """
    from capabilities.browser.observation_provider import TestBrowserObservationProvider, RealBrowserObservationProvider
    btm.observation_provider = TestBrowserObservationProvider(
        mock_bus_html,
        url="https://www.abhibus.com/bus_search/Nellore/Bangalore/2026-10-10",
        title="AbhiBus Search Results",
    )

    received_goals = []
    original_execute_goal = btm.execute_goal

    def tracked_execute_goal(goal, *args, **kwargs):
        received_goals.append(goal)
        return original_execute_goal(goal, *args, **kwargs)

    # Monkeypatch legacy executable paths to raise if invoked
    with patch.object(BrowserAutomationController, "search", side_effect=_legacy_trap), \
         patch.object(BrowserAutomationController, "open_url", side_effect=_legacy_trap), \
         patch.object(btm, "execute_goal", side_effect=tracked_execute_goal):

        cmd = "Search buses on abhibus from Nellore to Bangalore on 10 October 2026"
        orch = get_orchestrator()
        graph = orch.plan_task_graph(cmd)
        planned_tasks = list(graph.get_all_tasks()) if hasattr(graph, "get_all_tasks") else list(graph.tasks)

        assert len(planned_tasks) >= 1
        bus_tasks = [
            t for t in planned_tasks
            if "bus" in str(getattr(t, "tool_name", "") or getattr(t, "operation", "")).lower()
            or "bus" in str(getattr(t, "goal", "")).lower()
        ]
        assert len(bus_tasks) >= 1

        # Check planned node date is normalized (either structured args or normalized goal)
        target_task = bus_tasks[0]
        args = getattr(target_task, "tool_arguments", None) or getattr(target_task, "inputs", None) or {}
        if "date" in args:
            assert args["date"] == "2026-10-10"

        # Execute task graph
        res = orch.execute_task_graph(graph, timeout=35.0)

    # Invariants verification
    # 1. Goal was received by BrowserTaskManager
    assert len(received_goals) >= 1
    goal = received_goals[0]
    assert isinstance(goal, BrowserGoal)
    assert goal.platform == "abhibus"
    assert goal.origin == "Nellore"
    assert goal.destination == "Bangalore"
    assert goal.date == "2026-10-10"

    # 2. Check context and loop executed
    active_ctx = btm._active_task_context
    assert active_ctx is not None
    assert active_ctx.attempt_count >= 1
    assert active_ctx.last_observation is not None
    assert active_ctx.last_observation.observation_id.startswith("obs_")

    # 3. Legacy trap was not triggered (test completed without LegacyPathInvokedError)
    # 4. Result counts are grounded in extracted DOM records, never hardcoded 4
    assert res["status"] == "COMPLETED"
    bus_artifacts = [a for a in res["artifacts"] if a.get("artifact_type") == "structured_bus_results"]
    assert len(bus_artifacts) >= 1
    artifact_data = bus_artifacts[0].get("data", {})
    buses = artifact_data.get("buses", [])
    # In mock DOM there are 2 buses, so count must be 2, NEVER fabricated 4
    assert len(buses) == 2
    assert (
        "found 2 matching bus services" in res["response_text"].lower()
        or "found 2 matching services" in res["response_text"].lower()
    )
    assert "found 4" not in res["response_text"].lower()

    btm.observation_provider = RealBrowserObservationProvider()


def test_browser_microstep_bypass_rejected():
    """
    Microstep Bypass Test (Requirement 16).
    Proves:
    1. Generic click / type attempts without an active BrowserTaskManager observation fail.
    2. Ungrounded targets not present in active observation are rejected.
    3. Model cannot invent element IDs or use stale IDs from previous observations.
    """
    from capabilities.browser.observation_provider import TestBrowserObservationProvider, RealBrowserObservationProvider
    btm = get_browser_task_manager()
    btm.observation_provider = RealBrowserObservationProvider()
    btm.reset_active_state()

    click_tool = BrowserClickTool()
    type_tool = BrowserTypeTool()

    # 1. Direct call outside active observation loop -> BLOCKED
    res_click = click_tool.execute({"target": "search button"})
    assert res_click.success is False
    assert res_click.error_type == "ELEMENT_NOT_FOUND"
    assert "no active observation" in res_click.message or "blocked" in res_click.message.lower()

    res_type = type_tool.execute({"target": "destination field", "text": "Bangalore"})
    assert res_type.success is False
    assert res_type.error_type == "ELEMENT_NOT_FOUND"

    # 2. Active observation exists, but target is NOT present in it -> BLOCKED
    mock_html = """
    <html>
      <body>
        <input id="origin" name="origin" placeholder="Source City" />
        <button id="submit_btn">Search</button>
      </body>
    </html>
    """
    task_ctx = btm.create_task("Test ungrounded action")
    btm.observation_provider = TestBrowserObservationProvider(mock_html, url="https://example.com", title="Test")
    # Run one step so active observation is populated with obs_1
    btm.step(task_ctx)

    active_obs = btm.get_active_observation()
    assert active_obs is not None
    assert active_obs.observation_id == "obs_1"

    # Attempt action on invented element
    res_invented = click_tool.execute({"target": "obs_1_nonexistent_field"})
    assert res_invented.success is False
    assert res_invented.error_type == "ELEMENT_NOT_FOUND"

    # Attempt action with stale element ID from previous observation (e.g. obs_0)
    from capabilities.browser.validator import BrowserActionValidator
    validator = BrowserActionValidator()
    stale_action = BrowserAction(
        action=BrowserActionType.CLICK,
        target="obs_0_e1",
    )
    val_res = validator.validate_action(stale_action, active_obs, task_ctx)
    assert val_res.is_valid is False
    assert val_res.reason == "DOM_CHANGED_STALE_ELEMENT"

    btm.observation_provider = RealBrowserObservationProvider()


def test_final_success_requires_goal_verified():
    """
    Enforce that outer orchestration cannot claim success if goal_verified is False.
    """
    tool = BrowserBusSearchTool()
    fail_res = BrowserTaskResult(
        summary="Search attempted but page could not be verified",
        data={"buses": []},
        verified=False,
        error="VerificationFailed",
    )

    with patch.object(BrowserTaskManager, "execute_goal", return_value=fail_res):
        res = tool.execute({"origin": "Nellore", "destination": "Bangalore", "date": "2026-10-10"})

    assert res.success is False
    assert res.verified is False
    assert res.verification_status != "VERIFIED"


def test_navigation_task_reaches_initial_observation_without_attribute_error():
    """
    Regression Test:
    Ensures that BrowserTaskManager._observe_current_page exists, is authoritative,
    and a navigation task (e.g. browser.open -> https://www.google.com) reaches
    the initial OBSERVE stage without raising AttributeError.
    """
    from capabilities.browser.tools import BrowserOpenTool
    from contracts.browser import BrowserGoal

    from capabilities.browser.observation_provider import TestBrowserObservationProvider, RealBrowserObservationProvider
    btm = get_browser_task_manager()
    btm.observation_provider = RealBrowserObservationProvider()

    # 1. Invariant: _observe_current_page and observe are first-class methods
    assert hasattr(btm, "_observe_current_page")
    assert callable(btm._observe_current_page)
    assert hasattr(btm, "observe")
    assert callable(btm.observe)

    # 2. Setup mock Google homepage substrate
    google_html = """
    <html>
      <head><title>Google</title></head>
      <body>
        <input name="q" title="Search" id="search_input" />
        <button id="btn_search">Google Search</button>
      </body>
    </html>
    """
    btm.observation_provider = TestBrowserObservationProvider(google_html, url="https://www.google.com", title="Google")

    # 3. Direct _observe_current_page invocation must succeed
    obs_direct = btm._observe_current_page()
    assert obs_direct is not None
    assert obs_direct.observation_id.startswith("obs_")
    assert any(el.element_id.startswith("obs_") for el in obs_direct.interactive_elements)

    # 4. Full BrowserOpenTool navigation through BrowserTaskManager
    tool = BrowserOpenTool()
    res = tool.execute({"url": "https://www.google.com"})

    # Must NOT fail with AttributeError: '_observe_current_page'
    assert res.success is True
    assert "exception" not in (res.message or "").lower()

    # Verify active observation reached and grounded
    active_obs = btm.get_active_observation()
    assert active_obs is not None
    assert active_obs.url == "https://www.google.com"
    assert active_obs.title == "Google"
    assert len(active_obs.interactive_elements) >= 1

    btm.observation_provider = RealBrowserObservationProvider()


def test_cdp_attachment_existing_chrome_with_cdp():
    """Existing Chrome with CDP exposes endpoint -> attaches successfully to Playwright."""
    from capabilities.browser.drivers.controller import BrowserController
    from capabilities.browser.automation_session import get_session_registry
    
    btm = get_browser_task_manager()
    btm.observation_provider = RealBrowserObservationProvider()

    mock_page = MagicMock()
    mock_page.url = "https://www.google.com"
    mock_page.title.return_value = "Google"
    mock_page.content.return_value = "<html><head><title>Google</title></head><body><input id='q'/></body></html>"

    mock_controller = MagicMock()
    mock_controller._started = True
    mock_controller._browser = MagicMock()
    mock_controller._context = MagicMock()
    mock_controller._context.pages = [mock_page]
    mock_controller._get_active_page.return_value = mock_page

    def _mock_run(fn, *args, **kwargs):
        if callable(fn):
            res = fn(*args, **kwargs)
            return res if res is not None else mock_page
        return mock_page

    mock_controller.run_on_thread.side_effect = _mock_run

    with patch("capabilities.browser.drivers.chrome_cdp_manager._probe_cdp", return_value=[{"type": "page", "url": "https://www.google.com"}]), \
         patch("capabilities.browser.drivers.controller.BrowserController.get", return_value=mock_controller), \
         patch.object(btm, "_observe_current_page", return_value=MagicMock(observation_id="obs_1", url="https://www.google.com", title="Google", interactive_elements=[], semantic_dom=MagicMock(), page_type="search", fingerprint="fp1", page_identity="google")):

        goal = BrowserGoal(goal_type="navigate", url="https://www.google.com")
        res = btm.execute_goal(goal, max_steps=1)

        # Successfully attached without failing with NoUsableCDPSession
        assert res.error != "NoUsableCDPSession"

    btm.observation_provider = RealBrowserObservationProvider()


def test_cdp_failure_existing_chrome_without_cdp_fails_explicitly():
    """Existing Chrome running without remote debugging -> explicit NoUsableCDPSession and no silent second Chrome launch."""
    btm = get_browser_task_manager()
    btm.observation_provider = RealBrowserObservationProvider()

    with patch("capabilities.browser.drivers.chrome_cdp_manager._probe_cdp", return_value=None), \
         patch("capabilities.browser.drivers.chrome_cdp_manager._is_chrome_running", return_value=True), \
         patch("capabilities.browser.drivers.chrome_cdp_manager._launch_chrome_with_cdp") as mock_launch:

        goal = BrowserGoal(
            goal_type="search",
            query="Salaar IMDB rating",
            platform="google",
            variables={"attachment_policy": "ATTACH_EXISTING_ONLY"},
        )
        res = btm.execute_goal(goal, max_steps=2)

        # Fails explicitly with NoUsableCDPSession
        assert res.verified is False
        assert res.error == "NoUsableCDPSession"
        # Guard: Must NOT silently launch a second Chrome!
        mock_launch.assert_not_called()


def test_no_silent_second_chrome_launch():
    """Explicitly verify that when Chrome is already running without CDP, _launch_chrome_with_cdp is never called."""
    from capabilities.browser.drivers.chrome_cdp_manager import _probe_cdp, _is_chrome_running, _launch_chrome_with_cdp

    with patch("capabilities.browser.drivers.chrome_cdp_manager._probe_cdp", return_value=None), \
         patch("capabilities.browser.drivers.chrome_cdp_manager._is_chrome_running", return_value=True), \
         patch("capabilities.browser.drivers.chrome_cdp_manager._launch_chrome_with_cdp") as mock_launch:

        btm = get_browser_task_manager()
        btm.observation_provider = RealBrowserObservationProvider()

        goal = BrowserGoal(
            goal_type="navigate",
            url="https://www.google.com",
            variables={"url": "https://www.google.com", "attachment_policy": "ATTACH_EXISTING_ONLY"},
        )
        res = btm.execute_goal(goal, max_steps=1)

        assert res.error == "NoUsableCDPSession"
        assert mock_launch.call_count == 0


def test_browser_task_manager_does_not_begin_execution_before_usable_cdp_session():
    """BrowserTaskManager must not begin OBSERVE loop before a usable CDP session exists."""
    btm = get_browser_task_manager()
    btm.observation_provider = RealBrowserObservationProvider()

    with patch("capabilities.browser.drivers.chrome_cdp_manager._probe_cdp", return_value=None), \
         patch("capabilities.browser.drivers.chrome_cdp_manager._is_chrome_running", return_value=True), \
         patch.object(btm, "observe") as mock_observe, \
         patch.object(btm.decision_engine, "decide") as mock_decide:

        goal = BrowserGoal(
            goal_type="search",
            query="Salaar IMDB rating",
            platform="google",
            variables={"attachment_policy": "ATTACH_EXISTING_ONLY"},
        )
        res = btm.execute_goal(goal, max_steps=5)

        assert res.error == "NoUsableCDPSession"
        assert res.steps_executed == 0
        # Neither observe nor decide should have been called
        mock_observe.assert_not_called()
        mock_decide.assert_not_called()


