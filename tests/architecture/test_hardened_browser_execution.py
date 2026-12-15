"""
Phase 8: Hardened Browser Automation Architecture & Verification Tests.
tests/architecture/test_hardened_browser_execution.py

Verifies all invariants of Phase 8:
1. BrowserTaskManager remains the ONLY production browser execution authority.
2. The exact 9-step execution loop is executed and logged in sequential order:
   OBSERVE -> CONTEXT -> DECIDE -> VALIDATE -> ACT -> WAIT -> RE-OBSERVE -> VERIFY -> CHECKPOINT
3. Decision order: Deterministic -> Laya -> Large External LLM
4. DOM/accessibility & semantic locators (no vision for ordinary HTML controls, no PyAutoGUI)
5. Observation-scoped element IDs (rejection of invented or stale IDs)
6. Single authoritative browser session (CDP attachment, no silent second Chrome launch)
7. Tool success != Goal success (verified browser state determines goal outcome)
8. Task persistence across dynamic loading, waits, user gates, recovery, page transitions, tab changes.
"""

import time
import logging
import pytest
from unittest.mock import MagicMock, patch

from contracts.browser import (
    BrowserTaskContext,
    BrowserObservation,
    BrowserInteractiveElement,
    BrowserAction,
    BrowserActionType,
    BrowserActionResult,
    BrowserDecision,
    BrowserTaskStateEnum,
    BrowserTaskResult,
    PageInteractionMode,
)
from capabilities.browser.task_manager import BrowserTaskManager, get_browser_task_manager
from capabilities.browser.decision_engine import (
    BrowserDecisionEngine,
    DeterministicDecisionProvider,
    LayaDecisionProvider,
    LLMDecisionProvider,
    DecisionProvider,
)
from capabilities.browser.validator import BrowserActionValidator, ValidationResult
from capabilities.browser.verification import BrowserVerifier
from capabilities.browser.automation_session import get_session_registry
from persistence.task_state_store import get_task_state_store


# =========================================================================
# Substrates & Fixtures
# =========================================================================

class MockInteractiveSubstrate:
    """Mock substrate that tracks steps, HTML states, and executed actions."""
    def __init__(self, step_pages=None):
        self.step_pages = list(step_pages or [])
        self.call_idx = 0
        self.current_url = "https://travel.example.com/search"
        self.current_title = "Travel Search"
        self.executed_actions = []

    def get_content(self, *args, **kwargs):
        if self.call_idx < len(self.step_pages):
            html = self.step_pages[self.call_idx]
        elif self.step_pages:
            html = self.step_pages[-1]
        else:
            html = "<html><body>Blank</body></html>"
        self.call_idx += 1
        return html, self.current_url, self.current_title

    def execute_action(self, action, obs=None):
        self.executed_actions.append(action)
        return BrowserActionResult(
            action=action.action.value if hasattr(action.action, "value") else str(action.action),
            success=True,
            verified=True,
        )


@pytest.fixture
def clean_tm():
    """Provides an isolated BrowserTaskManager with clean in-memory state."""
    from capabilities.browser.observation_provider import TestBrowserObservationProvider
    tm = BrowserTaskManager(observation_provider=TestBrowserObservationProvider())
    return tm



# =========================================================================
# 1. Exact 9-Step Closed Loop Logging Verification
# =========================================================================

def test_hardened_browser_nine_step_loop_logged_in_order(clean_tm, caplog):
    """
    Test 1: Verify the complete 9-step loop executes and logs in strict sequential order:
    OBSERVE -> CONTEXT -> DECIDE -> VALIDATE -> ACT -> WAIT -> RE-OBSERVE -> VERIFY -> CHECKPOINT
    """
    caplog.set_level(logging.INFO)

    step1_html = """
    <html><body>
      <label for="from_id">From</label>
      <input id="from_id" name="From" value="" />
      <button id="search_btn">Search</button>
    </body></html>
    """
    step2_html = """
    <html><body>
      <label for="from_id">From</label>
      <input id="from_id" name="From" value="Hyderabad" />
      <button id="search_btn">Search</button>
    </body></html>
    """

    substrate = MockInteractiveSubstrate([step1_html, step1_html, step2_html, step2_html])

    ctx = clean_tm.create_task(
        goal="Search buses from Hyderabad",
        variables={"from": "Hyderabad"},
        milestones=["SET_ORIGIN", "SUBMIT_SEARCH"],
    )

    with patch.object(clean_tm, "_get_page_content", side_effect=substrate.get_content):
        result = clean_tm.execute_task_loop(ctx, max_steps=1, engine=substrate)

    # Collect logged BROWSER_LOOP messages
    loop_logs = [r.message for r in caplog.records if "[BROWSER_LOOP]" in r.message]
    full_text = "\n".join(loop_logs)

    # Invariants: All 9 stages must be logged
    assert "OBSERVE" in full_text
    assert "CONTEXT" in full_text
    assert "DECIDE" in full_text
    assert "VALIDATE" in full_text
    assert "ACT" in full_text
    assert "WAIT" in full_text
    assert "RE-OBSERVE" in full_text or "RE_OBSERVE" in full_text
    assert "VERIFY" in full_text
    assert "CHECKPOINT" in full_text

    # Extract sequential order of the 9 stages
    stages = ["OBSERVE", "CONTEXT", "DECIDE", "VALIDATE", "ACT", "WAIT", "RE-OBSERVE", "VERIFY", "CHECKPOINT"]
    indices = []
    for stage in stages:
        alt_stage = "RE_OBSERVE" if stage == "RE-OBSERVE" else stage
        idx = -1
        for i, line in enumerate(loop_logs):
            if f"[BROWSER_LOOP] {stage}" in line or f"[BROWSER_LOOP] {alt_stage}" in line:
                idx = i
                break
        assert idx != -1, f"Stage {stage} was not found in [BROWSER_LOOP] logs: {loop_logs}"
        indices.append(idx)

    # Verify strictly monotonic order
    for i in range(len(indices) - 1):
        assert indices[i] < indices[i + 1], (
            f"Stage {stages[i]} (log index {indices[i]}) occurred after or at same index as {stages[i+1]} (log index {indices[i+1]})"
        )


# =========================================================================
# 2. Decision Order: Deterministic -> Laya -> Large External LLM
# =========================================================================

def test_decision_order_deterministic_first(clean_tm):
    """
    Test 2A: Deterministic provider takes precedence when it can make a decision.
    """
    engine = BrowserDecisionEngine()
    assert isinstance(engine.providers[0], DeterministicDecisionProvider)
    assert isinstance(engine.providers[1], LayaDecisionProvider)

    # Context with known form element matching deterministic rules
    ctx = MagicMock()
    ctx.goal = "Search buses from Pune"
    ctx.current_milestone = "SEARCH"
    ctx.page_type = "search"
    ctx.current_url = "https://example.com/search"
    ctx.candidate_elements = [
        {"id": "obs_1_e1", "role": "textbox", "name": "From", "value": "", "enabled": True},
    ]
    ctx.relevant_variables = {"from": "Pune"}
    ctx.user_constraints = {}
    ctx.recent_actions = []

    dec = engine.decide(ctx)
    assert dec is not None
    assert dec.action_type == BrowserActionType.TYPE
    assert dec.target_id == "obs_1_e1"
    assert dec.value == "Pune"


def test_decision_order_falls_back_to_laya_when_deterministic_yields():
    """
    Test 2B: Laya is evaluated when DeterministicDecisionProvider returns None.
    """
    mock_laya = MagicMock(spec=DecisionProvider)
    mock_laya.name = "laya"
    mock_laya.decide.return_value = BrowserDecision(
        decision="ACT",
        action_type=BrowserActionType.CLICK,
        target_id="obs_1_e99",
        confidence=0.92,
        reason="Laya selected specialized action target",
    )

    engine = BrowserDecisionEngine(providers=[
        DeterministicDecisionProvider(),
        mock_laya,
        LLMDecisionProvider(),
    ])

    # Unhandled milestone for deterministic provider
    ctx = MagicMock()
    ctx.goal = "Perform custom workflow"
    ctx.current_milestone = "CUSTOM_NON_DETERMINISTIC"
    ctx.page_type = "custom_dashboard"
    ctx.current_url = "https://example.com/dashboard"
    ctx.candidate_elements = [
        {"id": "obs_1_e99", "role": "button", "name": "Special Feature", "enabled": True},
    ]
    ctx.relevant_variables = {}
    ctx.user_constraints = {}
    ctx.recent_actions = []

    dec = engine.decide(ctx)
    assert dec is not None
    assert dec.target_id == "obs_1_e99"
    assert dec.confidence == 0.92
    mock_laya.decide.assert_called_once()


def test_decision_order_escalates_to_large_llm_when_laya_confidence_is_low():
    """
    Test 2C: Escalates to Large LLM when Laya returns None (low confidence or unsupported).
    """
    mock_laya = MagicMock(spec=DecisionProvider)
    mock_laya.name = "laya"
    mock_laya.decide.return_value = None  # Laya yields / low confidence

    mock_llm = MagicMock(spec=DecisionProvider)
    mock_llm.name = "large_llm"
    mock_llm.decide.return_value = BrowserDecision(
        decision="ACT",
        action_type=BrowserActionType.CLICK,
        target_id="obs_1_e5",
        confidence=0.88,
        reason="LLM parsed complex natural language instruction",
    )

    engine = BrowserDecisionEngine(providers=[
        DeterministicDecisionProvider(),
        mock_laya,
        mock_llm,
    ])

    ctx = MagicMock()
    ctx.goal = "Ambiguous natural language choice"
    ctx.current_milestone = "ARBITRARY_STEP"
    ctx.page_type = "portal"
    ctx.current_url = "https://example.com/portal"
    ctx.candidate_elements = [
        {"id": "obs_1_e5", "role": "button", "name": "Proceed", "enabled": True},
    ]
    ctx.relevant_variables = {}
    ctx.user_constraints = {}
    ctx.recent_actions = []

    dec = engine.decide(ctx)
    assert dec.target_id == "obs_1_e5"
    mock_laya.decide.assert_called_once()
    mock_llm.decide.assert_called_once()


# =========================================================================
# 3. Observation-Scoped Element IDs & Rejection of Invented / Stale Selectors
# =========================================================================

def test_observation_scoped_element_id_assignment(clean_tm):
    """
    Test 3A: DOMAnalyzer scopes element IDs with the active observation ID (e.g. obs_1_e1).
    """
    html = """
    <html><body>
      <input id="origin" name="origin" value="" />
      <button id="search">Search</button>
    </body></html>
    """
    obs = clean_tm.dom_analyzer.analyze_observation(html, url="https://example.com", title="Test", obs_id="obs_1")
    assert obs.observation_id == "obs_1"
    for el in obs.interactive_elements:
        assert el.element_id.startswith("obs_1_")


def test_rejection_of_stale_element_id_from_prior_observation():
    """
    Test 3B: Action referencing an element ID from an earlier observation is rejected.
    """
    validator = BrowserActionValidator()
    ctx = BrowserTaskContext(goal="Book Ticket")

    # Current observation is obs_2
    obs2 = BrowserObservation(
        url="https://booking.com/search",
        title="Search",
        observation_id="obs_2",
        interactive_elements=[
            BrowserInteractiveElement(element_id="obs_2_e1", tag="input", name="From", visible=True, enabled=True),
        ]
    )

    # Action mistakenly references obs_1_e1
    action = BrowserAction(
        action=BrowserActionType.TYPE,
        target="obs_1_e1",
        value="Delhi",
    )

    val_res = validator.validate_action(action, obs2, ctx)
    assert val_res.is_valid is False
    assert val_res.requires_reobserve is True
    assert val_res.reason == "DOM_CHANGED_STALE_ELEMENT"


def test_rejection_of_invented_selectors_and_ids():
    """
    Test 3C: Arbitrary CSS, XPath, or unobserved element IDs are strictly rejected.
    """
    validator = BrowserActionValidator()
    ctx = BrowserTaskContext(goal="Book Ticket")

    obs = BrowserObservation(
        url="https://booking.com/search",
        title="Search",
        observation_id="obs_1",
        interactive_elements=[
            BrowserInteractiveElement(element_id="obs_1_e1", tag="input", name="From", visible=True, enabled=True),
        ]
    )

    # Raw XPath or arbitrary code
    xpath_action = BrowserAction(
        action=BrowserActionType.CLICK,
        target="//button[@id='fake_xpath']",
    )
    res_xpath = validator.validate_action(xpath_action, obs, ctx)
    assert res_xpath.is_valid is False
    assert res_xpath.reason == "ARBITRARY_CODE_REJECTED"

    # Invented element ID
    invented_action = BrowserAction(
        action=BrowserActionType.CLICK,
        target="non_existent_element_999",
    )
    res_invented = validator.validate_action(invented_action, obs, ctx)
    assert res_invented.is_valid is False
    assert res_invented.requires_reobserve is True


# =========================================================================
# 4. Single Authoritative Browser Session & Chrome CDP Attachment
# =========================================================================

def _attach_trusted_tcl(tm: BrowserTaskManager) -> None:
    """Binds a trusted ToolCallingLayer onto BrowserTaskManager for live-authority tests."""
    from bootstrap.capabilities import create_default_tool_registry
    from execution.tools.calling_layer import ToolCallingLayer
    from security.permission_manager import PermissionManager
    from security.approval_manager import ApprovalManager
    from security.capability import CapabilitySigner
    db_path = getattr(tm.state_store, "db_path", ":memory:")
    tcl = ToolCallingLayer(
        registry=create_default_tool_registry(),
        permission_manager=PermissionManager(),
        approval_manager=ApprovalManager(db_path=db_path, process_instance_id="test_cdp_attach"),
        capability_signer=CapabilitySigner(process_instance_id="test_cdp_attach"),
        task_store=tm.state_store,
    )
    tm.set_tool_calling_layer(tcl)


def test_existing_chrome_without_cdp_fails_explicitly_no_silent_second_launch(clean_tm):
    """
    Test 4A: When existing Chrome is running without CDP, BrowserTaskManager fails explicitly
    with NoUsableCDPSession and REFUSES to launch a second Chrome.
    """
    from capabilities.browser.observation_provider import RealBrowserObservationProvider
    clean_tm.observation_provider = RealBrowserObservationProvider()
    _attach_trusted_tcl(clean_tm)
    ctx = clean_tm.create_task(
        goal="Check train schedules",
        variables={"url": "https://irctc.co.in", "attachment_policy": "ATTACH_EXISTING_ONLY"},
    )

    with patch("capabilities.browser.drivers.chrome_cdp_manager._probe_cdp", return_value=None), \
         patch("capabilities.browser.drivers.chrome_cdp_manager._is_chrome_running", return_value=True), \
         patch("capabilities.browser.drivers.chrome_cdp_manager._launch_chrome_with_cdp") as mock_launch:

        res = clean_tm.execute_task_loop(ctx, max_steps=1)

        # Invariant: Never silently launch a second Chrome!
        mock_launch.assert_not_called()
        assert res.verified is False
        assert res.error == "NoUsableCDPSession"
        assert ctx.status == BrowserTaskStateEnum.FAILED


def test_existing_chrome_with_cdp_attaches_to_authoritative_session(clean_tm):
    """
    Test 4B: When existing Chrome exposes CDP, BrowserTaskManager attaches to it.
    """
    ctx = clean_tm.create_task(goal="Open travel page", variables={"url": "https://travel.example.com"})

    mock_page = MagicMock()
    mock_page.url = "https://travel.example.com"
    mock_page.title.return_value = "Travel"
    mock_page.content.return_value = "<html><head><title>Travel</title></head><body>Confirmation</body></html>"

    from capabilities.browser.observation_provider import RealBrowserObservationProvider
    clean_tm.observation_provider = RealBrowserObservationProvider()
    _attach_trusted_tcl(clean_tm)

    mock_controller = MagicMock()
    mock_controller._started = False
    mock_controller.start.side_effect = lambda *a, **kw: setattr(mock_controller, "_started", True) or True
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

    mock_obs = BrowserObservation(
        url="https://travel.example.com",
        title="Travel",
        observation_id="obs_1",
        page_type="confirmation",
        interactive_elements=[],
        semantic_dom=MagicMock(),
        fingerprint="fp1",
        page_identity="travel",
    )

    with patch("capabilities.browser.drivers.chrome_cdp_manager._probe_cdp", return_value=[{"type": "page", "url": "https://travel.example.com"}]), \
         patch("capabilities.browser.drivers.controller.BrowserController.get", return_value=mock_controller), \
         patch.object(clean_tm, "observe", return_value=mock_obs):

        res = clean_tm.execute_task_loop(ctx, max_steps=1)

        # Playwright controller attached
        mock_controller.start.assert_called_once()
        assert res.error != "NoUsableCDPSession"
        session = get_session_registry().get_session_for_task(ctx.task_id)
        assert session is not None
        assert session.browser is not None


# =========================================================================
# 5. Tool Success != Goal Success (Verified Browser State)
# =========================================================================

def test_tool_success_does_not_equal_goal_success():
    """
    Test 5A: Even if driver returns success=True, verification fails if the DOM value
    does not match the expected state.
    """
    action = BrowserAction(
        action=BrowserActionType.TYPE,
        target="obs_1_e1",
        value="Bengaluru",
    )
    pre_obs = BrowserObservation(
        url="https://booking.com",
        title="Booking",
        observation_id="obs_1",
        interactive_elements=[
            BrowserInteractiveElement(element_id="obs_1_e1", tag="input", name="From", value=""),
        ]
    )
    # Post observation where input field value did NOT actually change in the DOM
    post_obs = BrowserObservation(
        url="https://booking.com",
        title="Booking",
        observation_id="obs_1_post",
        interactive_elements=[
            BrowserInteractiveElement(element_id="obs_1_e1", tag="input", name="From", value=""),
        ]
    )
    # Driver reports success=True
    driver_res = BrowserActionResult(action="type", success=True)

    verified, msg, details = BrowserVerifier.verify_action_outcome(
        action, pre_obs, post_obs, driver_res
    )

    # Invariant: Driver success != Goal success! Verification must detect the failure.
    assert verified is False
    assert "Value mismatch" in msg


def test_goal_success_requires_verified_state_not_driver_status(clean_tm):
    """
    Test 5B: Full task only marks SUCCEEDED when the goal verification criteria are met.
    """
    step1_html = """<html><body><input id="q" name="q" value="" /><button id="s">Search</button></body></html>"""
    step2_html = """<html><body><h1>Search Results</h1><div class="result">Bus 101</div></body></html>"""

    substrate = MockInteractiveSubstrate([step1_html, step1_html, step2_html, step2_html])

    ctx = clean_tm.create_task(
        goal="Search buses",
        variables={"query": "Hyderabad to Tirupati"},
        milestones=["SEARCH", "RESULTS"],
    )

    with patch.object(clean_tm, "_get_page_content", side_effect=substrate.get_content):
        # Step 1: Types into input -> SEARCH milestone not complete yet
        res = clean_tm.step(ctx, engine=substrate)
        assert res.verified is False  # Task as a whole is not verified yet
        assert ctx.status != BrowserTaskStateEnum.SUCCEEDED


# =========================================================================
# 6. Task Persistence Across Resiliency Scenarios
# =========================================================================

def test_task_persists_through_user_gate_and_rejects_done_without_verification(clean_tm):
    """
    Test 6A: User saying 'Done' on a payment gate is rejected if browser state is still on payment.
    Accepted only when verified on confirmation screen.
    """
    ctx = clean_tm.create_task(
        goal="Book ticket",
        milestones=["PAYMENT", "CONFIRMATION"],
    )
    ctx.status = BrowserTaskStateEnum.WAITING_FOR_USER
    clean_tm.state_store.save_browser_task_context(ctx)

    payment_html = """<html><body><h1>Payment Gateway</h1><button>Pay Now</button></body></html>"""
    confirmation_html = """<html><body><h1>Booking Confirmed</h1><p>PNR: AB12345</p></body></html>"""

    # 1. User says "Done" while still on payment page -> REJECTED
    with patch.object(clean_tm, "_get_page_content", return_value=(payment_html, "https://pay.com", "Payment")):
        res_reject = clean_tm.resume_task(ctx.task_id, user_input="Done")
        assert res_reject.verified is False
        assert res_reject.error == "PaymentPending"
        assert clean_tm.get_task(ctx.task_id).status == BrowserTaskStateEnum.WAITING_FOR_USER

    # 2. User completes payment -> Confirmation page verified -> ADVANCED
    with patch.object(clean_tm, "_get_page_content", return_value=(confirmation_html, "https://pay.com/confirmed", "Confirmation")):
        res_success = clean_tm.resume_task(ctx.task_id, user_input="Done")
        assert res_success.verified is True
        assert clean_tm.get_task(ctx.task_id).status == BrowserTaskStateEnum.SUCCEEDED


def test_task_persists_through_tab_changes(clean_tm):
    """
    Test 6B: Tab changes update active_tab_id and isolate page contexts.
    """
    ctx = clean_tm.create_task(goal="Multi-tab test")
    initial_tab = ctx.active_tab_id

    # Register new popup tab
    clean_tm.open_tab("tab_popup_1", "<html><body>Popup Content</body></html>", "https://popup.com", "Popup")

    # Switch to popup tab
    switched = clean_tm.switch_tab(ctx, "tab_popup_1")
    assert switched is True
    assert ctx.active_tab_id == "tab_popup_1"

    # Observation on popup tab
    obs = clean_tm.observe(ctx, step=1)
    assert obs.url == "https://popup.com"
    assert obs.title == "Popup"

    # Switch back to initial task tab
    clean_tm.open_tab(initial_tab, "<html><body>Main Content</body></html>", "https://main.com", "Main")
    switched_back = clean_tm.switch_tab(ctx, initial_tab)
    assert switched_back is True
    assert ctx.active_tab_id == initial_tab


def test_task_recovery_updates_context_before_retry(clean_tm):
    """
    Test 6C: Recovery manager updates context and allows re-observation on failure.
    """
    ctx = clean_tm.create_task(
        goal="Recover from transient mismatch",
        milestones=["SEARCH"],
    )
    ctx.transition_to(BrowserTaskStateEnum.PLANNING)
    ctx.transition_to(BrowserTaskStateEnum.OBSERVING)
    ctx.transition_to(BrowserTaskStateEnum.RECOVERY, reason="Stale element")

    action = BrowserAction(action=BrowserActionType.CLICK, target="obs_1_e1")
    obs = BrowserObservation(url="https://test.com", title="Test", observation_id="obs_1")

    # Trigger recovery evaluation
    rec_dec = clean_tm.recovery_manager.evaluate_recovery(ctx, action, "Stale element", obs)
    assert rec_dec.can_continue is True
    assert ctx.status == BrowserTaskStateEnum.RECOVERY
    assert "last_error" in ctx.recovery_state
    assert "SEARCH_retries" in ctx.recovery_state
    assert ctx.recovery_state["last_error"] == "Stale element"
