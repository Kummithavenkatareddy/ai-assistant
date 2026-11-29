"""
Comprehensive Test Suite for Context-Aware, Website-Independent Browser Automation.
tests/execution/test_context_aware_browser_automation.py

Verifies:
1. Multi-step generic booking workflow across milestones:
   SEARCH -> SELECT_OPTION -> DETAILS -> REVIEW -> PAYMENT -> WAITING_FOR_USER -> RESUME -> CONFIRMATION -> SUCCEEDED
2. State machine transitions and prevention of illegal state changes
3. SQLite persistent state reload & checkpoint integrity
4. Dynamic DOM mutation & stale target recovery
5. Target disappearance & recovery re-observation
6. Verification failure handling and bounded retries
7. PermissionManager enforcement on sensitive actions
8. Secret redaction in observation and context builder
9. Context-scoped decision payload construction without raw DOM
"""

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
    InvalidBrowserStateTransitionError,
    VALID_BROWSER_STATE_TRANSITIONS,
)
from persistence.task_state_store import TaskStateStore, get_task_state_store
from capabilities.browser.drivers.dom_analyzer import DOMAnalyzer
from capabilities.browser.context_builder import BrowserContextBuilder
from capabilities.browser.decision_engine import (
    BrowserDecisionEngine,
    DeterministicDecisionProvider,
    SemanticDecisionProvider,
    LLMDecisionProvider,
)
from capabilities.browser.validator import BrowserActionValidator
from capabilities.browser.recovery import BrowserRecoveryManager, RecoveryStrategy
from capabilities.browser.task_manager import BrowserTaskManager, get_browser_task_manager
from capabilities.browser.verification import BrowserVerifier
from security.permission_manager import PermissionManager, RiskLevel


# ==============================================================================
# Mock HTML Pages Representing Generic Milestone Progression
# ==============================================================================

PAGE_1_SEARCH = """
<!DOCTYPE html>
<html>
<head><title>Transit Booking - Search</title></head>
<body>
  <h1>Search Transit Options</h1>
  <form id="search_form">
    <label for="from_input">From</label>
    <input id="from_input" name="origin" placeholder="Source City" value="" />
    <label for="to_input">To</label>
    <input id="to_input" name="destination" placeholder="Destination City" value="" />
    <label for="date_input">Date</label>
    <input id="date_input" name="date" placeholder="Travel Date" value="" />
    <button id="btn_search" type="submit" role="button">Search Options</button>
  </form>
</body>
</html>
"""

PAGE_2_RESULTS = """
<!DOCTYPE html>
<html>
<head><title>Transit Search Results</title></head>
<body>
  <h2>Results: Bengaluru to Chennai</h2>
  <div class="result_card" id="card_service_101">
    <div class="title">Morning Express 07:00 AM</div>
    <div class="price">Rs. 650</div>
    <button id="book_service_101" role="button">Book Morning Express</button>
  </div>
  <div class="result_card" id="card_service_202">
    <div class="title">Evening Superfast 18:30 PM (Evening)</div>
    <div class="price">Rs. 850</div>
    <button id="book_service_202" role="button">Book Evening Superfast</button>
  </div>
</body>
</html>
"""

PAGE_3_DETAILS = """
<!DOCTYPE html>
<html>
<head><title>Passenger Information</title></head>
<body>
  <h2>Enter Passenger Details</h2>
  <form id="details_form">
    <label for="passenger_name">Passenger Name</label>
    <input id="passenger_name" name="passenger_name" placeholder="Full Name" value="" />
    <label for="passenger_age">Age</label>
    <input id="passenger_age" name="age" placeholder="Age" value="" />
    <button id="btn_submit_details" type="button" role="button">Continue to Review</button>
  </form>
</body>
</html>
"""

PAGE_4_REVIEW = """
<!DOCTYPE html>
<html>
<head><title>Review Booking Summary</title></head>
<body>
  <h1>Review Booking</h1>
  <div class="summary">
    <p>Journey: Bengaluru to Chennai</p>
    <p>Service: Evening Superfast 18:30 PM</p>
    <p>Passenger: Jane Doe, Age: 29</p>
    <p>Total Fare: Rs. 850</p>
  </div>
  <button id="btn_proceed_to_payment" role="button">Proceed to Payment</button>
</body>
</html>
"""

PAGE_5_PAYMENT = """
<!DOCTYPE html>
<html>
<head><title>Payment Gateway - Secure Checkout</title></head>
<body>
  <h1>Payment Gateway</h1>
  <p>Amount Due: Rs. 850</p>
  <form id="payment_form">
    <label for="card_num">Card Number</label>
    <input id="card_num" name="card_num" type="password" placeholder="Card Number" />
    <label for="cvv">CVV</label>
    <input id="cvv" name="cvv" type="password" placeholder="CVV" />
    <button id="btn_pay_now" role="button">Pay Now</button>
  </form>
</body>
</html>
"""

PAGE_6_CONFIRMATION = """
<!DOCTYPE html>
<html>
<head><title>Booking Confirmation</title></head>
<body>
  <h1>Booking Confirmed!</h1>
  <p>Congratulations, your ticket is booked.</p>
  <p class="pnr">PNR Number: BKG-987216</p>
  <p>Bengaluru to Chennai - Evening Superfast</p>
</body>
</html>
"""


@pytest.fixture
def fresh_store(tmp_path):
    """Provides a fresh, isolated SQLite TaskStateStore."""
    db_file = str(tmp_path / "test_memory.db")
    return TaskStateStore(db_path=db_file)


@pytest.fixture
def task_manager(fresh_store):
    """Provides a BrowserTaskManager configured with the fresh isolated store."""
    from capabilities.browser.observation_provider import TestBrowserObservationProvider
    mgr = BrowserTaskManager(state_store=fresh_store, observation_provider=TestBrowserObservationProvider())
    yield mgr


# ==============================================================================
# 1. State Machine & Transition Invariants Tests
# ==============================================================================

def test_state_machine_valid_transitions():
    """Verify that legal transitions succeed as defined by the formal state machine."""
    ctx = BrowserTaskContext(
        goal_id="g_test",
        task_id="t_state_001",
        browser_session_id="s_test",
        goal="Test State Machine",
        status=BrowserTaskStateEnum.CREATED,
    )
    assert ctx.status == BrowserTaskStateEnum.CREATED

    # CREATED -> PLANNING
    ctx.transition_to(BrowserTaskStateEnum.PLANNING)
    assert ctx.status == BrowserTaskStateEnum.PLANNING

    # PLANNING -> OBSERVING
    ctx.transition_to(BrowserTaskStateEnum.OBSERVING)
    assert ctx.status == BrowserTaskStateEnum.OBSERVING

    # OBSERVING -> DECIDING
    ctx.transition_to(BrowserTaskStateEnum.DECIDING)
    assert ctx.status == BrowserTaskStateEnum.DECIDING

    # DECIDING -> ACTING
    ctx.transition_to(BrowserTaskStateEnum.ACTING)
    assert ctx.status == BrowserTaskStateEnum.ACTING

    # ACTING -> VERIFYING
    ctx.transition_to(BrowserTaskStateEnum.VERIFYING)
    assert ctx.status == BrowserTaskStateEnum.VERIFYING

    # VERIFYING -> CHECKPOINT
    ctx.transition_to(BrowserTaskStateEnum.CHECKPOINT)
    assert ctx.status == BrowserTaskStateEnum.CHECKPOINT

    # CHECKPOINT -> OBSERVING
    ctx.transition_to(BrowserTaskStateEnum.OBSERVING)
    assert ctx.status == BrowserTaskStateEnum.OBSERVING

    # OBSERVING -> WAITING_FOR_USER
    ctx.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER)
    assert ctx.status == BrowserTaskStateEnum.WAITING_FOR_USER

    # WAITING_FOR_USER -> OBSERVING
    ctx.transition_to(BrowserTaskStateEnum.OBSERVING)
    assert ctx.status == BrowserTaskStateEnum.OBSERVING

    # OBSERVING -> DECIDING -> SUCCEEDED
    ctx.transition_to(BrowserTaskStateEnum.DECIDING)
    ctx.transition_to(BrowserTaskStateEnum.SUCCEEDED)
    assert ctx.status == BrowserTaskStateEnum.SUCCEEDED


def test_state_machine_prevents_illegal_transitions():
    """Verify that illegal transitions are strictly rejected with InvalidBrowserStateTransitionError."""
    ctx = BrowserTaskContext(
        goal_id="g_test",
        task_id="t_state_002",
        browser_session_id="s_test",
        goal="Test Illegal Transitions",
        status=BrowserTaskStateEnum.CREATED,
    )

    # Cannot jump from CREATED directly to SUCCEEDED
    with pytest.raises(InvalidBrowserStateTransitionError):
        ctx.transition_to(BrowserTaskStateEnum.SUCCEEDED)

    # Cannot jump from CREATED directly to ACTING
    with pytest.raises(InvalidBrowserStateTransitionError):
        ctx.transition_to(BrowserTaskStateEnum.ACTING)

    # Advance to terminal state SUCCEEDED
    ctx.transition_to(BrowserTaskStateEnum.PLANNING)
    ctx.transition_to(BrowserTaskStateEnum.OBSERVING)
    ctx.transition_to(BrowserTaskStateEnum.DECIDING)
    ctx.transition_to(BrowserTaskStateEnum.SUCCEEDED)

    # Terminal states (SUCCEEDED, FAILED, CANCELLED) cannot transition anywhere
    with pytest.raises(InvalidBrowserStateTransitionError):
        ctx.transition_to(BrowserTaskStateEnum.ACTING)

    with pytest.raises(InvalidBrowserStateTransitionError):
        ctx.transition_to(BrowserTaskStateEnum.PLANNING)


# ==============================================================================
# 2. Complete Multi-Step Booking Workflow with Persistence & Pause/Resume
# ==============================================================================

def test_multi_step_booking_workflow_complete(task_manager, fresh_store):
    """
    Test the full conceptual workflow:
    1. Search succeeds -> Observation changes to search results.
    2. Candidate options extracted & option selected satisfying evening constraint.
    3. Details entered & verified.
    4. Review page reached.
    5. Payment detected -> Task enters WAITING_FOR_USER & state/checkpoints persisted in SQLite.
    6. Simulate user completing payment.
    7. Browser task resumes from persisted state.
    8. Confirmation page detected & verified -> SUCCEEDED.
    9. Reload from SQLite and confirm checkpoints & execution traces are intact.
    """
    goal = "Book a train ticket from Bengaluru to Chennai tomorrow evening"
    variables = {
        "origin": "Bengaluru",
        "destination": "Chennai",
        "date": "tomorrow",
        "passenger_name": "Jane Doe",
        "age": "29",
    }
    constraints = {
        "departure_time": "evening",
    }
    milestones = ["SEARCH", "SELECT_OPTION", "DETAILS", "REVIEW", "PAYMENT", "CONFIRMATION"]

    # 1. Create task
    task = task_manager.create_task(
        goal=goal,
        variables=variables,
        constraints=constraints,
        milestones=milestones,
    )
    assert task.status == BrowserTaskStateEnum.CREATED
    assert task.current_milestone == "SEARCH"

    # Mock dynamic page progression on interaction
    current_page = [PAGE_1_SEARCH]

    def mock_inspect():
        return (current_page[0], "https://booking.example.com", "Booking")

    def mock_click(target, dom=None):
        t = str(target)
        el = dom.get_element_by_id(t) if dom else None
        target_name = (
            (el.attributes.get("id", "") + " " + el.name + " " + el.text) if el else t
        ).lower()

        if "search" in target_name or "btn_search" in t:
            current_page[0] = PAGE_2_RESULTS
            task_manager.observation_provider.clear_field_values()
        elif "202" in target_name or "book" in target_name:
            current_page[0] = PAGE_3_DETAILS
            task_manager.observation_provider.clear_field_values()
        elif "submit_details" in target_name or "continue" in target_name or "review" in target_name:
            current_page[0] = PAGE_4_REVIEW
            task_manager.observation_provider.clear_field_values()
        elif "payment" in target_name or "proceed" in target_name or "pay" in target_name:
            current_page[0] = PAGE_5_PAYMENT
            task_manager.observation_provider.clear_field_values()
        return BrowserActionResult(action="click", success=True, verified=True, dom_changed=True)

    def mock_type(target, val, dom=None):
        return BrowserActionResult(action="type", success=True, verified=True)

    engine_mock = MagicMock()
    engine_mock.inspect_page = mock_inspect
    engine_mock.click = mock_click
    engine_mock.type = mock_type

    # Execute workflow loop up to payment gate
    res = task_manager.execute_task_loop(task, max_steps=12, engine=engine_mock)

    # 5. Payment gate must halt automatic execution and transition to WAITING_FOR_USER
    assert task.status == BrowserTaskStateEnum.WAITING_FOR_USER
    assert res.data.get("waiting_for_user") is True
    assert task.pending_user_action is not None

    # Checkpoints persisted in SQLite while waiting
    cps = fresh_store.get_browser_checkpoints(task.task_id)
    assert len(cps) >= 3
    milestone_names = [cp["milestone"] for cp in cps]
    assert "SEARCH" in milestone_names

    # 6. Simulate user completing payment on the live screen
    current_page[0] = PAGE_6_CONFIRMATION

    # 7. Resume the original task using its task_id
    resume_res = task_manager.resume_task(
        task_id=task.task_id,
        user_input="Done",
        max_steps=5,
        engine=engine_mock,
    )

    # 8. Confirmation verified and task succeeded
    assert resume_res.verified is True
    assert resume_res.error is None

    # 9. Reload task from SQLite to guarantee persistent durability
    loaded_ctx = fresh_store.load_browser_task_context(task.task_id)
    assert loaded_ctx is not None
    assert loaded_ctx.status == BrowserTaskStateEnum.SUCCEEDED
    assert "CONFIRMATION" in loaded_ctx.completed_milestones or loaded_ctx.current_milestone is None

    # Verify execution event trace in SQLite
    events = fresh_store.get_browser_events(task.task_id)
    assert len(events) >= 3
    assert any(e["action"] in ("click", "type") for e in events)


# ==============================================================================
# 3. Dynamic DOM Mutation & Stale Target Recovery
# ==============================================================================

def test_stale_element_recovery(task_manager):
    """
    Verify that if the DOM mutates between decision and execution,
    the action validator flags requires_reobserve=True, and RecoveryManager
    schedules re-observation instead of blindly executing the stale reference.
    """
    analyzer = DOMAnalyzer()
    obs1 = analyzer.analyze_observation(PAGE_2_RESULTS, url="https://booking.example.com", title="Results")

    ctx = BrowserTaskContext(
        goal_id="g1",
        task_id="t_stale_01",
        browser_session_id="s1",
        goal="Select option",
        status=BrowserTaskStateEnum.OBSERVING,
        current_milestone="SELECT_OPTION",
    )

    # Plan action for an element ID that no longer exists
    stale_action = BrowserAction(action=BrowserActionType.CLICK, target="stale_element_id_999")

    validator = BrowserActionValidator()
    val_res = validator.validate_action(stale_action, obs1, ctx)

    # Must be invalid and flag re-observation
    assert val_res.is_valid is False
    assert val_res.requires_reobserve is True
    assert val_res.reason == "DOM_CHANGED_STALE_ELEMENT"

    # RecoveryManager must evaluate this as REOBSERVE_AND_REPLAN
    recovery_mgr = BrowserRecoveryManager()
    rec_decision = recovery_mgr.evaluate_recovery(ctx, stale_action, val_res.error, obs1)
    assert rec_decision.strategy == RecoveryStrategy.REOBSERVE_AND_REPLAN
    assert rec_decision.can_continue is True


# ==============================================================================
# 4. Target Disappearance & Re-observation Recovery
# ==============================================================================

def test_target_disappearance_and_recovery(task_manager):
    """
    Verify that when an expected target disappears, recovery tracks retries,
    re-evaluates with fresh observation, and does not loop infinitely.
    """
    ctx = BrowserTaskContext(
        goal_id="g1",
        task_id="t_disappear_01",
        browser_session_id="s1",
        goal="Book option",
        status=BrowserTaskStateEnum.RECOVERY,
        current_milestone="SELECT_OPTION",
    )

    recovery_mgr = BrowserRecoveryManager(max_retries_per_milestone=2)
    analyzer = DOMAnalyzer()
    obs = analyzer.analyze_observation("<html><body>Empty</body></html>", url="https://example.com")

    # Retry 1
    d1 = recovery_mgr.evaluate_recovery(ctx, None, "Target disappeared", obs)
    assert d1.can_continue is True

    # Retry 2
    d2 = recovery_mgr.evaluate_recovery(ctx, None, "Target disappeared", obs)
    assert d2.can_continue is True

    # Retry 3: Exceeds max retries (2) -> must fail gracefully
    d3 = recovery_mgr.evaluate_recovery(ctx, None, "Target disappeared", obs)
    assert d3.strategy == RecoveryStrategy.FAIL
    assert d3.can_continue is False


# ==============================================================================
# 5. PermissionManager Authoritative Enforcement on Payment
# ==============================================================================

def test_permission_manager_enforcement_on_payment():
    """
    Verify that sensitive financial operations cannot bypass PermissionManager.
    """
    perm_mgr = PermissionManager()
    validator = BrowserActionValidator(permission_manager=perm_mgr)

    ctx = BrowserTaskContext(
        goal_id="g1",
        task_id="t_perm_01",
        browser_session_id="s1",
        goal="Pay for ticket",
        status=BrowserTaskStateEnum.DECIDING,
        current_milestone="PAYMENT",
    )

    analyzer = DOMAnalyzer()
    obs = analyzer.analyze_observation(PAGE_5_PAYMENT, url="https://payment.example.com")

    # Attempt to click pay now
    action = BrowserAction(action=BrowserActionType.CLICK, target="btn_pay_now")
    val_res = validator.validate_action(action, obs, ctx)

    # Must require user confirmation and flag risk
    assert val_res.requires_user_confirmation is True
    assert val_res.risk_level in ("CONFIRMATION_REQUIRED", "DANGEROUS")


# ==============================================================================
# 6. Sensitive DOM Redaction & Context Builder Compactness
# ==============================================================================

def test_sensitive_dom_redaction_and_context_builder():
    """
    Verify that passwords, CVV, and sensitive fields are automatically redacted
    and not injected into the decision context.
    """
    analyzer = DOMAnalyzer()
    obs = analyzer.analyze_observation(PAGE_5_PAYMENT, url="https://payment.example.com", title="Payment")

    ctx = BrowserTaskContext(
        goal_id="g1",
        task_id="t_redact_01",
        browser_session_id="s1",
        goal="Complete payment",
        status=BrowserTaskStateEnum.OBSERVING,
        current_milestone="PAYMENT",
    )

    builder = BrowserContextBuilder()
    dec_ctx = builder.build(ctx, obs)

    # Check candidate elements: card_num and cvv must be marked redacted or sensitive
    for el in dec_ctx.candidate_elements:
        if "cvv" in el.get("name", "").lower() or "card" in el.get("name", "").lower():
            assert el["value"] in ("", "[REDACTED]")

    # Check forms: values of sensitive inputs must be [REDACTED]
    for form in dec_ctx.forms:
        for inp in form.get("inputs", []):
            if any(w in inp.get("name", "").lower() for w in ("card", "cvv", "password")):
                assert inp.get("value") == "[REDACTED]"


# ==============================================================================
# 7. WAITING_FOR_USER Correctness: User "Done" Rejection on Incomplete Payment
# ==============================================================================

def test_payment_waiting_for_user_verification_rejection(tmp_path):
    """
    User saying 'Done' MUST NOT be accepted as proof of payment if the browser
    is still on the payment page. BrowserObservation + verification must determine
    whether user action actually completed.
    """
    db_file = tmp_path / "test_user_rejection.db"
    store = TaskStateStore(str(db_file))
    mgr = BrowserTaskManager(state_store=store)

    task = mgr.create_task(
        goal="Book ticket",
        variables={"passenger": "Alice"},
        milestones=["SEARCH", "SELECT_OPTION", "PAYMENT", "CONFIRMATION"],
    )

    # Set test observation provider to payment page
    from capabilities.browser.observation_provider import TestBrowserObservationProvider
    mgr.observation_provider = TestBrowserObservationProvider(PAGE_5_PAYMENT, url="https://payment.example.com", title="Payment Gateway")
    task.current_milestone = "PAYMENT"
    task.transition_to(BrowserTaskStateEnum.OBSERVING)
    task.transition_to(BrowserTaskStateEnum.DECIDING)
    task.transition_to(BrowserTaskStateEnum.CHECKPOINT)
    mgr._create_checkpoint(task, "Reached payment gateway")
    task.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER)
    store.save_browser_task_context(task)

    # User says "Done", but the browser is STILL on the payment page!
    res = mgr.resume_task(task_id=task.task_id, user_input="Done")

    # Must reject false completion!
    assert res.verified is False
    assert res.error == "PaymentPending"

    # Reload from SQLite to ensure authoritative state remains WAITING_FOR_USER
    reloaded = store.load_browser_task_context(task.task_id)
    assert reloaded.status == BrowserTaskStateEnum.WAITING_FOR_USER
    assert reloaded.current_milestone == "PAYMENT"


# ==============================================================================
# 8. Unexpected Navigation Recovery Test
# ==============================================================================

def test_unexpected_navigation_before_execution_recovers(tmp_path):
    """
    When the browser unexpectedly navigates (e.g. from search results to login/auth)
    before an action is executed:
    1. Mid-cycle navigation is detected.
    2. Stale action is rejected (no blind click on stale target).
    3. Task enters RECOVERY.
    4. Browser is re-observed and current page is recalculated.
    5. Decision is rebuilt from the new observation.
    """
    db_file = tmp_path / "test_nav_recovery.db"
    store = TaskStateStore(str(db_file))
    mgr = BrowserTaskManager(state_store=store)

    task = mgr.create_task(
        goal="Search and select option",
        variables={"source": "Bengaluru", "destination": "Chennai"},
        milestones=["SEARCH", "SELECT_OPTION", "DETAILS"],
    )

    PAGE_AUTH = """
    <html>
      <head><title>Login Required</title></head>
      <body>
        <h2>Please Sign In</h2>
        <form action="/auth">
          <input type="text" id="username" name="username" placeholder="Username">
          <input type="password" id="password" name="password" placeholder="Password">
          <button id="btn_submit_login" type="submit">Sign In</button>
        </form>
      </body>
    </html>
    """

    current_env = [PAGE_2_RESULTS, "https://travel.example.com/results", "Results"]

    def mock_inspect():
        return (current_env[0], current_env[1], current_env[2])

    def mock_click(target, dom=None):
        # If this is called for the stale button on the results page, fail the test!
        assert "book_202" not in str(target), "Blind click executed on stale target after navigation!"
        return BrowserActionResult(action="click", success=True, verified=True)

    engine_mock = MagicMock()
    engine_mock.inspect_page = mock_inspect
    engine_mock.click = mock_click

    # Set initial milestone and observation to Results
    task.current_milestone = "SELECT_OPTION"
    task.transition_to(BrowserTaskStateEnum.OBSERVING)
    store.save_browser_task_context(task)

    # Hook decision engine to simulate mid-cycle navigation right after decision is made
    orig_decide = mgr.decision_engine.decide

    def decide_and_navigate(ctx):
        dec = orig_decide(ctx)
        # Simulate unexpected browser redirect to login right after decision
        current_env[0] = PAGE_AUTH
        current_env[1] = "https://auth.example.com/login"
        current_env[2] = "Login Required"
        return dec

    mgr.decision_engine.decide = decide_and_navigate

    # Run execution loop: must detect navigation, reject action, recover, and re-observe
    res = mgr.execute_task_loop(task, max_steps=2, engine=engine_mock)

    # Verify that the task handled recovery and re-observed the auth page
    reloaded = store.load_browser_task_context(task.task_id)
    assert reloaded.current_url == "https://auth.example.com/login"
    assert "auth" in reloaded.current_page_identity or reloaded.current_url.startswith("https://auth")
    # Verify no blind execution on stale element
    assert not any(a.get("target") == "btn_book_202" and a.get("success") for a in reloaded.recent_actions)


# ==============================================================================
# 9. SAM Restart / Persistence & Resumption Test
# ==============================================================================

def test_sam_restart_persistence_and_resume(tmp_path):
    """
    1. Create a browser task and complete milestones up to WAITING_FOR_USER.
    2. Persist to SQLite.
    3. Simulate complete SAM restart (fresh BrowserTaskManager instance).
    4. Reload task from SQLite and verify all context properties.
    5. User completes payment -> resume from persisted milestone.
    6. Complete workflow without restarting from the beginning.
    """
    db_file = tmp_path / "test_restart.db"
    store = TaskStateStore(str(db_file))
    mgr1 = BrowserTaskManager(state_store=store)

    task = mgr1.create_task(
        goal="Book train ticket",
        variables={"passenger": "Bob", "from": "Bengaluru", "to": "Chennai"},
        constraints={"travel_class": "AC"},
        milestones=["SEARCH", "SELECT_OPTION", "DETAILS", "REVIEW", "PAYMENT", "CONFIRMATION"],
    )

    # Fast forward through milestones
    task.advance_milestone("SELECT_OPTION")
    task.advance_milestone("DETAILS")
    task.advance_milestone("REVIEW")
    task.advance_milestone("PAYMENT")
    task.transition_to(BrowserTaskStateEnum.OBSERVING)
    task.transition_to(BrowserTaskStateEnum.DECIDING)
    task.transition_to(BrowserTaskStateEnum.CHECKPOINT)
    mgr1._create_checkpoint(task, "Waiting for user payment")
    task.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER)
    store.save_browser_task_context(task)

    task_id = task.task_id
    goal_id = task.goal_id

    # 3. Simulate COMPLETE SAM RESTART: create completely new manager and store connection
    del mgr1
    fresh_store = TaskStateStore(str(db_file))
    mgr2 = BrowserTaskManager(state_store=fresh_store)

    # 4. Reload from SQLite and verify all fields
    loaded = fresh_store.load_browser_task_context(task_id)
    assert loaded is not None
    assert loaded.task_id == task_id
    assert loaded.goal_id == goal_id
    assert loaded.current_milestone == "PAYMENT"
    assert "SEARCH" in loaded.completed_milestones
    assert "SELECT_OPTION" in loaded.completed_milestones
    assert loaded.status == BrowserTaskStateEnum.WAITING_FOR_USER
    assert loaded.variables["passenger"] == "Bob"
    assert loaded.constraints["travel_class"] == "AC"
    assert len(loaded.checkpoints) >= 1

    # 5. User completes payment on screen -> Confirmation page appears
    from capabilities.browser.observation_provider import TestBrowserObservationProvider
    mgr2.observation_provider = TestBrowserObservationProvider(PAGE_6_CONFIRMATION, url="https://booking.example.com/confirmation", title="Booking Confirmed")

    # 6. Resume task
    res = mgr2.resume_task(task_id=task_id, user_input="Done")

    # 7. Workflow succeeded without restarting from SEARCH
    assert res.verified is True
    reloaded = fresh_store.load_browser_task_context(task_id)
    assert reloaded.status == BrowserTaskStateEnum.SUCCEEDED
    # SEARCH was not re-executed
    assert reloaded.completed_milestones.count("SEARCH") == 1


# ==============================================================================
# 10. Multi-Tab Tracking and Isolation Test
# ==============================================================================

def test_multi_tab_tracking_and_isolation(tmp_path):
    """
    Test capturing secondary tabs, updating active_tab_id, and ensuring observations
    come from the correct active page.
    """
    db_file = tmp_path / "test_tabs.db"
    store = TaskStateStore(str(db_file))
    from capabilities.browser.observation_provider import TestBrowserObservationProvider
    mgr = BrowserTaskManager(state_store=store, observation_provider=TestBrowserObservationProvider())

    task = mgr.create_task(
        goal="Multi-tab checkout flow",
        milestones=["REVIEW", "PAYMENT"],
    )

    TAB1_HTML = "<html><head><title>Tab 1 Main</title></head><body><h1>Main Review</h1></body></html>"
    TAB2_HTML = "<html><head><title>Tab 2 Payment Gateway</title></head><body><h1>3D Secure Payment</h1></body></html>"

    # Register Tab 1 as main tab
    mgr.open_tab("tab_1", TAB1_HTML, "https://store.example.com/review", "Tab 1 Main")
    mgr.switch_tab(task, "tab_1")
    assert task.active_tab_id == "tab_1"

    # Register Tab 2 as popup 3D Secure payment tab
    mgr.open_tab("tab_2", TAB2_HTML, "https://securepay.example.com/verify", "Tab 2 Payment Gateway")
    mgr.switch_tab(task, "tab_2")
    assert task.active_tab_id == "tab_2"

    # Verify observation extracted from active tab 2
    html, url, title = mgr._get_page_content()
    assert url == "https://securepay.example.com/verify"
    assert title == "Tab 2 Payment Gateway"

    # Reload from SQLite to ensure active_tab_id is durably tracked
    reloaded = store.load_browser_task_context(task.task_id)
    assert reloaded.active_tab_id == "tab_2"


# ==============================================================================
# 11. Strict State Machine Invariants Test
# ==============================================================================

def test_strict_state_machine_transition_invariants():
    """
    Enforce:
    1. ACTING cannot directly become SUCCEEDED.
    2. ACTING must transition to VERIFYING.
    3. VERIFYING must transition to CHECKPOINT on success or RECOVERY on failure.
    4. CHECKPOINT transitions to SUCCEEDED or WAITING_FOR_USER.
    5. WAITING_FOR_USER must transition to OBSERVING on user resume.
    """
    ctx = BrowserTaskContext(
        goal_id="g1",
        task_id="t_strict",
        browser_session_id="s1",
        goal="Strict test",
        status=BrowserTaskStateEnum.ACTING,
    )

    # 1. ACTING -> SUCCEEDED is illegal!
    with pytest.raises(InvalidBrowserStateTransitionError):
        ctx.transition_to(BrowserTaskStateEnum.SUCCEEDED)

    # 2. ACTING -> WAITING_FOR_USER is illegal!
    with pytest.raises(InvalidBrowserStateTransitionError):
        ctx.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER)

    # 3. Valid chain: ACTING -> VERIFYING -> CHECKPOINT -> SUCCEEDED
    ctx.transition_to(BrowserTaskStateEnum.VERIFYING)
    assert ctx.status == BrowserTaskStateEnum.VERIFYING

    ctx.transition_to(BrowserTaskStateEnum.CHECKPOINT)
    assert ctx.status == BrowserTaskStateEnum.CHECKPOINT

    ctx.transition_to(BrowserTaskStateEnum.SUCCEEDED)
    assert ctx.status == BrowserTaskStateEnum.SUCCEEDED

