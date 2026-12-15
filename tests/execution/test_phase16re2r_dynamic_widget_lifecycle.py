"""Focused offline T1-T2 verification tests for Phase 16R-E2R (WP1-WP3).

Covers:
1. Semantic field lifecycle states (DISCOVERED -> ACTIVATED -> TEXT_ENTERED_UNCOMMITTED /
   PENDING_SUGGESTIONS -> OPTIONS_AVAILABLE -> VERIFIED_COMMITTED -> INVALIDATED).
2. Typed autocomplete text never satisfies prerequisite or submission readiness without selection.
3. Body-level portal dropdown association via aria-controls / aria-owns outside <form>.
4. Blocking field-switching & premature submission while pending autocomplete selection exists.
5. Independent post-selection verification via BrowserVerifier.verify_action_outcome.
6. Container-aware option scoring and ambiguous multi-option clarification (REQUEST_USER).
7. Upstream origin change invalidating dependent destination/date fields & operations.
8. Recovery prioritization & self-contained stateless DIFF prompts (base_anchor + active_field).
"""

from __future__ import annotations

import os

os.environ["TESTING"] = "1"

from capabilities.browser.context_builder import (
    BrowserContextBuilder,
    BrowserDecisionPromptBuilder,
    compute_semantic_form_state,
)
from capabilities.browser.decision_engine import DeterministicDecisionProvider, LLMDecisionProvider
from capabilities.browser.drivers.dom_analyzer import DOMAnalyzer
from capabilities.browser.task_manager import BrowserTaskManager
from capabilities.browser.validator import BrowserActionValidator
from capabilities.browser.verification import BrowserVerifier
from contracts.browser import (
    BrowserAction,
    BrowserActionResult,
    BrowserActionType,
    BrowserObservation,
    BrowserTaskContext,
    FieldLifecycleState,
    SemanticElement,
)


def test_wp1_autocomplete_typing_alone_never_satisfies_or_allows_submit():
    ctx = BrowserTaskContext(
        task_id="btask_ac_life",
        goal="Find buses from Bengaluru to Nellore on 2027-01-01",
        variables={"origin": "Bengaluru", "destination": "Nellore", "date": "2027-01-01"},
        current_milestone="INTERACT",
        last_action={"action": "type", "target": "obs_2_e1", "value": "Bengaluru"},
    )
    # Case A: Typed into typeahead_combobox, suggestions still pending (async fetch)
    el_from_pending = SemanticElement(
        element_id="obs_2_e1",
        tag="input",
        role="combobox",
        widget_kind="typeahead_combobox",
        name="From",
        value="Bengaluru",
        editable=True,
        aria_autocomplete="list",
    )
    el_to = SemanticElement(
        element_id="obs_2_e2",
        tag="input",
        role="combobox",
        widget_kind="typeahead_combobox",
        name="To",
        value="",
        editable=True,
    )
    el_search = SemanticElement(
        element_id="obs_2_e9",
        tag="button",
        role="button",
        widget_kind="button",
        name="Search buses",
    )
    f_pending = compute_semantic_form_state(ctx, [el_from_pending, el_to, el_search])
    assert f_pending["field_lifecycle"]["origin"]["lifecycle_state"] == FieldLifecycleState.PENDING_SUGGESTIONS.value
    assert f_pending["field_lifecycle"]["origin"]["status"] == "UNSATISFIED"
    assert not f_pending["submission_ready"]
    assert "origin" in f_pending["pending_selection_fields"]

    # Case B: Options appear -> OPTIONS_AVAILABLE, still UNSATISFIED; validator blocks switching to 'To' & blocks Search
    el_opt = SemanticElement(
        element_id="obs_3_e3",
        tag="div",
        role="option",
        widget_kind="option",
        name="Bengaluru (Majestic)",
        parent_context="From",
        portal_owner_id="obs_3_e1",
    )
    el_from_b = SemanticElement(
        element_id="obs_3_e1",
        tag="input",
        role="combobox",
        widget_kind="typeahead_combobox",
        name="From",
        value="Bengaluru",
        editable=True,
        aria_expanded=True,
    )
    el_to_b = SemanticElement(
        element_id="obs_3_e2",
        tag="input",
        role="combobox",
        widget_kind="typeahead_combobox",
        name="To",
        value="",
        editable=True,
    )
    el_search_b = SemanticElement(
        element_id="obs_3_e9",
        tag="button",
        role="button",
        widget_kind="button",
        name="Search buses",
    )
    obs3 = BrowserObservation(
        observation_id="obs_3",
        url="http://local.test/bus",
        page_type="search",
        interactive_elements=[el_from_b, el_to_b, el_opt, el_search_b],
    )
    f_avail = compute_semantic_form_state(ctx, obs3.interactive_elements)
    assert f_avail["field_lifecycle"]["origin"]["lifecycle_state"] == FieldLifecycleState.OPTIONS_AVAILABLE.value
    assert f_avail["active_field"]["slot"] == "origin"
    assert not f_avail["submission_ready"]

    val = BrowserActionValidator()
    # Moving to destination field while origin options are unresolved is blocked
    v_switch = val.validate_action(
        BrowserAction(action=BrowserActionType.TYPE, target="obs_3_e2", value="Nellore", observation_id="obs_3"),
        obs3,
        ctx,
    )
    assert not v_switch.is_valid and v_switch.reason == "PENDING_AUTOCOMPLETE_SELECTION"

    # Clicking Search prematurely is also blocked
    v_sub = val.validate_action(
        BrowserAction(action=BrowserActionType.CLICK, target="obs_3_e9", observation_id="obs_3"),
        obs3,
        ctx,
    )
    assert not v_sub.is_valid and v_sub.reason == "PREREQUISITES_UNSATISFIED"

    # Clicking the matching option IS allowed
    v_opt = val.validate_action(
        BrowserAction(action=BrowserActionType.CLICK, target="obs_3_e3", observation_id="obs_3"),
        obs3,
        ctx,
    )
    assert v_opt.is_valid


def test_wp1_portal_dropdown_outside_form_linked_via_aria_controls():
    html = """<!doctype html><html><head><title>Portal Search</title></head><body>
      <form id="trip_form">
        <label for="p_from">From</label>
        <input id="p_from" role="combobox" aria-autocomplete="list" aria-expanded="true" aria-controls="portal_from_list" value="Bengal" />
        <label for="p_to">To</label>
        <input id="p_to" role="combobox" aria-autocomplete="list" aria-controls="portal_to_list" value="" />
      </form>
      <div id="body_portal_root">
        <ul id="portal_from_list" role="listbox">
          <li role="option">Bengaluru</li>
          <li role="option">Belagavi</li>
        </ul>
      </div>
    </body></html>"""
    analyzer = DOMAnalyzer()
    obs = analyzer.analyze_observation(
        html,
        url="http://local.test/portal",
        obs_id="obs_1",
        goal="Search buses from Bengaluru to Nellore",
        variables={"origin": "Bengaluru", "destination": "Nellore"},
    )
    opt_blr = next(e for e in obs.interactive_elements if e.role == "option" and "Bengaluru" in e.name)
    inp_from = next(e for e in obs.interactive_elements if e.attributes.get("id") == "p_from")
    assert opt_blr.portal_owner_id == inp_from.element_id
    assert "from" in opt_blr.parent_context.lower()

    ctx = BrowserTaskContext(
        task_id="btask_portal",
        goal="Search Bengaluru to Nellore",
        variables={"origin": "Bengaluru", "destination": "Nellore"},
        active_field_slot="origin",
        active_field_id=inp_from.element_id,
    )
    fstate = compute_semantic_form_state(ctx, obs.interactive_elements)
    assert fstate["field_lifecycle"]["origin"]["lifecycle_state"] == FieldLifecycleState.OPTIONS_AVAILABLE.value
    assert fstate["field_lifecycle"]["origin"]["associated_options"][0]["label"] == "Bengaluru"


def test_wp1_ambiguous_similar_options_requests_clarification_and_unique_selects():
    prov = DeterministicDecisionProvider()
    ctx_base = dict(
        goal="Book bus from Springfield",
        current_milestone="SEARCH",
        completed_milestones=[],
        pending_milestones=["SEARCH"],
        user_constraints={},
        relevant_variables={"origin": "Springfield"},
        page_type="search",
        current_url="http://local.test/bus",
        page_title="Bus",
        forms=[],
        selected_values={},
        dialogs=[],
        errors=[],
        recent_actions=[],
        observation_id="obs_4",
    )
    # Tied ambiguous options without exact match ("Springfield, IL" vs "Springfield, MA")
    dec_amb = prov.decide(
        BrowserDecisionPromptBuilder if False else __import__("capabilities.browser.context_builder", fromlist=["BrowserDecisionContext"]).BrowserDecisionContext(
            **ctx_base,
            candidate_elements=[
                {"id": "obs_4_e1", "tag": "input", "role": "combobox", "widget_kind": "typeahead_combobox", "name": "From", "value": "Springfield", "visible": True},
                {"id": "obs_4_e2", "tag": "div", "role": "option", "widget_kind": "option", "name": "Springfield, IL", "parent_context": "From", "visible": True},
                {"id": "obs_4_e3", "tag": "div", "role": "option", "widget_kind": "option", "name": "Springfield, MA", "parent_context": "From", "visible": True},
            ],
            form_state={"field_lifecycle": {"origin": {"lifecycle_state": "OPTIONS_AVAILABLE"}}},
        )
    )
    assert dec_amb is not None
    assert dec_amb.action_type == BrowserActionType.REQUEST_USER
    assert "Springfield, IL" in dec_amb.reason and "Springfield, MA" in dec_amb.reason

    # Two independent controls with similar labels: Origin container wins uniquely when To also has same city label
    from capabilities.browser.context_builder import BrowserDecisionContext

    dec_uniq = prov.decide(
        BrowserDecisionContext(
            **{**ctx_base, "relevant_variables": {"origin": "Bengaluru"}},
            candidate_elements=[
                {"id": "obs_4_e1", "tag": "input", "role": "combobox", "widget_kind": "typeahead_combobox", "name": "From", "value": "Bengaluru", "visible": True},
                {"id": "obs_4_e2", "tag": "div", "role": "option", "widget_kind": "option", "name": "Bengaluru", "parent_context": "To", "visible": True},
                {"id": "obs_4_e3", "tag": "div", "role": "option", "widget_kind": "option", "name": "Bengaluru", "parent_context": "From", "visible": True},
            ],
            form_state={"field_lifecycle": {"origin": {"lifecycle_state": "OPTIONS_AVAILABLE"}}},
        )
    )
    assert dec_uniq is not None
    assert dec_uniq.action_type == BrowserActionType.CLICK
    assert dec_uniq.target_id == "obs_4_e3"


def test_wp1_verification_option_commit_and_upstream_invalidation(tmp_path):
    from persistence.task_state_store import TaskStateStore

    store = TaskStateStore(db_path=str(tmp_path / "e2r_inv.db"))
    btm = BrowserTaskManager(state_store=store)
    ctx = btm.create_task(
        goal="Search Bengaluru to Nellore on 2027-01-01",
        variables={"origin": "Bengaluru", "destination": "Nellore", "date": "2027-01-01"},
        milestones=["NAVIGATE", "SEARCH"],
    )
    ctx.completed_milestones = ["NAVIGATE", "SEARCH"]
    ctx.verified_completed_operations = [
        {"action": "click", "slot": "origin", "selected_option": "Bengaluru", "selection_committed": True, "verified": True},
        {"action": "click", "slot": "destination", "selected_option": "Nellore", "selection_committed": True, "verified": True},
        {"action": "click", "slot": "date", "selected_option": "2027-01-01", "selection_committed": True, "verified": True},
    ]
    ctx.field_states = {
        "origin": {"slot": "origin", "lifecycle_state": "VERIFIED_COMMITTED", "required_value": "Bengaluru", "committed_value": "Bengaluru"},
        "destination": {"slot": "destination", "lifecycle_state": "VERIFIED_COMMITTED", "required_value": "Nellore", "committed_value": "Nellore"},
        "date": {"slot": "date", "lifecycle_state": "VERIFIED_COMMITTED", "required_value": "2027-01-01", "committed_value": "2027-01-01"},
    }
    store.save_browser_task_context(ctx)

    # User updates origin -> origin AND dependent destination & date invalidated; NAVIGATE preserved
    upd = btm.update_constraints(ctx, {"origin": "Hyderabad"})
    assert upd is not None
    assert "NAVIGATE" in upd.completed_milestones
    for slot in ("origin", "destination", "date"):
        assert upd.field_states[slot]["lifecycle_state"] == FieldLifecycleState.INVALIDATED.value
        assert upd.field_states[slot]["invalidated"] is True
    assert all(op.get("invalidated") is True for op in upd.verified_completed_operations)

    # Post-selection verification requires actual popup close or state change
    pre_obs = BrowserObservation(
        observation_id="obs_p",
        url="http://local.test/bus",
        fingerprint="fp_open",
        interactive_elements=[
            SemanticElement(element_id="obs_p_e1", tag="div", role="option", widget_kind="option", name="Hyderabad", parent_context="From")
        ],
    )
    post_unchanged = BrowserObservation(
        observation_id="obs_p2",
        url="http://local.test/bus",
        fingerprint="fp_open",
        interactive_elements=[
            SemanticElement(element_id="obs_p2_e1", tag="div", role="option", widget_kind="option", name="Hyderabad", parent_context="From")
        ],
    )
    ok_noop, _, det_noop = BrowserVerifier.verify_action_outcome(
        BrowserAction(action=BrowserActionType.CLICK, target="obs_p_e1", observation_id="obs_p"),
        pre_obs,
        post_unchanged,
        BrowserActionResult(action="click", success=True),
    )
    assert not ok_noop and det_noop.get("selection_awaiting") is True

    post_committed = BrowserObservation(
        observation_id="obs_p3",
        url="http://local.test/bus",
        fingerprint="fp_closed",
        interactive_elements=[
            SemanticElement(element_id="obs_p3_e1", tag="input", role="combobox", name="From", value="Hyderabad")
        ],
    )
    ok_done, _, det_done = BrowserVerifier.verify_action_outcome(
        BrowserAction(action=BrowserActionType.CLICK, target="obs_p_e1", observation_id="obs_p"),
        pre_obs,
        post_committed,
        BrowserActionResult(action="click", success=True),
    )
    assert ok_done and det_done.get("selection_committed") is True and det_done.get("selected_option") == "Hyderabad"


def test_wp2_wp3_recovery_omits_premature_submit_and_diff_is_self_contained():
    builder = BrowserContextBuilder()
    ctx = BrowserTaskContext(
        task_id="btask_rec_e2r",
        goal="Open bus site and search Bengaluru to Nellore on 2027-01-01",
        variables={"origin": "Bengaluru", "destination": "Nellore", "date": "2027-01-01"},
        current_milestone="INTERACT",
        active_field_slot="origin",
        failed_strategies=[
            {
                "step": 1,
                "action": "click",
                "target": "obs_1_e9",
                "target_label": "Search Buses",
                "reason": "Premature submit blocked on 'Search Buses': required criteria ['origin', 'destination', 'date'] remain UNSATISFIED",
            }
        ],
        last_action_result={
            "action": "click",
            "target": "obs_1_e9",
            "rejected": True,
            "rejection_reason": "PREREQUISITES_UNSATISFIED",
        },
    )
    elems1 = [
        SemanticElement(element_id="obs_1_e1", tag="input", role="combobox", widget_kind="typeahead_combobox", name="From", value="Bengaluru", editable=True),
        SemanticElement(element_id="obs_1_e2", tag="div", role="option", widget_kind="option", name="Bengaluru", parent_context="From"),
        SemanticElement(element_id="obs_1_e9", tag="button", role="button", widget_kind="button", name="Search Buses"),
    ]
    obs1 = BrowserObservation(observation_id="obs_1", url="http://local.test/bus", page_type="search", document_id="doc1", document_epoch=1, visible_text_summary="Kaveri Transit Route Search Header", interactive_elements=elems1)
    builder.build(ctx, obs1)
    # Simulate clean step 2 (no new failure added -> DIFF mode runs while PREREQUISITES_UNSATISFIED remains in failed_strategies)
    elems2 = [
        SemanticElement(element_id="obs_2_e1", tag="input", role="combobox", widget_kind="typeahead_combobox", name="From", value="Bengaluru", editable=True),
        SemanticElement(element_id="obs_2_e2", tag="div", role="option", widget_kind="option", name="Bengaluru", parent_context="From"),
        SemanticElement(element_id="obs_2_e9", tag="button", role="button", widget_kind="button", name="Search Buses"),
    ]
    obs2 = BrowserObservation(observation_id="obs_2", url="http://local.test/bus", page_type="search", document_id="doc1", document_epoch=1, visible_text_summary="Kaveri Transit Route Search Header", interactive_elements=elems2)
    dctx2 = builder.build(ctx, obs2)
    prompt2 = BrowserDecisionPromptBuilder.build_prompt(dctx2)
    assert dctx2.observation_diff["mode"] == "DIFF"
    assert "Base context: Kaveri Transit Route Search Header" in prompt2
    assert "PREMATURE_SUBMIT_OMITTED" in prompt2
    assert "PRIORITY DIRECTIVE: Resolve pending option selection for active field 'origin'" in prompt2
    assert "PREREQUISITES_UNSATISFIED" in prompt2

    # LLMDecisionProvider._context_signature distinguishes rejected active_field states cleanly
    prov = LLMDecisionProvider()
    sig_a = prov._context_signature(dctx2)
    dctx2.active_field = {"slot": "destination", "lifecycle_state": "OPTIONS_AVAILABLE"}
    sig_b = prov._context_signature(dctx2)
    assert sig_a != sig_b
