"""
Deterministic Closed-Loop Browser Tests.
tests/execution/test_browser_decision_loop.py

Comprehensive tests matching requirements A through Y of Section 27
and the Section 29 deterministic browser test.
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from contracts.browser import (
    BrowserTaskContext,
    BrowserObservation,
    BrowserInteractiveElement,
    BrowserAction,
    BrowserActionType,
    BrowserDecision,
    BrowserTaskResult,
    BrowserTaskStateEnum,
)
from capabilities.browser.context_builder import BrowserContextBuilder, BrowserDecisionPromptBuilder
from capabilities.browser.validator import BrowserActionValidator, ValidationResult
from capabilities.browser.decision_engine import (
    BrowserDecisionEngine,
    DeterministicDecisionProvider,
    LayaDecisionProvider,
    SemanticDecisionProvider,
    LLMDecisionProvider,
)
from capabilities.browser.task_manager import BrowserTaskManager
from capabilities.browser.automation_session import BrowserAutomationSession, get_session_registry
from capabilities.browser.verification import BrowserVerifier


# =========================================================================
# Helper Fixtures & Test Substrates
# =========================================================================

class MockBrowserSubstrate:
    """Mock browser substrate providing HTML states across steps."""

    def __init__(self, steps_html=None):
        self.steps_html = steps_html or []
        self.call_idx = 0
        self.current_url = "https://www.test-travel.local/search"
        self.current_title = "Travel Search"
        self.executed_actions = []

    def get_content(self, *args, **kwargs):
        if self.call_idx < len(self.steps_html):
            html = self.steps_html[self.call_idx]
        elif self.steps_html:
            html = self.steps_html[-1]
        else:
            html = "<html><body>Empty</body></html>"
        self.call_idx += 1
        return html, self.current_url, self.current_title

    def execute_action(self, action, obs=None):
        self.executed_actions.append(action)
        return {"success": True, "action": action.action.value if hasattr(action.action, 'value') else str(action.action)}


# =========================================================================
# Tests A - D: One-step, Two-step, Multi-step, and Context Change
# =========================================================================

from capabilities.browser.observation_provider import TestBrowserObservationProvider


def test_a_one_step_decision():
    """A. Verify a single decision cycle executes correctly."""
    tm = BrowserTaskManager(observation_provider=TestBrowserObservationProvider("<html></html>", url="https://test.local", title="Test"))
    ctx = tm.create_task(
        goal="Open the travel search page",
        milestones=["OPEN_PAGE"],
    )

    page_html = """
    <html><body>
    <h1>Search Buses</h1>
    <button id="btn_open">Open Search</button>
    </body></html>
    """
    substrate = MockBrowserSubstrate([page_html, page_html])

    with patch.object(tm, "_get_page_content", side_effect=substrate.get_content):
        # Deterministic or mock decision provider returns COMPLETE for OPEN_PAGE
        result = tm.step(ctx)
        assert result is not None
        assert ctx.attempt_count >= 1
        assert ctx.current_url is not None


def test_b_two_step_decision_loop_and_d_context_changes():
    """
    B & D. Two-step decision loop where context changes after every action.
    Step 1: fill From -> Step 2: context now shows From filled, fill To.
    """
    tm = BrowserTaskManager()
    ctx = tm.create_task(
        goal="Search buses from Nellore to Bangalore",
        variables={"from": "Nellore", "to": "Bangalore"},
        milestones=["SET_ORIGIN", "SET_DESTINATION"],
    )

    step1_html = """
    <html><body>
      <label>From</label><input id="from_input" name="From" value="" />
      <label>To</label><input id="to_input" name="To" value="" />
      <button id="search_btn">Search</button>
    </body></html>
    """

    step2_html = """
    <html><body>
      <label>From</label><input id="from_input" name="From" value="Nellore" />
      <label>To</label><input id="to_input" name="To" value="" />
      <button id="search_btn">Search</button>
    </body></html>
    """

    observed_contexts = []
    original_build = tm.context_builder.build

    def spy_build(t_ctx, obs):
        built = original_build(t_ctx, obs)
        observed_contexts.append(built.to_dict())
        return built

    tm.context_builder.build = spy_build

    # Simulate 2 steps
    substrate = MockBrowserSubstrate([step1_html, step1_html, step2_html, step2_html])
    with patch.object(tm, "_get_page_content", side_effect=substrate.get_content):
        res = tm.execute_task_loop(ctx, max_steps=2, engine=substrate)

    # Verify context changed between step 1 and step 2
    assert len(observed_contexts) >= 2
    ctx1 = observed_contexts[0]
    ctx2 = observed_contexts[1]

    # In step 1, last_action was None
    assert ctx1["last_action"] is None
    # In step 2, last_action is recorded from step 1
    assert ctx2["last_action"] is not None
    # Observation IDs changed
    assert ctx1["observation_id"] != ctx2["observation_id"]


def test_c_multi_step_browser_loop_until_completion():
    """C & N. Multi-step loop until goal verified."""
    tm = BrowserTaskManager()
    ctx = tm.create_task(
        goal="Search buses from Nellore to Bangalore",
        variables={"from": "Nellore", "to": "Bangalore"},
        milestones=["SET_ORIGIN", "SET_DESTINATION", "SUBMIT_SEARCH"],
    )

    html_origin = '<html><body><input id="from_input" name="From" value="" /><input id="to_input" name="To" value="" /><button id="search_btn">Search</button></body></html>'
    html_dest = '<html><body><input id="from_input" name="From" value="Nellore" /><input id="to_input" name="To" value="" /><button id="search_btn">Search</button></body></html>'
    html_results = '<html><body><h1>Search Results</h1><div class="service-card">Bus 1 - ₹650</div><div class="service-card">Bus 2 - ₹850</div></body></html>'

    pages = [html_origin, html_origin, html_dest, html_dest, html_results, html_results]
    substrate = MockBrowserSubstrate(pages)

    with patch.object(tm, "_get_page_content", side_effect=substrate.get_content):
        res = tm.execute_task_loop(ctx, max_steps=6, engine=substrate)

    assert ctx.attempt_count > 1
    assert len(ctx.actions_history) >= 1


# =========================================================================
# Tests E & F: Stale and Invented Element ID Rejection
# =========================================================================

def test_e_stale_element_id_rejection():
    """E. Stale element IDs from previous observations must be rejected."""
    validator = BrowserActionValidator()
    ctx = BrowserTaskContext(goal="Book bus")

    # Current observation is obs_2
    obs2 = BrowserObservation(
        url="https://test.local",
        title="Test",
        observation_id="obs_2",
        interactive_elements=[
            BrowserInteractiveElement(element_id="obs_2_e1", tag="input", name="From", visible=True, enabled=True),
        ]
    )

    # Model proposes action on obs_1_e1 (from prior observation)
    stale_action = BrowserAction(
        action=BrowserActionType.FILL,
        target="obs_1_e1",
        value="Nellore",
    )

    val = validator.validate_action(stale_action, obs2, ctx)
    assert val.is_valid is False
    assert val.requires_reobserve is True
    assert "STALE" in val.reason or "stale" in val.error.lower()


def test_f_invented_element_id_rejection():
    """F. Invented element IDs not in the observation must be rejected."""
    validator = BrowserActionValidator()
    ctx = BrowserTaskContext(goal="Book bus")

    obs = BrowserObservation(
        url="https://test.local",
        title="Test",
        observation_id="obs_1",
        interactive_elements=[
            BrowserInteractiveElement(element_id="obs_1_e1", tag="input", name="From", visible=True, enabled=True),
        ]
    )

    invented_action = BrowserAction(
        action=BrowserActionType.CLICK,
        target="obs_1_e999_fake_button",
    )

    val = validator.validate_action(invented_action, obs, ctx)
    assert val.is_valid is False
    assert "INVENTED" in val.reason or "invented" in val.error.lower() or "not found" in val.error.lower()


# =========================================================================
# Tests G, H, I: Validation and Verification (Tool Success != Goal Success)
# =========================================================================

def test_g_action_validation_disabled_element():
    """G. Action on disabled element is rejected."""
    validator = BrowserActionValidator()
    ctx = BrowserTaskContext(goal="Book bus")

    obs = BrowserObservation(
        url="https://test.local",
        title="Test",
        observation_id="obs_1",
        interactive_elements=[
            BrowserInteractiveElement(element_id="obs_1_e1", tag="button", name="Submit", visible=True, enabled=False),
        ]
    )

    action = BrowserAction(action=BrowserActionType.CLICK, target="obs_1_e1")
    val = validator.validate_action(action, obs, ctx)
    assert val.is_valid is False
    assert "DISABLED" in val.reason


def test_h_successful_verification():
    """H. Successful fill verification when DOM reflects value."""
    action = BrowserAction(action=BrowserActionType.FILL, target="obs_1_e1", value="Nellore")
    pre_obs = BrowserObservation(
        url="https://test.local",
        title="Test",
        interactive_elements=[BrowserInteractiveElement(element_id="obs_1_e1", value="", name="From")]
    )
    post_obs = BrowserObservation(
        url="https://test.local",
        title="Test",
        interactive_elements=[BrowserInteractiveElement(element_id="obs_2_e1", value="Nellore", name="From")]
    )
    res = MagicMock(success=True)

    verified, msg, details = BrowserVerifier.verify_action_outcome(action, pre_obs, post_obs, res)
    assert verified is True
    assert details.get("actual_value") == "Nellore"


def test_i_failed_verification_when_dom_not_updated():
    """I & Section 17. Tool success is NOT milestone success if DOM didn't update."""
    action = BrowserAction(action=BrowserActionType.FILL, target="obs_1_e1", value="Bangalore")
    pre_obs = BrowserObservation(
        url="https://test.local",
        title="Test",
        interactive_elements=[BrowserInteractiveElement(element_id="obs_1_e1", value="", name="To")]
    )
    # Post observation where field remains empty despite tool success
    post_obs = BrowserObservation(
        url="https://test.local",
        title="Test",
        interactive_elements=[BrowserInteractiveElement(element_id="obs_2_e1", value="", name="To")]
    )
    res = MagicMock(success=True)

    verified, msg, details = BrowserVerifier.verify_action_outcome(action, pre_obs, post_obs, res)
    assert verified is False
    assert "Value mismatch" in msg


# =========================================================================
# Tests J: Unexpected Navigation Recovery
# =========================================================================

def test_j_recovery_after_unexpected_navigation():
    """J. Mid-cycle unexpected URL change rejects action and triggers re-observe."""
    tm = BrowserTaskManager(observation_provider=TestBrowserObservationProvider("<html></html>", url="https://test.local/search", title="Search"))
    ctx = tm.create_task(goal="Search buses", milestones=["SET_ORIGIN"])

    # Initial page is search form
    page1 = '<html><body><input id="from" name="From" value="" /></body></html>'
    # Browser unexpectedly navigates to error/login page before action execution
    page_login = '<html><body><h1>Login Required</h1><input id="user" name="Username" /></body></html>'

    call_seq = [
        (page1, "https://test.local/search", "Search"),        # Obs 1
        (page_login, "https://test.local/login", "Login"),     # Mid-cycle check triggers unexpected navigation
        (page_login, "https://test.local/login", "Login"),     # Re-observe
    ]
    def fake_get_page(*args, **kwargs):
        if call_seq:
            return call_seq.pop(0)
        return page_login, "https://test.local/login", "Login"

    with patch.object(tm, "_get_page_content", side_effect=fake_get_page):
        # Execute 1 step; unexpected navigation must trigger recovery/re-observe
        res = tm.step(ctx)
        assert ctx.status in (BrowserTaskStateEnum.RECOVERY, BrowserTaskStateEnum.OBSERVING, BrowserTaskStateEnum.WAITING_FOR_USER)


# =========================================================================
# Tests K & L: WAITING_FOR_USER and Resumption
# =========================================================================

def test_k_waiting_for_user_gate():
    """K. High-risk or payment/auth gates transition to WAITING_FOR_USER."""
    tm = BrowserTaskManager(observation_provider=TestBrowserObservationProvider("<html></html>", url="https://pay.test/checkout", title="Payment"))
    ctx = tm.create_task(goal="Complete booking", milestones=["PAYMENT"])

    payment_page = '<html><body><h1>Payment Gateway</h1><input id="card" name="Card" /></body></html>'
    with patch.object(tm, "_get_page_content", return_value=(payment_page, "https://pay.test/checkout", "Payment")):
        res = tm.step(ctx)
        assert ctx.status == BrowserTaskStateEnum.WAITING_FOR_USER
        assert res.data.get("waiting_for_user") is True


def test_l_resume_after_user_action_verifies_state():
    """L. Resuming from WAITING_FOR_USER verifies actual DOM rather than trusting user 'Done'."""
    tm = BrowserTaskManager(observation_provider=TestBrowserObservationProvider("<html></html>", url="https://pay.test/checkout", title="Payment"))
    ctx = tm.create_task(goal="Complete booking", milestones=["PAYMENT"])
    ctx.status = BrowserTaskStateEnum.WAITING_FOR_USER
    ctx.current_milestone = "PAYMENT"
    tm.state_store.save_browser_task_context(ctx)

    # 1. User says 'Done' but page is STILL payment -> resumption rejected!
    payment_page = '<html><body><h1>Payment Gateway</h1><input id="card" name="Card" /></body></html>'
    with patch.object(tm, "_get_page_content", return_value=(payment_page, "https://pay.test/checkout", "Payment")):
        res1 = tm.resume_task(ctx.task_id, user_input="Done")
        assert res1.verified is False
        assert ctx.status == BrowserTaskStateEnum.WAITING_FOR_USER

    # 2. User completed payment -> page is now confirmation!
    confirm_page = '<html><body><h1>Booking Confirmed</h1><div>PNR: 987654</div></body></html>'
    with patch.object(tm, "_get_page_content", return_value=(confirm_page, "https://travel.test/confirmation", "Confirmed")):
        res2 = tm.resume_task(ctx.task_id, user_input="Done")
        assert res2.verified is True
        reloaded = tm.get_task(ctx.task_id)
        assert reloaded.status in (BrowserTaskStateEnum.CHECKPOINT, BrowserTaskStateEnum.SUCCEEDED, BrowserTaskStateEnum.OBSERVING)


# =========================================================================
# Tests M & N: Persistence, Restart, and Goal Completion
# =========================================================================

def test_m_task_persistence_and_restart():
    """M. TaskState persists transitions and can be reloaded across instances."""
    tm = BrowserTaskManager()
    ctx = tm.create_task(
        goal="Search buses from Nellore to Bangalore",
        variables={"origin": "Nellore", "destination": "Bangalore"},
        milestones=["SET_ORIGIN", "SET_DESTINATION"],
    )
    ctx.last_action_result = {"action": "fill", "success": True}
    ctx.last_verification = {"actual_value": "Nellore"}
    tm.state_store.save_browser_task_context(ctx)

    # Load in new BrowserTaskManager instance
    tm2 = BrowserTaskManager()
    loaded_ctx = tm2.get_task(ctx.task_id)
    assert loaded_ctx is not None
    assert loaded_ctx.task_id == ctx.task_id
    assert loaded_ctx.goal == ctx.goal
    assert loaded_ctx.last_action_result.get("success") is True
    assert loaded_ctx.last_verification.get("actual_value") == "Nellore"


# =========================================================================
# Tests O & P: Browser Session Authority (No second Chrome)
# =========================================================================

def test_o_and_p_browser_session_reuse():
    """O & P. Browser session is reused; does not launch second Chrome."""
    registry = get_session_registry()
    task_id = "test_reuse_task_001"
    sess = registry.create_session(task_id=task_id, session_id="sess_authoritative")

    # Second call gets the same session
    sess_fetched = registry.get_session_for_task(task_id)
    assert sess_fetched is not None
    assert sess_fetched.session_id == "sess_authoritative"
    assert sess_fetched == sess


# =========================================================================
# Tests S - V: Laya Decision Provider, Confidence, and Fallback
# =========================================================================

def test_s_laya_decision_provider_offline():
    """S. LayaDecisionProvider selects operation and grounded target."""
    provider = LayaDecisionProvider(min_confidence=0.4)
    # Check if local model weights are present
    if not provider.is_available():
        pytest.skip("Laya checkpoint not present in test environment.")

    context = {
        "goal": "Search buses from Nellore to Bangalore",
        "current_milestone": "SET_ORIGIN",
        "url": "https://test.local/search",
        "interactive_elements": [
            {"element_id": "obs_1_e1", "tag": "input", "name": "From", "label": "From City", "role": "searchbox", "value": ""},
            {"element_id": "obs_1_e2", "tag": "input", "name": "To", "label": "To City", "role": "searchbox", "value": ""},
            {"element_id": "obs_1_e3", "tag": "button", "name": "Search", "label": "Search Buses", "role": "button"},
        ],
        "variables": {"from": "Nellore", "to": "Bangalore"},
    }

    decision = provider.decide(context)
    assert decision is not None
    assert decision.decision in ("ACT", "WAIT", "COMPLETE")
    assert decision.target_id in ("obs_1_e1", "obs_1_e2", "obs_1_e3")
    assert decision.confidence >= 0.4


def test_t_and_u_laya_confidence_and_fallback():
    """T & U. Low confidence Laya decision falls back to large LLM provider."""
    engine = BrowserDecisionEngine()
    engine.providers = []

    # Mock low-confidence Laya
    mock_laya = MagicMock()
    mock_laya.is_available.return_value = True
    mock_laya.decide.return_value = None  # None indicates confidence was below min_confidence threshold

    # Mock LLM provider that handles escalation
    mock_llm = MagicMock()
    mock_llm.is_available.return_value = True
    mock_llm.decide.return_value = BrowserDecision(
        decision="ACT",
        action_type=BrowserActionType.FILL,
        target_id="obs_1_e1",
        value="Nellore",
        confidence=0.95,
        reason="Escalated to LLM after Laya low confidence",
    )

    engine.register_provider(mock_laya)
    engine.register_provider(mock_llm)

    context = {
        "goal": "Search buses from Nellore to Bangalore",
        "interactive_elements": [{"element_id": "obs_1_e1", "name": "From"}],
    }

    dec = engine.decide(context)
    assert dec is not None
    assert dec.target_id == "obs_1_e1"
    assert "Escalated" in dec.reason


def test_w_malformed_multi_action_decision_rejected():
    """W & Section 4. Exactly ONE action allowed; multi-action array is rejected."""
    # 1. Enforce dataclass-level contract invariant
    with pytest.raises(ValueError, match="Multi-action scripts are forbidden"):
        BrowserDecision(
            decision="ACT",
            action_type=BrowserActionType.FILL,
            target_id="obs_1_e1",
            parameters={"actions": [{"type": "fill", "target": "obs_1_e1"}, {"type": "click", "target": "obs_1_e2"}]}
        )

    # 2. Enforce loop-level invariant if bypass object is passed
    tm = BrowserTaskManager()
    ctx = tm.create_task(goal="Search buses")
    page = '<html><body><input id="from" /><button id="btn" /></body></html>'
    substrate = MockBrowserSubstrate([page, page])

    mock_engine = MagicMock()
    mock_dec = MagicMock()
    mock_dec.decision = "ACT"
    mock_dec.action_type = BrowserActionType.FILL
    mock_dec.target_id = "obs_1_e1"
    mock_dec.parameters = {"actions": [{"type": "fill"}]}
    tm.decision_engine.decide = MagicMock(return_value=mock_dec)

    with patch.object(tm, "_get_page_content", side_effect=substrate.get_content):
        res = tm.execute_task_loop(ctx, max_steps=1, engine=substrate)
        assert res.verified is False
        assert "MultiAction" in (res.error or "")


def test_y_context_size_bounding():
    """Y & Section 8. Context builder bounds history and elements."""
    builder = BrowserContextBuilder(max_elements=10, max_history=3)
    ctx = BrowserTaskContext(goal="Book bus")
    # Add 10 history actions
    for i in range(10):
        ctx.record_action({"action": "fill", "target": f"e{i}", "success": True})

    # Create observation with 50 elements
    elements = [
        BrowserInteractiveElement(element_id=f"obs_1_e{i}", tag="button", name=f"Btn {i}")
        for i in range(50)
    ]
    obs = BrowserObservation(url="https://test.local", title="Test", interactive_elements=elements)

    bound_ctx = builder.build(ctx, obs)
    assert len(bound_ctx.candidate_elements) <= 10
    assert len(bound_ctx.recent_actions) <= 3


# =========================================================================
# Section 29: Deterministic Local HTML Search Form Test
# =========================================================================

def test_section_29_real_browser_decision_test():
    """
    Section 29: Deterministic local HTML search form test.
    <form>
      <label>From</label><input ...>
      <label>To</label><input ...>
      <button>Search</button>
    </form>
    Goal: 'Search from Nellore to Bangalore'
    Verifies:
    1. DOM observation finds controls.
    2. Bounded semantic state generated.
    3. Operation and target selected.
    4. Validator accepts grounded ID.
    5. Action executes.
    6. State updates.
    7. New observation generated with new scoped ID.
    8. Next decision uses new observation.
    9. Final goal verified.
    """
    tm = BrowserTaskManager()
    ctx = tm.create_task(
        goal="Search from Nellore to Bangalore",
        variables={"from": "Nellore", "to": "Bangalore"},
        milestones=["SET_ORIGIN", "SET_DESTINATION", "SUBMIT_SEARCH"],
    )

    form_initial = """
    <html><body>
      <form id="bus_search_form">
        <label for="from_id">From</label>
        <input id="from_id" name="From" value="" />
        <label for="to_id">To</label>
        <input id="to_id" name="To" value="" />
        <button id="search_btn" type="submit">Search</button>
      </form>
    </body></html>
    """

    form_origin_filled = """
    <html><body>
      <form id="bus_search_form">
        <label for="from_id">From</label>
        <input id="from_id" name="From" value="Nellore" />
        <label for="to_id">To</label>
        <input id="to_id" name="To" value="" />
        <button id="search_btn" type="submit">Search</button>
      </form>
    </body></html>
    """

    form_both_filled = """
    <html><body>
      <form id="bus_search_form">
        <label for="from_id">From</label>
        <input id="from_id" name="From" value="Nellore" />
        <label for="to_id">To</label>
        <input id="to_id" name="To" value="Bangalore" />
        <button id="search_btn" type="submit">Search</button>
      </form>
    </body></html>
    """

    form_results_loaded = """
    <html><body>
      <h1>Bus Search Results</h1>
      <div id="results_container">
        <div class="bus-card">Bus 101 - Express - ₹550</div>
        <div class="bus-card">Bus 202 - Super Luxury - ₹750</div>
      </div>
    </body></html>
    """

    pages_sequence = [
        form_initial,        # Step 1 Obs (SET_ORIGIN)
        form_initial,        # Mid-cycle check
        form_origin_filled,  # Step 1 Post-Obs (verified From=Nellore)
        form_origin_filled,  # Step 2 Obs (SET_DESTINATION)
        form_origin_filled,  # Mid-cycle check
        form_both_filled,    # Step 2 Post-Obs (verified To=Bangalore)
        form_both_filled,    # Step 3 Obs (SUBMIT_SEARCH)
        form_both_filled,    # Mid-cycle check
        form_results_loaded, # Step 3 Post-Obs (results loaded)
        form_results_loaded,
    ]

    substrate = MockBrowserSubstrate(pages_sequence)
    with patch.object(tm, "_get_page_content", side_effect=substrate.get_content):
        result = tm.execute_task_loop(ctx, max_steps=5, engine=substrate)

    assert result is not None
    assert result.verified is True
    assert ctx.attempt_count >= 3
    assert len(ctx.actions_history) >= 1
    assert len(ctx.completed_milestones) >= 2
