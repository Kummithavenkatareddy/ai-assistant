"""
Phase 16R-E2 Offline Verification Suite (WP0-WP7).

Verifies:
- WP0: beforeunload preservation (dismiss by default vs authorized accept), www. normalization fix
- WP1: Anaphoric contextual browser resolution ("from the same Wikipedia article", paraphrased docs), zero cloud timeout
- WP2: Clickable non-<input> React trigger discovery, semantic form-state prerequisite gating
- WP3: Semantic no-progress detection, off-domain link blocking + checkpoint recovery, cumulative budget/checkpoint inheritance across retries, partial DELIVER_NOW synthesis
- WP4: Ungrounded financial REQUEST_USER rejection (no false pause on read-only research) vs genuine CAPTCHA/PAYMENT preservation
- WP5: Heading-aware deep subtree extraction, Stagehand URL-ID indirection & hydration, honest < top_k ranked results
- WP6: Playwright MCP-style per-tab incremental snapshot diffs, Nanobrowser-style two-stage history/summary elision, FULL fallback
- WP7: Rejected identical-context duplicate LLM call guard, VisualFallback boxes + CDP Overlay.highlightRect out-of-DOM highlight + privacy block
"""

from __future__ import annotations

import base64
import json
import os
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("TESTING", "1")

from contracts.action_result import ActionResult
from contracts.browser import (
    BrowserAction,
    BrowserActionResult,
    BrowserActionType,
    BrowserCheckpoint,
    BrowserObservation,
    BrowserTaskContext,
    BrowserTaskStateEnum,
    SemanticElement,
)
from capabilities.browser.context_builder import (
    BrowserContextBuilder,
    BrowserDecisionContext,
    BrowserDecisionPromptBuilder,
    compute_semantic_form_state,
)
from capabilities.browser.decision_engine import (
    BrowserDecisionEngine,
    DeterministicDecisionProvider,
    LLMDecisionProvider,
)
from capabilities.browser.drivers.controller import attach_page_safety_listeners
from capabilities.browser.drivers.dom_analyzer import DOMAnalyzer
from capabilities.browser.drivers.dom_overlay import highlight_rect_cdp
from capabilities.browser.task_manager import BrowserTaskManager
from capabilities.browser.tools import GenericBrowserAutomationTool
from capabilities.browser.url_normalizer import (
    browser_goal_requires_extraction,
    is_open_page_reference,
    looks_like_autonomous_web_task,
)
from capabilities.browser.validator import BrowserActionValidator
from capabilities.browser.visual_fallback import VisualFallbackResolver
from orchestration.planning.planner import Planner
from persistence.database import close_connections_for_path
from persistence.task_state_store import TaskStateStore


@pytest.fixture
def isolated_store(tmp_path: Path, monkeypatch):
    mem_db = str(tmp_path / "database" / "memory.db")
    monkeypatch.setenv("SAM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SAM_DATABASE_PATH", mem_db)
    store = TaskStateStore(db_path=mem_db)
    try:
        yield store
    finally:
        close_connections_for_path(mem_db)


class _FakeDialog:
    def __init__(self, dlg_type: str, message: str = "Unsaved changes"):
        self.type = dlg_type
        self.message = message
        self.default_value = ""
        self.accepted = False
        self.dismissed = False

    def accept(self, text: str = "") -> None:
        self.accepted = True

    def dismiss(self) -> None:
        self.dismissed = True


class _FakePage:
    def __init__(self):
        self.handlers = {}
        self.url = "https://example.local/form"

    def on(self, evt: str, cb) -> None:
        self.handlers[evt] = cb


def test_wp0_beforeunload_dismiss_default_and_domain_prefix_integrity():
    pg = _FakePage()
    attach_page_safety_listeners(pg)
    d_before = _FakeDialog("beforeunload", "Leave site?")
    pg.handlers["dialog"](d_before)
    assert d_before.dismissed is True
    assert d_before.accepted is False
    assert pg._sam_native_dialogs[-1]["resolution"] == "dismissed_preserve_unsaved"
    assert pg._sam_native_dialogs[-1]["requires_user"] is True

    # Authorized accept mode still works
    pg._sam_authorized_dialog_action = "accept"
    d_before_ok = _FakeDialog("beforeunload", "Leave site?")
    pg.handlers["dialog"](d_before_ok)
    assert d_before_ok.accepted is True
    assert pg._sam_native_dialogs[-1]["resolution"] == "accepted_authorized"

    # Confirm lstrip("www.") bug fix: wikipedia.org never loses leading 'w'
    ctx = BrowserTaskContext(
        task_id="t_wp0",
        goal="Open Python on Wikipedia",
        constraints={"required_domains": ["www.wikipedia.org", "en.wikipedia.org"]},
    )
    obs = BrowserObservation(url="https://en.wikipedia.org/wiki/Python_(programming_language)", title="Python")
    ok, msg = BrowserTaskManager._evaluate_goal_completion_criteria(
        ctx,
        obs,
        {"url": obs.url, "section_text": "Python is a high-level general-purpose programming language."},
    )
    assert ok, msg


@pytest.mark.parametrize(
    "prompt",
    [
        "Explain Python's design philosophy from the same Wikipedia article in three points.",
        "From that same article, explain Python's design philosophy in three points.",
        "Summarize the evolutionary history from the same biology page in three points.",
        "Describe key design patterns from that earlier reference documentation page.",
    ],
)
def test_wp1_contextual_browser_followup_and_timeout_propagation(prompt: str):
    assert is_open_page_reference(prompt) is True
    assert browser_goal_requires_extraction(prompt) is True
    assert looks_like_autonomous_web_task(prompt) is True

    planner = Planner()
    plan = planner._try_heuristic_plan(
        goal=prompt,
        session_id="sess_wp1",
        turn_id="turn_wp1",
        variables={
            "resolved_url": "https://en.wikipedia.org/wiki/Python_(programming_language)",
            "resolved_title": "Python (programming language) - Wikipedia",
            "resolved_task_id": "btask_prior_123",
            "contextual_browser_followup": True,
            "reuse_open_page": True,
            "source_constraint": "wikipedia.org",
            "required_domains": ["wikipedia.org"],
        },
    )
    assert plan is not None
    assert plan.tasks[0].tool_name == "browser.perform_web_task"
    args = plan.tasks[0].tool_args
    assert args["variables"]["prefers_open_page"] is True
    assert args["variables"]["resolved_url"] == "https://en.wikipedia.org/wiki/Python_(programming_language)"
    assert args["variables"]["resolved_task_id"] == "btask_prior_123"
    assert args["variables"]["step_timeout_s"] == 180.0
    assert "wikipedia.org" in args["constraints"]["required_domains"]


def test_wp2_semantic_form_state_blocks_premature_submit_and_guides_clickable_trigger():
    # Clickable non-input React triggers + unfilled required transit variables
    ctx = BrowserTaskContext(
        task_id="t_wp2",
        goal="Check available buses from Bangalore to Nellore on January 1st 2027",
        variables={"origin": "Bangalore", "destination": "Nellore", "date": "2027-01-01"},
        constraints={"no_booking": True, "deliverables": ["filtered_options"]},
        current_milestone="INTERACT",
    )
    elems = [
        SemanticElement(
            element_id="obs_1_e1",
            tag="div",
            role="button",
            widget_kind="clickable_trigger",
            name="From",
            label="From",
            text="From",
            parent_context="search form",
        ),
        SemanticElement(
            element_id="obs_1_e2",
            tag="div",
            role="button",
            widget_kind="clickable_trigger",
            name="To",
            label="To",
            text="To",
            parent_context="search form",
        ),
        SemanticElement(
            element_id="obs_1_e3",
            tag="button",
            role="button",
            widget_kind="button",
            name="Search buses",
            label="Search buses",
            text="Search buses",
            parent_context="search form",
        ),
    ]
    obs = BrowserObservation(observation_id="obs_1", url="https://example.local/buses", page_type="search", interactive_elements=elems)
    form_state = compute_semantic_form_state(ctx, elems)
    assert form_state["submission_ready"] is False
    assert set(["origin", "destination", "date"]).issubset(set(form_state["unsatisfied_fields"] + form_state["unresolved_fields"]))

    validator = BrowserActionValidator()
    bad_submit = BrowserAction(action=BrowserActionType.CLICK, target="obs_1_e3", observation_id="obs_1")
    val_res = validator.validate_action(bad_submit, obs, ctx)
    assert val_res.is_valid is False
    assert val_res.reason == "PREREQUISITES_UNSATISFIED"

    # Deterministic matcher picks clickable trigger 'From' rather than skipping non-<input> triggers
    builder = BrowserContextBuilder()
    d_ctx = builder.build(ctx, obs)
    det_dec = DeterministicDecisionProvider().decide(d_ctx)
    assert det_dec is not None
    assert det_dec.action_type == BrowserActionType.CLICK
    assert det_dec.target_id == "obs_1_e1"


def test_wp3_off_domain_block_and_cumulative_retry_inheritance(isolated_store: TaskStateStore):
    ctx = BrowserTaskContext(
        task_id="btask_prev",
        goal="Find Python release date on Wikipedia",
        constraints={"required_domains": ["wikipedia.org"], "deliverables": ["grounded_answer"]},
        variables={"parent_task_id": "ptask_1", "scheduler_step_id": "step_1"},
        current_milestone="INTERACT",
    )
    ctx.record_action({"action": "fill", "target": "searchInput", "value": "Python", "success": True})
    ctx.budgets["actions_used"] = 6
    ctx.budgets["elapsed_sec"] = 22.5
    ctx.collected_facts.append({"source_url": "https://en.wikipedia.org/wiki/Python_(programming_language)", "data": {"excerpt": "Python..."}})
    ctx.transition_to(BrowserTaskStateEnum.OBSERVING)
    ctx.transition_to(BrowserTaskStateEnum.CHECKPOINT)
    isolated_store.save_browser_task_context(ctx)

    latest = isolated_store.find_latest_browser_task(scheduler_step_id="step_1", parent_task_id="ptask_1")
    assert latest is not None
    assert latest.task_id == "btask_prev"
    assert latest.budgets["actions_used"] == 6

    # Validator blocks off-domain link AND repeated same-value fill
    validator = BrowserActionValidator()
    elems = [
        SemanticElement(element_id="obs_2_e1", tag="a", role="link", label="wiktionary", href="https://en.wiktionary.org/wiki/Python"),
        SemanticElement(element_id="obs_2_e2", tag="input", role="searchbox", name="Search", value="Python"),
    ]
    obs = BrowserObservation(observation_id="obs_2", url="https://en.wikipedia.org/wiki/Special:Search", interactive_elements=elems)

    off_dom = validator.validate_action(BrowserAction(action=BrowserActionType.CLICK, target="obs_2_e1", observation_id="obs_2"), obs, ctx)
    assert off_dom.is_valid is False
    assert off_dom.reason == "OFF_DOMAIN_NAVIGATION_BLOCKED"

    dup_fill = validator.validate_action(BrowserAction(action=BrowserActionType.FILL, target="obs_2_e2", value="Python", observation_id="obs_2"), obs, ctx)
    assert dup_fill.is_valid is False
    assert dup_fill.reason == "ALREADY_FILLED_NO_PROGRESS"


def test_wp4_rejects_fabricated_financial_intervention_on_wikipedia(isolated_store: TaskStateStore):
    ctx = BrowserTaskContext(
        task_id="btask_wp4",
        goal="Find Python creator on Wikipedia",
        constraints={"required_domains": ["wikipedia.org"], "deliverables": ["grounded_answer"]},
        current_milestone="INTERACT",
    )
    obs = BrowserObservation(observation_id="obs_1", url="https://en.wikipedia.org/wiki/Python", page_type="article", interactive_elements=[])
    validator = BrowserActionValidator()

    fake_pay = BrowserAction(
        action=BrowserActionType.REQUEST_USER,
        target="wikipedia_article",
        value="Financial transactions, ticket bookings, or subscription purchases require user confirmation.",
        observation_id="obs_1",
    )
    val_fake = validator.validate_action(fake_pay, obs, ctx)
    assert val_fake.is_valid is False
    assert val_fake.reason == "UNGROUNDED_INTERVENTION"
    assert val_fake.requires_user_confirmation is False

    # Genuine payment page still triggers confirmation cleanly
    pay_ctx = BrowserTaskContext(task_id="btask_pay", goal="Complete checkout", current_milestone="PAYMENT")
    pay_obs = BrowserObservation(observation_id="obs_p", url="https://shop.local/checkout", page_type="payment")
    val_real = validator.validate_action(BrowserAction(action=BrowserActionType.REQUEST_USER, target="pay", observation_id="obs_p"), pay_obs, pay_ctx)
    assert val_real.requires_user_confirmation is True


def test_wp5_deep_heading_extraction_url_ids_and_honest_fewer_results(isolated_store: TaskStateStore):
    # Deep document with >250 lead list items before target section
    noise_items = "\n".join(f"<p>Lead filler item number {i} discussing unrelated background history.</p>" for i in range(1, 270))
    html = f"""
    <html><head><title>Python - Encyclopedia</title></head><body>
    <main>
      <p>Python is a high-level general-purpose programming language.</p>
      {noise_items}
      <div class="mw-heading mw-heading2"><h2 id="Design_philosophy">Design philosophy and features</h2></div>
      <p>Python is a multi-paradigm programming language emphasizing code readability and significant indentation.</p>
      <p>Its core principles are summarized in The Zen of Python: Beautiful is better than ugly; explicit is better than implicit; simple is better than complex.</p>
      <a href="https://peps.python.org/pep-0020/">PEP 20 Zen of Python</a>
    </main></body></html>
    """
    obs_prov = MagicMock()
    obs_prov.is_live.return_value = False
    obs_prov.get_page_content.return_value = (html, "https://en.wikipedia.org/wiki/Python_(programming_language)", "Python (programming language)")
    btm = BrowserTaskManager(state_store=isolated_store, observation_provider=obs_prov)

    ctx = BrowserTaskContext(
        task_id="btask_wp5",
        goal="Explain Python's design philosophy from the same Wikipedia article in three points.",
        constraints={"required_domains": ["wikipedia.org"], "deliverables": ["grounded_answer"]},
    )
    obs = BrowserObservation(observation_id="obs_5", url="https://en.wikipedia.org/wiki/Python_(programming_language)", title="Python (programming language)")
    ev = btm._extract_grounded_page_evidence(ctx, obs)
    assert "Zen of Python" in ev["section_text"]
    assert "readability" in ev["section_text"]
    assert any("Design philosophy" in h for h in ev["matched_headings"])

    # Stagehand URL-ID indirection & deterministic hydration
    id_map, url_to_id = BrowserTaskManager.transform_urls_to_ids(["https://peps.python.org/pep-0020/"])
    uid = url_to_id["https://peps.python.org/pep-0020/"]
    assert BrowserTaskManager.hydrate_url_ids(f"See [{uid}]", id_map) == "See https://peps.python.org/pep-0020/"

    # Honest ranked comparison when 2 < 5 requested options are present
    bus_ctx = BrowserTaskContext(
        task_id="btask_bus5",
        goal="Show five cheapest buses from Bangalore to Nellore",
        constraints={"top_k": 5, "deliverables": ["filtered_options"]},
        variables={
            "origin": "Bangalore",
            "destination": "Nellore",
            "buses": [
                {"operator": "KSRTC", "price": "INR 850", "departure": "07:00"},
                {"operator": "APSRTC", "price": "INR 620", "departure": "06:30"},
            ],
        },
    )
    bus_obs_prov = MagicMock()
    bus_obs_prov.is_live.return_value = False
    bus_obs_prov.get_page_content.return_value = ("<html><body>Bangalore to Nellore buses listed below. INR 620 INR 850</body></html>", "https://bus.local/results", "Bus Results")
    btm_bus = BrowserTaskManager(state_store=isolated_store, observation_provider=bus_obs_prov)
    bus_ctx.transition_to(BrowserTaskStateEnum.OBSERVING)
    bus_obs = BrowserObservation(observation_id="obs_b", url="https://bus.local/results", title="Bus Results")
    res = btm_bus._build_grounded_completion(bus_ctx, bus_obs, step=2)
    assert res.verified is True
    assert res.data["service_count"] == 2
    assert "fewer than requested top 5" in res.data["answer"].lower()
    # Cheapest option sorted first
    assert res.data["buses"][0]["price"] == "INR 620"


def test_wp6_incremental_observation_diff_and_full_fallback():
    builder = BrowserContextBuilder()
    ctx = BrowserTaskContext(task_id="btask_diff", goal="Search form", active_tab_id="tab_1")
    el1 = SemanticElement(element_id="obs_1_e1", tag="input", role="textbox", name="Origin", value="")
    el2 = SemanticElement(element_id="obs_1_e2", tag="button", role="button", name="Search", value="")
    obs1 = BrowserObservation(
        observation_id="obs_1",
        url="https://form.local/search",
        document_id="doc_1",
        document_epoch=1,
        visible_text_summary="Enter route details",
        interactive_elements=[el1, el2],
    )
    d1 = builder.build(ctx, obs1)
    assert d1.observation_diff["mode"] == "FULL"
    assert d1.observation_diff["fallback_reason"] == "no_prior_snapshot"

    # Step 2: same URL & epoch, Origin filled + new option rendered -> DIFF mode + summary elided
    el1b = SemanticElement(element_id="obs_2_e1", tag="input", role="textbox", name="Origin", value="Bengaluru")
    el2b = SemanticElement(element_id="obs_2_e2", tag="button", role="button", name="Search", value="")
    el3b = SemanticElement(element_id="obs_2_e3", tag="div", role="option", name="Bengaluru", text="Bengaluru")
    obs2 = BrowserObservation(
        observation_id="obs_2",
        url="https://form.local/search",
        document_id="doc_1",
        document_epoch=1,
        visible_text_summary="Enter route details",
        interactive_elements=[el1b, el2b, el3b],
    )
    d2 = builder.build(ctx, obs2)
    assert d2.observation_diff["mode"] == "DIFF"
    assert d2.observation_diff["added_count"] == 1
    assert d2.observation_diff["changed_count"] == 1
    assert d2.observation_diff["unchanged_count"] == 1
    prompt2 = BrowserDecisionPromptBuilder.build_prompt(d2)
    assert "[INCREMENTAL_DIFF" in prompt2
    assert "[ELIDED_UNCHANGED_SUMMARY" in prompt2

    # Step 3: URL navigation forces FULL snapshot fallback
    obs3 = BrowserObservation(
        observation_id="obs_3",
        url="https://form.local/results",
        document_id="doc_2",
        document_epoch=2,
        visible_text_summary="Results loaded",
        interactive_elements=[],
    )
    d3 = builder.build(ctx, obs3)
    assert d3.observation_diff["mode"] == "FULL"
    assert d3.observation_diff["fallback_reason"] == "url_changed"


def test_wp7_identical_context_llm_guard_and_visual_boxes_with_cdp_highlight():
    calls = {"n": 0}

    class _BadClient:
        def generate_decision(self, payload):
            calls["n"] += 1
            return "invalid non-json text"

    llm = LLMDecisionProvider(llm_client=_BadClient(), use_local_first=False)
    ctx = BrowserDecisionContext(
        goal="Click target",
        current_milestone="INTERACT",
        completed_milestones=[],
        pending_milestones=["INTERACT"],
        user_constraints={},
        relevant_variables={},
        page_type="generic",
        current_url="https://example.local/page",
        page_title="Example",
        candidate_elements=[{"id": "obs_1_e1", "role": "button", "name": "Go", "value": "", "enabled": True}],
        forms=[],
        selected_values={},
        dialogs=[],
        errors=[],
        recent_actions=[],
        observation_id="obs_1",
        fingerprint="fp_1",
    )
    assert llm.decide(ctx) is None
    assert calls["n"] == 1
    # Materially identical context (even with new obs_2 ID) skips repeated LLM invocation
    ctx2 = BrowserDecisionContext(**{**ctx.to_dict(), "observation_id": "obs_2"})
    assert llm.decide(ctx2) is None
    assert calls["n"] == 1
    assert llm.skipped_duplicate_calls == 1

    # Visual fallback numbered boxes + CDP out-of-DOM highlight + privacy fail-closed check
    from PIL import Image  # type: ignore

    img = Image.new("RGB", (200, 120), color=(240, 240, 240))
    buf = BytesIO()
    img.save(buf, format="PNG")
    shot_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    ctx_vis = BrowserDecisionContext(
        goal="Click hidden canvas widget",
        current_milestone="INTERACT",
        completed_milestones=[],
        pending_milestones=["INTERACT"],
        user_constraints={},
        relevant_variables={},
        page_type="generic",
        current_url="https://app.local/canvas",
        page_title="Canvas",
        candidate_elements=[{"id": "obs_1_e1", "role": "generic", "name": "Widget", "visible": True, "bounding_box": {"x": 20, "y": 20, "width": 60, "height": 30}}],
        forms=[],
        selected_values={},
        dialogs=[],
        errors=[],
        recent_actions=[],
        observation_id="obs_1",
    )
    seen_cdp = []

    class _MockCDP:
        def send(self, method, params=None):
            seen_cdp.append(method)

    mock_page = MagicMock()
    mock_page.context.new_cdp_session.return_value = _MockCDP()
    mock_engine = MagicMock()
    mock_engine.page = mock_page

    vf = VisualFallbackResolver()
    res_vis = vf.resolve(
        ctx_vis,
        engine=mock_engine,
        screenshot_override={"screenshot_id": "s1", "viewport_width": 200, "viewport_height": 120, "bytes_b64": shot_b64},
        vision_client=lambda b64, p: {"action": "click", "box_id": 1, "confidence": 0.9},
        boxes=True,
        highlight_rect={"x": 20, "y": 20, "width": 60, "height": 30},
    )
    assert res_vis.status == "GROUNDED"
    assert res_vis.boxes_annotated == 1
    assert res_vis.out_of_dom_highlight_used is True
    assert res_vis.coordinates["x"] == 50 and res_vis.coordinates["y"] == 35
    assert "Overlay.highlightRect" in seen_cdp and "Overlay.hideHighlight" in seen_cdp

    # Privacy-sensitive page blocks cloud vision
    priv_ctx = BrowserDecisionContext(**{**ctx_vis.to_dict(), "current_url": "https://auth.local/login?token=secret123", "page_title": "Password Reset"})
    res_priv = vf.resolve(priv_ctx)
    assert res_priv.status == "BLOCKED_PRIVACY"
    assert res_priv.requires_human is True


def test_wp0_beforeunload_dismiss_preserves_unsaved_work():
    from capabilities.browser.drivers.controller import attach_page_safety_listeners

    recorded = {}

    class _Dlg:
        type = "beforeunload"
        message = "Leave site? Changes you made may not be saved."
        default_value = ""

        def dismiss(self):
            recorded["action"] = "dismiss"

        def accept(self, *args):
            recorded["action"] = "accept"

    class _FakePage:
        def __init__(self):
            self._handlers = {}

        def on(self, evt, cb):
            self._handlers[evt] = cb

    pg = _FakePage()
    attach_page_safety_listeners(pg)
    assert "dialog" in pg._handlers
    pg._handlers["dialog"](_Dlg())
    assert recorded["action"] == "dismiss"
    assert pg._sam_native_dialogs[-1]["resolution"] == "dismissed_preserve_unsaved"
    assert pg._sam_native_dialogs[-1]["requires_user"] is True


def test_e2_inability_phrases_trigger_already_open_field_purpose_and_ctx_sig():
    from capabilities.browser.task_manager import BrowserTaskManager

    assert BrowserTaskManager._is_answer_inability_or_mismatch(
        "Therefore, based on the given evidence, it is not possible to accurately answer who created Python."
    )
    assert BrowserTaskManager._is_answer_inability_or_mismatch("This question cannot be addressed on this page.")

    # URL slug mentioning 'captcha' alone does not trigger false CAPTCHA after clearing DOM
    cleared_obs = BrowserObservation(
        observation_id="obs_clr",
        url="http://127.0.0.1:8080/s9_captcha?cleared=1",
        title="Unlocked Page",
        visible_text_summary="UNLOCK_RECEIPT_16RE2 confirmed for test session.",
        interactive_elements=[],
    )
    cat, _ = BrowserTaskManager._classify_challenge_or_block(cleared_obs, "<h1>Unlocked</h1>")
    assert cat is None

    # Validator blocks TRIGGER_ALREADY_OPEN, OPTION_SELECTION_REQUIRED, FIELD_PURPOSE_MISMATCH
    validator = BrowserActionValidator()
    ctx = BrowserTaskContext(
        task_id="btask_val_e2",
        goal="Search buses from Bengaluru to Nellore",
        variables={"origin": "Bengaluru", "destination": "Nellore"},
        current_milestone="INTERACT",
    )
    elems = [
        SemanticElement(
            element_id="obs_1_e1",
            tag="div",
            role="button",
            widget_kind="clickable_trigger",
            name="From",
            aria_expanded=True,
        ),
        SemanticElement(
            element_id="obs_1_e2",
            tag="input",
            role="combobox",
            widget_kind="typeahead_combobox",
            name="From city",
            value="Bengaluru",
            editable=True,
        ),
        SemanticElement(
            element_id="obs_1_e3",
            tag="div",
            role="option",
            widget_kind="option",
            name="Bengaluru",
        ),
    ]
    obs = BrowserObservation(observation_id="obs_1", url="http://local.test/form", page_type="search", interactive_elements=elems)

    r_open = validator.validate_action(BrowserAction(action=BrowserActionType.CLICK, target="obs_1_e1", observation_id="obs_1"), obs, ctx)
    assert not r_open.is_valid and r_open.reason == "TRIGGER_ALREADY_OPEN"

    r_opt = validator.validate_action(BrowserAction(action=BrowserActionType.CLICK, target="obs_1_e2", observation_id="obs_1"), obs, ctx)
    assert not r_opt.is_valid and r_opt.reason == "OPTION_SELECTION_REQUIRED"

    r_purp = validator.validate_action(BrowserAction(action=BrowserActionType.TYPE, target="obs_1_e2", value="Nellore", observation_id="obs_1"), obs, ctx)
    assert not r_purp.is_valid and r_purp.reason == "FIELD_PURPOSE_MISMATCH"

    # LLMDecisionProvider._context_signature distinguishes changed failed_strategies / facts / recent_actions
    from capabilities.browser.decision_engine import LLMDecisionProvider

    prov = LLMDecisionProvider()
    dctx1 = BrowserDecisionContext(
        goal="Find Python",
        current_milestone="INTERACT",
        completed_milestones=[],
        pending_milestones=["INTERACT"],
        user_constraints={},
        relevant_variables={},
        page_type="generic",
        current_url="https://en.wikipedia.org/wiki/Python",
        page_title="Python",
        candidate_elements=[],
        forms=[],
        selected_values={},
        dialogs=[],
        errors=[],
        recent_actions=[],
        observation_id="obs_1",
        failed_strategies=[],
    )
    dctx2 = BrowserDecisionContext(**{**dctx1.to_dict(), "failed_strategies": [{"action": "fill", "target": "obs_1_e1", "reason": "SEMANTIC_ROLE_MISMATCH"}]})
    assert prov._context_signature(dctx1) != prov._context_signature(dctx2)

    # search_results page suppresses "CLICK the Search/Submit button NOW" form prompt cue
    dctx_res = BrowserDecisionContext(
        goal="Find buses Bengaluru to Nellore",
        current_milestone="INTERACT",
        completed_milestones=["NAVIGATE"],
        pending_milestones=["INTERACT", "COMPLETE"],
        user_constraints={},
        relevant_variables={"origin": "Bengaluru", "destination": "Nellore", "date": "2027-01-01"},
        page_type="search_results",
        current_url="http://local.test/form",
        page_title="Results",
        candidate_elements=[],
        forms=[],
        selected_values={},
        dialogs=[],
        errors=[],
        recent_actions=[],
        observation_id="obs_11",
        form_state={
            "required_fields": [{"slot": "origin", "required_value": "Bengaluru", "status": "SATISFIED"}],
            "unsatisfied_fields": [],
            "unresolved_fields": [],
            "submission_ready": True,
        },
    )
    res_prompt = BrowserDecisionPromptBuilder.build_prompt(dctx_res)
    assert "RESULTS DISPLAYED (page_type=search_results)" in res_prompt
    assert "CLICK the Search/Submit button NOW" not in res_prompt
