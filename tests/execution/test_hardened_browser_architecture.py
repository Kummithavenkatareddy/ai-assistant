"""
Hardened Generic Browser Automation Architecture Test Suite.
tests/execution/test_hardened_browser_architecture.py

Verifies:
1. Generic Navigation Contract (8-phase lifecycle for valid URL like bhibus.com)
2. Invalid and Blocked Destination Handling (404, CAPTCHA, unverified redirect)
3. Platform Discovery & Discovery Checkpoint Persistence
4. BrowserAutomationSession Explicit Page Ownership & Popup Detection
5. Multi-Tab Isolation (SAM operates Tab A without touching User Tab B)
6. DOM-First Execution without Foreground Stealing (no SetForegroundWindow, no PyAutoGUI)
7. Page Interaction Policy Transitions (AGENT_CONTROLLED <-> USER_REQUIRED)
8. User Interaction Test: "Done" is NEVER treated as proof without verification
9. Stale DOM Mutation Rejection and Re-observation Recovery
10. Browser Restart & Context Recovery from SQLite State Store
"""

from __future__ import annotations

import time
import pytest
from unittest.mock import MagicMock, patch

from contracts.browser import (
    BrowserAction,
    BrowserActionType,
    BrowserActionResult,
    BrowserObservation,
    BrowserDecision,
    BrowserCheckpoint,
    BrowserTaskContext,
    BrowserTaskStateEnum,
    PageInteractionMode,
    DestinationVerification,
    SemanticElement,
    SemanticDOM,
)
from core.task_state_store import TaskStateStore
from capabilities.browser.automation_session import (
    BrowserAutomationSession,
    BrowserAutomationSessionRegistry,
    get_session_registry,
)
from capabilities.browser.navigation_lifecycle import (
    BrowserNavigationLifecycle,
    get_navigation_lifecycle,
)
from capabilities.browser.task_manager import BrowserTaskManager
from capabilities.browser.generic_engine import (
    GenericBrowserEngine,
    BrowserActionPlanner,
)
from execution.drivers.browser.dom_analyzer import DOMAnalyzer, get_dom_analyzer
from capabilities.browser.discovery import (
    PlatformDiscovery,
    PlatformCandidate,
    PlatformDiscoveryResult,
    VerificationStatusEnum,
)


# ==============================================================================
# HTML Fixtures
# ==============================================================================

BHIBUS_LANDING_HTML = """
<!DOCTYPE html>
<html>
<head><title>BhiBus - Online Bus Ticket Booking</title></head>
<body>
  <header>
    <h1>BhiBus Bus Reservation</h1>
  </header>
  <main>
    <form id="bus_search_form">
      <label for="src">Leaving from</label>
      <input id="src" name="source" placeholder="Source City" value="Bangalore" />
      <label for="dst">Going to</label>
      <input id="dst" name="destination" placeholder="Destination City" value="Hyderabad" />
      <button id="btn_search" type="button" role="button">Search Buses</button>
    </form>
  </main>
</body>
</html>
"""

CAPTCHA_BLOCKED_HTML = """
<!DOCTYPE html>
<html>
<head><title>Access Denied - Security Check</title></head>
<body>
  <h1>Security Check / CAPTCHA</h1>
  <p>Please complete the captcha security check to access the service.</p>
</body>
</html>
"""

NOT_FOUND_404_HTML = """
<!DOCTYPE html>
<html>
<head><title>404 Not Found</title></head>
<body>
  <h1>404 Page Not Found</h1>
  <p>The requested URL was not found on this server.</p>
</body>
</html>
"""

PAYMENT_GATEWAY_HTML = """
<!DOCTYPE html>
<html>
<head><title>Secure Payment Checkout</title></head>
<body>
  <h1>Payment Gateway</h1>
  <p>Total Fare: ₹850</p>
  <form id="pay_form">
    <label for="card">Card Number</label>
    <input id="card" type="password" placeholder="Card Number" />
    <label for="cvv">CVV</label>
    <input id="cvv" type="password" placeholder="CVV" />
    <button id="btn_submit_pay" role="button">Submit Payment</button>
  </form>
</body>
</html>
"""

CONFIRMATION_TICKET_HTML = """
<!DOCTYPE html>
<html>
<head><title>Booking Confirmed</title></head>
<body>
  <h1>Booking Confirmed!</h1>
  <p>Your ticket has been booked successfully.</p>
  <div class="pnr">Ticket PNR: BHI-889922</div>
  <p>Route: Bangalore to Hyderabad</p>
</body>
</html>
"""


# ==============================================================================
# Fixtures
# ==============================================================================

@pytest.fixture
def fresh_store(tmp_path):
    """Provides an isolated SQLite state store."""
    db_file = str(tmp_path / "hardened_memory.db")
    return TaskStateStore(db_path=db_file)


@pytest.fixture
def fresh_registry():
    """Provides a fresh isolated BrowserAutomationSessionRegistry."""
    return BrowserAutomationSessionRegistry()


@pytest.fixture
def dom_analyzer():
    return DOMAnalyzer()


# ==============================================================================
# 1. Generic Navigation Contract (8-phase lifecycle for valid URL like bhibus.com)
# ==============================================================================

def test_bhibus_generic_navigation_lifecycle(fresh_store, dom_analyzer):
    """
    Test 1: Generic Navigation Contract for https://bhibus.com.
    Verifies the 8-phase contract:
    NAVIGATE -> WAIT_FOR_NAVIGATION -> WAIT_FOR_PAGE_READY -> OBSERVE ->
    IDENTIFY_PAGE -> VERIFY_DESTINATION -> ESTABLISH_ACTIVE_PAGE -> CONTINUE_TASK.
    
    Verifies that the task possesses:
    - browser_session_id
    - active_tab_id
    - current_url
    - current_page_identity
    - BrowserObservation
    - destination_verification (status=VERIFIED)
    - observation_fingerprint
    - page_interaction_mode (AGENT_CONTROLLED)
    """
    session = BrowserAutomationSession(session_id="bsess_bhibus_01", task_id="task_bhi_01")
    context = BrowserTaskContext(
        task_id="task_bhi_01",
        goal="Open BhiBus and book a bus",
        status=BrowserTaskStateEnum.CREATED,
    )

    mock_engine = MagicMock()
    mock_engine.navigate.return_value = BrowserActionResult(action="navigate", success=True, verified=True)
    mock_engine.inspect_page.return_value = (BHIBUS_LANDING_HTML, "https://bhibus.com", "BhiBus - Online Bus Ticket Booking")

    lifecycle = BrowserNavigationLifecycle(dom_analyzer=dom_analyzer)
    ok, obs, dest_verif = lifecycle.execute(
        context=context,
        session=session,
        target_url="https://bhibus.com",
        engine=mock_engine,
        expected_platform="BhiBus",
    )

    # 1. Navigation succeeded
    assert ok is True
    assert dest_verif.status == "VERIFIED"
    assert dest_verif.verified is True
    assert dest_verif.actual_domain == "bhibus.com"
    assert dest_verif.confidence >= 0.90

    # 2. All mandatory context fields are established
    assert context.browser_session_id == "bsess_bhibus_01"
    assert context.active_tab_id is not None
    assert context.current_url == "https://bhibus.com"
    assert context.current_page_identity is not None
    assert context.last_observation is not None
    assert context.destination_verification["status"] == "VERIFIED"
    assert context.observation_fingerprint is not None
    assert context.observation_fingerprint.startswith("fp_")
    assert context.page_interaction_mode == PageInteractionMode.AGENT_CONTROLLED.value

    # 3. Session state matches
    assert session.active_tab_id == context.active_tab_id
    assert session.interaction_mode == PageInteractionMode.AGENT_CONTROLLED


# ==============================================================================
# 2. Invalid and Blocked Destination Handling (404, CAPTCHA, unverified redirect)
# ==============================================================================

def test_invalid_and_blocked_destinations(dom_analyzer):
    """
    Test 2: Verifies that 404, CAPTCHA/bot defense, and mismatched redirects
    generate appropriate non-verified status and do not establish unverified active page.
    """
    lifecycle = BrowserNavigationLifecycle(dom_analyzer=dom_analyzer)

    # Scenario A: 404 Not Found
    session_404 = BrowserAutomationSession(session_id="bsess_404", task_id="task_404")
    ctx_404 = BrowserTaskContext(task_id="task_404", goal="Visit invalid page")
    engine_404 = MagicMock()
    engine_404.inspect_page.return_value = (NOT_FOUND_404_HTML, "https://nonexistent-site.com/broken", "404 Not Found")

    ok_404, obs_404, verif_404 = lifecycle.execute(
        context=ctx_404,
        session=session_404,
        target_url="https://nonexistent-site.com/broken",
        engine=engine_404,
    )
    assert ok_404 is False
    assert verif_404.status == "NOT_MATCHED"
    assert verif_404.verified is False

    # Scenario B: CAPTCHA / Bot Defense Block
    session_bot = BrowserAutomationSession(session_id="bsess_bot", task_id="task_bot")
    ctx_bot = BrowserTaskContext(task_id="task_bot", goal="Access protected site")
    engine_bot = MagicMock()
    engine_bot.inspect_page.return_value = (CAPTCHA_BLOCKED_HTML, "https://protected-site.com", "Access Denied")

    ok_bot, obs_bot, verif_bot = lifecycle.execute(
        context=ctx_bot,
        session=session_bot,
        target_url="https://protected-site.com",
        engine=engine_bot,
    )
    assert ok_bot is False
    assert verif_bot.status == "BLOCKED"
    assert verif_bot.verified is False

    # Scenario C: Unexpected Redirect to unrelated domain
    session_redir = BrowserAutomationSession(session_id="bsess_redir", task_id="task_redir")
    ctx_redir = BrowserTaskContext(task_id="task_redir", goal="Go to goodbus.com")
    engine_redir = MagicMock()
    engine_redir.inspect_page.return_value = (
        "<html><body>Random Unrelated Ad Content</body></html>",
        "https://malicious-ads-tracker.xyz",
        "Ad Network",
    )

    ok_redir, obs_redir, verif_redir = lifecycle.execute(
        context=ctx_redir,
        session=session_redir,
        target_url="https://goodbus.com",
        engine=engine_redir,
    )
    assert ok_redir is False
    assert verif_redir.status in ("REDIRECTED", "NOT_MATCHED")
    assert verif_redir.verified is False


# ==============================================================================
# 3. Platform Discovery & Discovery Checkpoint Persistence
# ==============================================================================

def test_platform_discovery_search_and_checkpoint(fresh_store, dom_analyzer):
    """
    Test 3: Platform Discovery Checkpoint.
    When a generic request like "Book a bus on BhiBus" is given without a URL:
    - Platform discovery is triggered
    - Discovers platform and records platform discovery checkpoint in context
    - Persists requested_platform, discovery_query, selected_result, verified_url, verified_domain
    - Resuming task reuses the persisted discovery checkpoint instead of repeating search.
    """
    tm = BrowserTaskManager(state_store=fresh_store, dom_analyzer=dom_analyzer)

    ctx = tm.create_task(
        goal="Book a bus on BhiBus",
        variables={"origin": "Bangalore", "destination": "Hyderabad"},
        milestones=["SEARCH", "SELECT_OPTION"],
    )
    task_id = ctx.task_id

    # Simulate platform discovery finding BhiBus
    discovery_data = {
        "requested_platform": "bhibus",
        "discovery_query": "BhiBus bus booking",
        "selected_result": "https://bhibus.com",
        "verified_url": "https://bhibus.com",
        "verified_domain": "bhibus.com",
        "page_identity": "bhibus_home",
        "active_tab_id": "tab_bhibus_main",
    }
    ctx.platform_discovery = discovery_data
    ctx.current_url = "https://bhibus.com"
    ctx.destination_verification = {
        "status": "VERIFIED",
        "verified": True,
        "actual_domain": "bhibus.com",
    }
    fresh_store.save_browser_task_context(ctx)

    # Reload from SQLite state store
    reloaded_ctx = fresh_store.load_browser_task_context(task_id)
    assert reloaded_ctx is not None
    assert reloaded_ctx.platform_discovery["verified_url"] == "https://bhibus.com"
    assert reloaded_ctx.platform_discovery["verified_domain"] == "bhibus.com"
    assert reloaded_ctx.destination_verification["status"] == "VERIFIED"

    # Verify that decision provider uses the persisted verified URL without re-querying discovery
    from capabilities.browser.decision_engine import DeterministicDecisionProvider
    provider = DeterministicDecisionProvider()
    initial_url = provider._extract_initial_url(reloaded_ctx)
    assert initial_url == "https://bhibus.com"


# ==============================================================================
# 4. BrowserAutomationSession Explicit Page Ownership & Popup Detection
# ==============================================================================

def test_active_page_ownership_and_popup_registration():
    """
    Test 4: Explicit Page Ownership.
    Tasks must explicitly own pages mapped by tab_id.
    Never relies on implicit pages[0] or pages[-1].
    Popups are automatically registered with opener_tab_id.
    """
    session = BrowserAutomationSession(session_id="bsess_owner_01", task_id="task_owner_01")

    mock_tab_a = MagicMock()
    mock_tab_a.url.return_value = "https://example.com/main"
    mock_tab_a.title.return_value = "Main Tab"
    
    # Store popup listener
    popup_listener = None
    def _mock_on(evt, callback):
        nonlocal popup_listener
        if evt == "popup":
            popup_listener = callback
    mock_tab_a.on.side_effect = _mock_on

    # Register Tab A
    tab_a_id = session.register_page(mock_tab_a, tab_id="tab_A", set_active=True)
    assert tab_a_id == "tab_A"
    assert session.active_tab_id == "tab_A"
    assert session.get_page("tab_A") is mock_tab_a
    assert session.owns_page(mock_tab_a) is True

    # Simulate popup event appearing from Tab A
    mock_popup_page = MagicMock()
    mock_popup_page.url.return_value = "https://example.com/popup-details"
    mock_popup_page.title.return_value = "Popup Details"

    assert popup_listener is not None
    popup_listener(mock_popup_page)

    # Popup should be registered and made active
    assert session.active_tab_id.startswith("popup_")
    assert session.owns_page(mock_popup_page) is True
    assert len(session.get_owned_tab_ids()) == 2
    assert session.get_active_page() is mock_popup_page

    # Switch back to Tab A
    assert session.set_active_page("tab_A") is True
    assert session.get_active_page() is mock_tab_a


# ==============================================================================
# 5. Multi-Tab Isolation (SAM operates Tab A without touching User Tab B)
# ==============================================================================

def test_multi_tab_isolation():
    """
    Test 5: Multi-Tab Safety.
    SAM task owns Tab A.
    User has Tab B.
    Even if Tab B is active in the user's visible Chrome UI,
    SAM's operations target only Tab A. Tab B remains completely untouched.
    """
    session = BrowserAutomationSession(session_id="bsess_iso", task_id="task_iso")

    tab_a_sam = MagicMock()
    tab_a_sam.url.return_value = "https://sam-task.org/booking"
    tab_a_sam.title.return_value = "SAM Booking"

    tab_b_user = MagicMock()
    tab_b_user.url.return_value = "https://user-personal-email.com/inbox"
    tab_b_user.title.return_value = "User Personal Email"

    # Register only Tab A with SAM's session
    session.register_page(tab_a_sam, tab_id="tab_A", set_active=True)

    assert session.owns_page(tab_a_sam) is True
    assert session.owns_page(tab_b_user) is False

    # Perform action through session's resolved active page
    target_page = session.get_active_page()
    assert target_page is tab_a_sam
    assert target_page is not tab_b_user

    # Execute a DOM click on Tab A
    target_page.click("#btn_book")
    tab_a_sam.click.assert_called_once_with("#btn_book")

    # Assert Tab B was NEVER invoked or modified
    tab_b_user.click.assert_not_called()
    assert not tab_b_user.method_calls


# ==============================================================================
# 6. DOM-First Execution without Foreground Stealing
# ==============================================================================

def test_dom_only_execution_no_foreground_stealing(dom_analyzer):
    """
    Test 6: DOM-First execution.
    Normal browser DOM automation must NOT steal OS focus,
    invoke SetForegroundWindow, PyAutoGUI, or keybd_event.
    """
    engine = GenericBrowserEngine()
    engine.controller = MagicMock()
    
    mock_page = MagicMock()
    mock_page.url = "https://bhibus.com"
    mock_role_locator = MagicMock()
    mock_page.get_by_role.return_value = mock_role_locator

    engine.controller._get_active_page.return_value = mock_page
    engine.controller.run_on_thread.side_effect = lambda fn: fn()

    sem_dom = dom_analyzer.analyze(BHIBUS_LANDING_HTML, url="https://bhibus.com")

    with patch("execution.drivers.browser.interaction_manager.BrowserInteractionManager.press_key") as mock_press_key, \
         patch("ctypes.windll.user32.SetForegroundWindow", create=True) as mock_set_fg, \
         patch("ctypes.windll.user32.keybd_event", create=True) as mock_keybd:

        res = engine.click("Search Buses", dom=sem_dom)

        assert res.success is True
        # Semantic locator was used
        mock_page.get_by_role.assert_called_once_with("button", name="Search Buses")
        mock_role_locator.click.assert_called_once()

        # Foreground stealing functions were NOT called
        mock_set_fg.assert_not_called()
        mock_keybd.assert_not_called()
        mock_press_key.assert_not_called()


# ==============================================================================
# 7. Page Interaction Policy Transitions
# ==============================================================================

def test_page_interaction_policy_transitions():
    """
    Test 7: Interaction Policy.
    States: AGENT_CONTROLLED, USER_REQUIRED, USER_CONTROLLED, RELEASED.
    """
    session = BrowserAutomationSession(session_id="bsess_pol", task_id="task_pol")
    assert session.interaction_mode == PageInteractionMode.AGENT_CONTROLLED

    # Transition to USER_REQUIRED (e.g. payment/OTP)
    session.set_interaction_mode(PageInteractionMode.USER_REQUIRED)
    assert session.interaction_mode == PageInteractionMode.USER_REQUIRED

    # Transition to USER_CONTROLLED
    session.set_interaction_mode(PageInteractionMode.USER_CONTROLLED)
    assert session.interaction_mode == PageInteractionMode.USER_CONTROLLED

    # Transition back to AGENT_CONTROLLED
    session.set_interaction_mode(PageInteractionMode.AGENT_CONTROLLED)
    assert session.interaction_mode == PageInteractionMode.AGENT_CONTROLLED

    # Release
    session.set_interaction_mode(PageInteractionMode.RELEASED)
    assert session.interaction_mode == PageInteractionMode.RELEASED


# ==============================================================================
# 8. User Interaction Test: "Done" is NEVER treated as proof without verification
# ==============================================================================

def test_done_is_not_proof_and_user_resumption(fresh_store, dom_analyzer):
    """
    Test 8: "Done" is NOT proof.
    At payment gate:
    - SAM transitions to USER_REQUIRED and WAITING_FOR_USER.
    - User says "Done".
    - SAM re-observes page.
    Scenario A: Payment is still pending -> Resume REJECTED, remains WAITING_FOR_USER.
    Scenario B: Confirmation screen reached -> Resume VERIFIED, advances milestone.
    """
    tm = BrowserTaskManager(state_store=fresh_store, dom_analyzer=dom_analyzer)

    ctx = tm.create_task(
        goal="Book a bus on BhiBus",
        variables={"origin": "Bangalore", "destination": "Hyderabad"},
        milestones=["SEARCH", "SELECT_OPTION", "DETAILS", "REVIEW", "PAYMENT", "CONFIRMATION"],
    )
    task_id = ctx.task_id

    # Fast-forward to PAYMENT milestone with prior milestones completed
    ctx.completed_milestones = ["SEARCH", "SELECT_OPTION", "DETAILS", "REVIEW"]
    ctx.pending_milestones = ["PAYMENT", "CONFIRMATION"]
    ctx.current_milestone = "PAYMENT"
    ctx.transition_to(BrowserTaskStateEnum.PLANNING)
    ctx.transition_to(BrowserTaskStateEnum.OBSERVING)
    ctx.transition_to(BrowserTaskStateEnum.DECIDING)
    ctx.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER)
    fresh_store.save_browser_task_context(ctx)

    session = get_session_registry().create_session(task_id=task_id)
    session.set_interaction_mode(PageInteractionMode.USER_REQUIRED)

    # --------------------------------------------------------------------------
    # Scenario A: User says "Done", but current page is STILL PAYMENT_GATEWAY
    # --------------------------------------------------------------------------
    from capabilities.browser.observation_provider import TestBrowserObservationProvider
    tm.observation_provider = TestBrowserObservationProvider(
        PAYMENT_GATEWAY_HTML,
        url="https://payment-gateway.bhibus.com/checkout",
        title="Secure Payment Checkout",
    )

    resume_res_fail = tm.resume_task(
        task_id=task_id,
        user_input="Done",
    )

    # Must be rejected because payment form is still active!
    assert resume_res_fail.verified is False
    assert resume_res_fail.error == "PaymentPending"
    assert "pending" in resume_res_fail.summary.lower()

    # Task must REMAIN in WAITING_FOR_USER
    ctx_after_fail = tm.get_task(task_id)
    assert ctx_after_fail.status == BrowserTaskStateEnum.WAITING_FOR_USER

    # --------------------------------------------------------------------------
    # Scenario B: User actually completes payment -> page is CONFIRMATION_TICKET
    # --------------------------------------------------------------------------
    tm.observation_provider = TestBrowserObservationProvider(
        CONFIRMATION_TICKET_HTML,
        url="https://bhibus.com/booking-success",
        title="Booking Confirmed",
    )


    resume_res_success = tm.resume_task(
        task_id=task_id,
        user_input="Done",
    )

    # Must be accepted because confirmation state is verified!
    assert resume_res_success.verified is True

    ctx_after_success = tm.get_task(task_id)
    assert "PAYMENT" in ctx_after_success.completed_milestones
    assert ctx_after_success.status == BrowserTaskStateEnum.SUCCEEDED
    assert session.interaction_mode == PageInteractionMode.AGENT_CONTROLLED


# ==============================================================================
# 9. Stale DOM Mutation Rejection and Re-observation Recovery
# ==============================================================================

def test_stale_dom_rejection_and_recovery(fresh_store, dom_analyzer):
    """
    Test 9: Stale DOM rejection.
    If DOM mutates between observation and action, SAM detects stale target,
    rejects stale action, and triggers re-observation / recovery instead of blind clicking.
    """
    tm = BrowserTaskManager(state_store=fresh_store, dom_analyzer=dom_analyzer)

    ctx = tm.create_task(
        goal="Search buses",
        variables={"origin": "Bangalore", "destination": "Hyderabad"},
        milestones=["SEARCH"],
    )

    obs = dom_analyzer.analyze_observation(BHIBUS_LANDING_HTML, url="https://bhibus.com")
    ctx.last_observation = obs
    ctx.observation_fingerprint = "fp_old_state_abc"

    # Action targeting an element from previous DOM state
    stale_action = BrowserAction(
        action=BrowserActionType.CLICK,
        target="#btn_disappeared",
    )

    # Current page content changed dynamically (button gone)
    MUTATED_HTML = "<html><body><h1>Page Refreshed</h1><p>Content changed</p></body></html>"
    new_obs = dom_analyzer.analyze_observation(MUTATED_HTML, url="https://bhibus.com")

    # Target element validator checks action against current observation
    from capabilities.browser.validator import BrowserActionValidator
    validator = BrowserActionValidator()
    valid_res = validator.validate_action(stale_action, new_obs, ctx)

    # Target validation must fail
    assert valid_res.is_valid is False
    assert valid_res.requires_reobserve is True
    assert "not found" in valid_res.error.lower()


# ==============================================================================
# 10. Browser Restart & Context Recovery from SQLite State Store
# ==============================================================================

def test_browser_restart_and_recovery(fresh_store, dom_analyzer):
    """
    Test 10: Browser restart & state recovery.
    Persist task state with milestones, checkpoints, and verified URL to SQLite.
    Simulate agent restart (new TaskManager, empty in-memory registry).
    Verify that context is reloaded correctly and recovery can re-establish navigation.
    """
    tm1 = BrowserTaskManager(state_store=fresh_store, dom_analyzer=dom_analyzer)

    ctx1 = tm1.create_task(
        goal="Book a bus on BhiBus",
        variables={"origin": "Bangalore", "destination": "Hyderabad"},
        milestones=["SEARCH", "SELECT_OPTION", "DETAILS"],
    )
    task_id = ctx1.task_id

    ctx1.browser_session_id = "bsess_persisted_99"
    ctx1.active_tab_id = "tab_persisted_99"
    ctx1.current_url = "https://bhibus.com/details"
    ctx1.current_page_identity = "bhibus_details"
    ctx1.current_milestone = "DETAILS"
    ctx1.destination_verification = {
        "status": "VERIFIED",
        "verified": True,
        "actual_domain": "bhibus.com",
    }
    ctx1.page_interaction_mode = PageInteractionMode.AGENT_CONTROLLED.value

    # Record checkpoint
    chk = BrowserCheckpoint(
        checkpoint_id=101,
        task_id=task_id,
        milestone="DETAILS",
        current_url="https://bhibus.com/details",
        page_identity="bhibus_details",
        decision={"action": "fill_passenger"},
        verification_result={"verified": True},
    )
    ctx1.checkpoints.append(chk.to_dict())
    fresh_store.save_browser_task_context(ctx1)

    # --------------------------------------------------------------------------
    # Simulate System Restart: New BrowserTaskManager, clear in-memory registries
    # --------------------------------------------------------------------------
    get_session_registry()._sessions.clear()
    get_session_registry()._task_sessions.clear()

    tm2 = BrowserTaskManager(state_store=fresh_store, dom_analyzer=dom_analyzer)

    recovered_ctx = tm2.get_task(task_id)
    assert recovered_ctx is not None
    assert recovered_ctx.task_id == task_id
    assert recovered_ctx.browser_session_id == "bsess_persisted_99"
    assert recovered_ctx.active_tab_id == "tab_persisted_99"
    assert recovered_ctx.current_url == "https://bhibus.com/details"
    assert recovered_ctx.current_milestone == "DETAILS"
    assert recovered_ctx.destination_verification["status"] == "VERIFIED"
    assert len(recovered_ctx.checkpoints) == 1
    assert recovered_ctx.checkpoints[0]["checkpoint_id"] == 101

    # Recovery session recreated
    session = get_session_registry().get_or_create_session(
        session_id=recovered_ctx.browser_session_id,
        task_id=task_id,
    )
    assert session.session_id == "bsess_persisted_99"
    assert session.task_id == task_id


# ==============================================================================
# 11. Task Normalization & Capability Validation for DOM Input and Click
# ==============================================================================

def test_11_source_input_and_click_normalization():
    """
    Test 11: Free-text tasks like 'input Nellore in source field' and
    'click on source button enter text as nellore' MUST normalize to canonical
    typed actions ('input_text', 'click_element') with structured arguments,
    NEVER defaulting to 'desktop.open_app' or crashing with AppLaunchError.
    """
    from core.canonical_task import normalize_task, validate_capability
    from execution.tools.registry import get_tool_registry

    reg = get_tool_registry()

    # 1. "input Nellore in source field"
    t1 = normalize_task("input Nellore in source field")
    assert t1.action == "input_text"
    assert t1.arguments.get("text") == "Nellore" or t1.arguments.get("value") == "Nellore"
    assert "source" in t1.arguments.get("target", "").lower()
    validate_capability(t1, reg)

    # 2. "click on source button enter text as nellore"
    t2 = normalize_task("click on source button enter text as nellore")
    assert t2.action == "input_text"
    assert t2.arguments.get("text").lower() == "nellore"
    assert "source" in t2.arguments.get("target", "").lower()
    validate_capability(t2, reg)

    # 3. "click on source button"
    t3 = normalize_task("click on source button")
    assert t3.action == "click_element"
    assert "source" in t3.arguments.get("target", "").lower()
    validate_capability(t3, reg)

    # 4. "enter text as nellore"
    t4 = normalize_task("enter text as nellore")
    assert t4.action == "input_text"
    assert t4.arguments.get("text").lower() == "nellore"
    validate_capability(t4, reg)

    # 5. "search for buses from nellore to bangalore on 15 october 2026"
    t5 = normalize_task("search for buses from nellore to bangalore on 15 october 2026")
    assert t5.action == "search_buses"
    assert t5.arguments.get("origin").lower() == "nellore"
    assert t5.arguments.get("destination").lower() == "bangalore"
    validate_capability(t5, reg)


# ==============================================================================
# 12. Browser Click and Type Tools Execution on Live/Mock Page
# ==============================================================================

def test_12_browser_click_and_type_tools_execution():
    """
    Test 12: BrowserClickTool and BrowserTypeTool execute directly on the
    page's SemanticDOM, matching elements by label, placeholder, or synonyms (e.g. From / Source)
    without stealing physical OS focus.
    """
    from execution.adapters.browser import BrowserClickTool, BrowserTypeTool
    from capabilities.browser.generic_engine import GenericBrowserEngine

    engine = GenericBrowserEngine()
    html_page = """
    <html>
      <body>
        <form>
          <div role="button" id="src-btn" aria-label="Leaving from">Leaving from</div>
          <input id="source" name="source" placeholder="From Station" value="" />
          <input id="destination" name="destination" placeholder="To Station" value="" />
          <button id="search-btn" type="submit">Search Buses</button>
        </form>
      </body>
    </html>
    """
    engine.set_mock_page(html_page, url="https://abhibus.com", title="AbhiBus")

    click_tool = BrowserClickTool(engine=engine)
    type_tool = BrowserTypeTool(engine=engine)

    # Click on "source button" (matches aria-label / button / id)
    c_res = click_tool.execute({"target": "source button"})
    assert c_res.success is True
    assert c_res.verified is True

    # Type "Nellore" into "source field"
    t_res = type_tool.execute({"target": "source field", "text": "Nellore"})
    assert t_res.success is True
    assert t_res.verified is True
    assert t_res.data["text"] == "Nellore"

    # Compound type: click trigger button then enter text
    t_comp = type_tool.execute({
        "button_target": "source button",
        "target": "source field",
        "text": "Nellore",
    })
    assert t_comp.success is True
    assert t_comp.verified is True


# ==============================================================================
# 13. ExecutiveAgent Action-to-Tool Dispatch
# ==============================================================================

def test_13_executive_agent_routing_without_desktop_crash():
    """
    Test 13: ExecutiveAgent._map_action_to_tool routes 'input_text' and 'click_element'
    to canonical browser tools instead of 'desktop.open_app'.
    """
    from core.executive_agent import ExecutiveAgent
    from core.goal import Goal

    agent = ExecutiveAgent()
    goal = Goal(goal_id="g_test_bus", goal_text="open abhibus and search for buses")

    # input_text -> browser.type
    tool1, args1 = agent._map_action_to_tool("input_text", "source field", {"text": "Nellore"}, goal=goal)
    assert tool1 == "browser.type"
    assert args1["text"] == "Nellore"
    assert args1["target"] == "source field"

    # click_element -> browser.click
    tool2, args2 = agent._map_action_to_tool("click_element", "source button", {}, goal=goal)
    assert tool2 == "browser.click"
    assert args2["target"] == "source button"

    # search_buses -> browser.search_buses
    tool3, args3 = agent._map_action_to_tool("search_buses", "", {"origin": "Nellore", "destination": "Bangalore"}, goal=goal)
    assert tool3 == "browser.search_buses"

