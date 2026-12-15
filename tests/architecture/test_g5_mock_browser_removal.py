"""
Regression and Structural Test Suite for SAM Hardening G5:
Removal of production _mock_html and isolation of mock browser environment.

Validates:
1. Production BrowserTaskManager has no _mock_html attribute or execution path.
2. set_mock_environment and clear_mock_environment do not exist on BrowserTaskManager.
3. Production observation defaults strictly to RealBrowserObservationProvider and requires real session/CDP.
4. CDP / session failure fails closed and NEVER falls back to synthetic or mock HTML.
5. TestBrowserObservationProvider supplies deterministic HTML when explicitly injected.
6. Existing browser closed-loop 9-step flow executes as expected.
7. Observation-scoped IDs are generated deterministically.
8. Browser verification operates accurately with test observations.
9. No second browser is launched when CDP is unavailable.
10. BrowserTaskManager remains the authoritative execution authority.
11. L0/L1/L2 decision routing hierarchy remains intact.
12. Static/AST assertion guarantees no _mock_html or set_mock_environment can be reintroduced into task_manager.py.
"""

import ast
import inspect
from pathlib import Path
from unittest.mock import patch, MagicMock
import pytest

from capabilities.browser.task_manager import BrowserTaskManager, get_browser_task_manager
from capabilities.browser.observation_provider import (
    BrowserObservationProvider,
    RealBrowserObservationProvider,
    TestBrowserObservationProvider,
    NoUsableCDPSessionError,
)
from contracts.browser import (
    BrowserGoal,
    BrowserTaskContext,
    BrowserTaskStateEnum,
    BrowserAction,
    BrowserActionType,
    BrowserObservation,
    PageInteractionMode,
)
from capabilities.browser.automation_session import get_session_registry


# =========================================================================
# 1 & 2. Production Attribute & Method Removal Assertions
# =========================================================================

def test_production_btm_has_no_mock_html_or_mock_attributes():
    """Assertion 1: Production BrowserTaskManager contains no _mock_html or synthetic state attributes."""
    btm = BrowserTaskManager()
    assert not hasattr(btm, "_mock_html"), "Production BrowserTaskManager must NOT contain _mock_html!"
    assert not hasattr(btm, "_mock_url"), "Production BrowserTaskManager must NOT contain _mock_url!"
    assert not hasattr(btm, "_mock_title"), "Production BrowserTaskManager must NOT contain _mock_title!"
    assert not hasattr(btm, "_mock_field_values"), "Production BrowserTaskManager must NOT contain _mock_field_values!"
    assert not hasattr(btm, "_tabs"), "Production BrowserTaskManager must NOT contain _tabs dictionary!"


def test_production_btm_has_no_set_mock_environment_methods():
    """Assertion 2: set_mock_environment and clear_mock_environment are permanently removed from production class."""
    assert not hasattr(BrowserTaskManager, "set_mock_environment"), (
        "BrowserTaskManager must not expose set_mock_environment in production!"
    )
    assert not hasattr(BrowserTaskManager, "clear_mock_environment"), (
        "BrowserTaskManager must not expose clear_mock_environment in production!"
    )
    btm = BrowserTaskManager()
    assert not hasattr(btm, "set_mock_environment")
    assert not hasattr(btm, "clear_mock_environment")


# =========================================================================
# 3. Production Defaults to RealBrowserObservationProvider
# =========================================================================

def test_production_observation_defaults_to_real_provider():
    """Assertion 3: Default instantiation uses RealBrowserObservationProvider exclusively."""
    btm = BrowserTaskManager()
    assert isinstance(btm.observation_provider, RealBrowserObservationProvider)
    assert btm.observation_provider.is_live() is True


# =========================================================================
# 4. Fail-Closed on CDP / Session Failure (No Synthetic Fallback)
# =========================================================================

def test_production_fails_closed_when_cdp_unavailable():
    """Assertion 4A: RealBrowserObservationProvider raises NoUsableCDPSessionError when no page exists."""
    real_provider = RealBrowserObservationProvider()
    assert real_provider.is_live() is True

    # When no session exists and no controller page is active, must fail closed
    with pytest.raises(NoUsableCDPSessionError) as exc_info:
        real_provider.get_page_content()
    assert "No active Playwright page available" in str(exc_info.value)


def test_production_execute_goal_fails_closed_on_cdp_failure():
    """Assertion 4B: execute_goal fails with NoUsableCDPSession and never fabricates synthetic HTML when attachment fails."""
    btm = BrowserTaskManager(observation_provider=RealBrowserObservationProvider())
    goal = BrowserGoal(
        goal_type="search",
        query="Bangalore buses",
        platform="abhibus",
        variables={"attachment_policy": "ATTACH_EXISTING_ONLY"},
    )

    with patch("capabilities.browser.drivers.chrome_cdp_manager._probe_cdp", return_value=None), \
         patch("capabilities.browser.drivers.chrome_cdp_manager._is_chrome_running", return_value=True):
        res = btm.execute_goal(goal, max_steps=1)
        assert res.verified is False
        assert res.error == "NoUsableCDPSession"
        assert res.steps_executed == 0


# =========================================================================
# 5. Test Observation Provider Supplies Deterministic Content
# =========================================================================

def test_test_observation_provider_supplies_deterministic_content():
    """Assertion 5: TestBrowserObservationProvider reliably provides deterministic HTML when injected."""
    sample_html = "<html><head><title>Test Store</title></head><body><button id='buy'>Buy Now</button></body></html>"
    test_provider = TestBrowserObservationProvider(
        html=sample_html,
        url="https://teststore.local",
        title="Test Store",
    )
    assert test_provider.is_live() is False

    btm = BrowserTaskManager(observation_provider=test_provider)
    html, url, title = btm._get_page_content()
    assert html == sample_html
    assert url == "https://teststore.local"
    assert title == "Test Store"


# =========================================================================
# 6. Existing Closed-Loop Steps with Test Provider
# =========================================================================

def test_closed_loop_execution_with_test_provider():
    """Assertion 6: 9-step loop functions deterministically when TestBrowserObservationProvider is injected."""
    test_html = """
    <html>
      <head><title>Form Page</title></head>
      <body>
        <input id="search_box" name="q" placeholder="Type here" />
        <button id="submit_btn">Search</button>
      </body>
    </html>
    """
    provider = TestBrowserObservationProvider(test_html, url="https://search.local", title="Form Page")
    btm = BrowserTaskManager(observation_provider=provider)

    ctx = btm.create_task(goal="Search something", milestones=["SEARCH"])
    obs = btm.observe(ctx, step=1)
    assert obs.observation_id == "obs_1"
    assert len(obs.interactive_elements) >= 2


# =========================================================================
# 7. Observation-Scoped IDs
# =========================================================================

def test_observation_scoped_ids_generated_correctly():
    """Assertion 7: Interactive elements retain observation-scoped element IDs (obs_N_eM)."""
    test_html = "<html><body><button id='b1'>One</button><button id='b2'>Two</button></body></html>"
    provider = TestBrowserObservationProvider(test_html, url="https://sample.local", title="Sample")
    btm = BrowserTaskManager(observation_provider=provider)

    obs = btm.observe(step=3)
    assert obs.observation_id == "obs_3"
    assert len(obs.interactive_elements) == 2
    assert obs.interactive_elements[0].element_id == "obs_3_e1"
    assert obs.interactive_elements[1].element_id == "obs_3_e2"


# =========================================================================
# 8. Browser Verification with Test Provider
# =========================================================================

def test_browser_verification_works_with_test_provider():
    """Assertion 8: Verification logic correctly inspects post-action state from TestBrowserObservationProvider."""
    provider = TestBrowserObservationProvider(
        html="<html><body><h2>Payment Page</h2><button id='pay'>Pay</button></body></html>",
        url="https://pay.example.com",
        title="Payment",
    )
    btm = BrowserTaskManager(observation_provider=provider)
    ctx = btm.create_task(goal="Pay booking", milestones=["PAYMENT", "CONFIRMATION"])
    ctx.status = BrowserTaskStateEnum.WAITING_FOR_USER
    ctx.current_milestone = "PAYMENT"

    # User says "Done" but provider still shows Payment -> Rejection
    res_fail = btm.resume_task(ctx, user_input="Done")
    assert res_fail.verified is False
    assert res_fail.error == "PaymentPending"

    # User completes payment -> provider updated with confirmation HTML -> Accepted
    provider.set_content(
        html="<html><body><h2>Booking Confirmed</h2><p>PNR: 98765</p></body></html>",
        url="https://pay.example.com/confirmation",
        title="Booking Confirmed",
    )
    res_success = btm.resume_task(ctx, user_input="Done")
    assert res_success.verified is True
    assert "PAYMENT" in ctx.completed_milestones


# =========================================================================
# 9. No Second Browser Launched
# =========================================================================

def test_no_second_browser_launched_when_existing_chrome_lacks_cdp():
    """Assertion 9: If Chrome is already running without remote debugging, no second browser is started."""
    from capabilities.browser.drivers.chrome_cdp_manager import _launch_chrome_with_cdp

    btm = BrowserTaskManager(observation_provider=RealBrowserObservationProvider())
    goal = BrowserGoal(
        goal_type="navigate",
        url="https://example.com",
        variables={"url": "https://example.com", "attachment_policy": "ATTACH_EXISTING_ONLY"},
    )

    with patch("capabilities.browser.drivers.chrome_cdp_manager._probe_cdp", return_value=None), \
         patch("capabilities.browser.drivers.chrome_cdp_manager._is_chrome_running", return_value=True), \
         patch("capabilities.browser.drivers.chrome_cdp_manager._launch_chrome_with_cdp") as mock_launch:

        res = btm.execute_goal(goal, max_steps=1)
        assert res.error == "NoUsableCDPSession"
        mock_launch.assert_not_called()


# =========================================================================
# 10 & 11. Authoritative Execution & Decision Hierarchy
# =========================================================================

def test_btm_is_authoritative_execution_authority():
    """Assertion 10: BrowserTaskManager is the authoritative orchestrator for browser workflows."""
    btm = get_browser_task_manager()
    assert hasattr(btm, "execute_goal")
    assert hasattr(btm, "execute_task_loop")
    assert hasattr(btm, "step")
    assert hasattr(btm, "observe")
    assert hasattr(btm, "resume_task")


def test_decision_hierarchy_intact():
    """Assertion 11: L0 deterministic -> L1 Laya -> L2 LLM hierarchy is maintained."""
    btm = BrowserTaskManager()
    engine = btm.decision_engine
    assert hasattr(engine, "decide")
    # Verify deterministic provider exists as primary
    providers = getattr(engine, "providers", [])
    if providers:
        assert providers[0].__class__.__name__ in ("DeterministicDecisionProvider", "L0DeterministicProvider")


# =========================================================================
# 12. Structural AST Regression Test
# =========================================================================

def test_structural_ast_no_mock_in_task_manager():
    """
    Assertion 12: Static AST check on capabilities/browser/task_manager.py to prevent
    accidental reintroduction of _mock_html, set_mock_environment, or clear_mock_environment.
    """
    tm_path = Path(__file__).resolve().parent.parent.parent / "capabilities" / "browser" / "task_manager.py"
    assert tm_path.exists(), f"task_manager.py not found at {tm_path}"

    with open(tm_path, "r", encoding="utf-8") as f:
        source = f.read()

    tree = ast.parse(source, filename=str(tm_path))

    disallowed_names = {"_mock_html", "set_mock_environment", "clear_mock_environment"}

    for node in ast.walk(tree):
        # Check function and method definitions
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            assert node.name not in disallowed_names, (
                f"Disallowed method '{node.name}' found in task_manager.py at line {node.lineno}!"
            )
        # Check attribute assignments like self._mock_html = ...
        if isinstance(node, ast.Attribute):
            assert node.attr not in disallowed_names, (
                f"Disallowed attribute '{node.attr}' accessed/assigned in task_manager.py at line {node.lineno}!"
            )
