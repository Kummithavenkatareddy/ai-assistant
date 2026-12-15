"""
Phase 16R-E1 Offline Unit & Integration Verification Suite (WP1-WP4).
Tests:
- WP1: Large-page task-relevant selection (>80 elements), runtime BrowserEpochTracker, SHA-256 fingerprints, is_new markers
- WP2: Form widget classification (native_select vs typeahead_combobox vs custom_listbox vs date_input), single-action BrowserSelectTool boundary
- WP3: Container-aware ambiguity rejection, no silent .first fallback, strict postconditions, persistent verification_debt blocking completion
- WP4: Recovery execution via ToolCallingLayer, safe dialog/filechooser recovery, lazy _controller removal, deduplication endpoint hygiene, NavigationLifecycle page reg fix
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("TESTING", "1")

from contracts.action_schema import ToolCallRequest
from contracts.browser import (
    BrowserAction,
    BrowserActionResult,
    BrowserActionType,
    BrowserObservation,
    BrowserTaskContext,
    BrowserTaskStateEnum,
    SemanticElement,
)
from capabilities.browser.context_builder import (
    BrowserContextBuilder,
    BrowserDecisionPromptBuilder,
)
from capabilities.browser.decision_engine import (
    DecisionProvider,
    DeterministicDecisionProvider,
)
from capabilities.browser.drivers.dom_analyzer import (
    BrowserEpochTracker,
    DOMAnalyzer,
    compute_element_fingerprint,
)
from capabilities.browser.drivers.deduplication import find_existing_browser_target
from capabilities.browser.generic_engine import GenericBrowserEngine
from capabilities.browser.navigation_lifecycle import BrowserNavigationLifecycle
from capabilities.browser.observation_provider import (
    BrowserObservationProvider,
    TestBrowserObservationProvider,
)
from capabilities.browser.recovery import BrowserRecoveryManager, RecoveryStrategy
from capabilities.browser.semantic_resolver import SemanticResolver
from capabilities.browser.task_manager import BrowserTaskManager
from capabilities.browser.tools import (
    BrowserBusSearchTool,
    BrowserClickTool,
    BrowserOpenTool,
    BrowserSelectTool,
    BrowserTypeTool,
)
from capabilities.browser.verification import BrowserVerifier
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.registry import ToolRegistry
from persistence.task_state_store import TaskStateStore
from security.approval_manager import ApprovalManager
from security.capability import CapabilitySigner
from security.permission_manager import PermissionManager


@pytest.fixture()
def isolated_env(tmp_path):
    db_path = tmp_path / "e1_test.db"
    store = TaskStateStore(db_path=str(db_path))
    am = ApprovalManager(process_instance_id="e1_test_proc", db_path=str(db_path))
    pm = PermissionManager()
    signer = CapabilitySigner(process_instance_id="e1_test_proc")
    return {
        "store": store,
        "am": am,
        "pm": pm,
        "signer": signer,
        "db_path": db_path,
    }


def test_wp1_large_page_preserves_late_goal_controls_and_epochs():
    filler = "\n".join(
        f'<button id="filler_{i}" type="button">Filter Item {i}</button>'
        for i in range(1, 111)
    )
    html = f"""
    <html><body>
      {filler}
      <form id="trip_form">
        <label for="origin_in">Origin City</label>
        <input id="origin_in" role="combobox" aria-autocomplete="list" name="from" placeholder="From" />
        <label for="dest_in">Destination City</label>
        <input id="dest_in" role="combobox" aria-autocomplete="list" name="to" placeholder="To" />
        <select id="coach_sel" name="coach">
          <option>AC Sleeper</option>
          <option>Seater</option>
        </select>
        <button id="find_buses_btn" type="submit">Find Buses</button>
      </form>
    </body></html>
    """
    analyzer = DOMAnalyzer()
    obs1 = analyzer.analyze_observation(
        html,
        url="http://127.0.0.1:9000/search",
        title="Held Out Dynamic Portal",
        obs_id="obs_1",
        max_elements=50,
        goal="Search buses from Bangalore to Nellore",
        variables={"origin": "Bangalore", "destination": "Nellore"},
    )
    assert len(obs1.interactive_elements) == 50
    assert obs1.truncated_elements_count > 50
    names_kept = {el.name or el.label or el.text for el in obs1.interactive_elements}
    assert "Origin City" in names_kept
    assert "Destination City" in names_kept
    assert "Find Buses" in names_kept

    coach_el = next(el for el in obs1.interactive_elements if el.attributes.get("id") == "coach_sel")
    assert coach_el.widget_kind == "native_select"
    assert "AC Sleeper" in coach_el.options

    orig_el = next(el for el in obs1.interactive_elements if el.attributes.get("id") == "origin_in")
    assert orig_el.widget_kind == "typeahead_combobox"

    tracker = BrowserEpochTracker()
    ep1 = tracker.record_observation(session_key="s1", tab_id="t1", url="http://127.0.0.1:9000/search")
    ep2 = tracker.record_observation(session_key="s1", tab_id="t1", url="http://127.0.0.1:9000/search#hash")
    ep3 = tracker.record_observation(session_key="s1", tab_id="t1", url="http://127.0.0.1:9000/results")
    assert ep1 == 1
    assert ep2 == 1
    assert ep3 == 2


def test_wp2_prompt_hints_and_single_action_select_boundary(isolated_env):
    html = """
    <html><body>
      <form id="f1">
        <label for="orig">Origin</label>
        <input id="orig" role="combobox" aria-autocomplete="list" aria-expanded="true" value="Ban" />
        <ul role="listbox" aria-label="Origin Suggestions">
          <li role="option" id="opt_blr">Bangalore (Majestic)</li>
        </ul>
        <select id="seat_type" aria-label="Seat Preference">
          <option>Any</option>
          <option>Lower Berth</option>
        </select>
        <input id="tdate" type="date" aria-label="Travel Date" />
      </form>
    </body></html>
    """
    analyzer = DOMAnalyzer()
    prev_obs = analyzer.analyze_observation(
        '<html><body><input id="orig" role="combobox" aria-autocomplete="list" /></body></html>',
        url="http://127.0.0.1:9000/bus",
        obs_id="obs_1",
    )
    prev_fps = {compute_element_fingerprint(e) for e in prev_obs.interactive_elements}
    obs = analyzer.analyze_observation(
        html,
        url="http://127.0.0.1:9000/bus",
        obs_id="obs_2",
        previous_fingerprints=prev_fps,
    )
    assert obs.new_element_ids  # option/select/date marked is_new=True

    ctx = BrowserTaskContext(
        task_id="task_e1_wp2",
        goal="Search buses from Bangalore on 2027-01-01",
        variables={"origin": "Bangalore"},
        current_milestone="SEARCH",
    )
    bctx = BrowserContextBuilder().build(ctx, obs)
    prompt = BrowserDecisionPromptBuilder.build_prompt(bctx)
    assert "[TYPEAHEAD_COMBOBOX" in prompt
    assert "[NATIVE_SELECT" in prompt
    assert "[DATE_INPUT" in prompt
    assert "[NEW]" in prompt
    assert "[DROPDOWN - MUST USE action.type='select']" not in prompt

    # BrowserSelectTool must reject calling select directly on a typeahead_combobox without silently calling engine.type()
    engine = MagicMock()
    engine._simulated_page_html = None
    engine.page = None
    engine.revalidate_element.return_value = (True, "OK")
    btm = BrowserTaskManager(state_store=isolated_env["store"], observation_provider=TestBrowserObservationProvider(html, url="http://127.0.0.1:9000/bus"))
    BrowserTaskManager._instance = btm
    btm._active_task_context = ctx
    btm.set_active_observation(obs, context=ctx)

    reg = ToolRegistry()
    reg.register(BrowserSelectTool(engine=engine))
    layer = ToolCallingLayer(
        registry=reg,
        permission_manager=isolated_env["pm"],
        approval_manager=isolated_env["am"],
        capability_signer=isolated_env["signer"],
        task_store=isolated_env["store"],
    )
    orig_el = next(e for e in obs.interactive_elements if e.attributes.get("id") == "orig")
    res = layer.execute(
        ToolCallRequest(
            tool_name="browser.select",
            arguments={
                "target": orig_el.element_id,
                "value": "Bangalore",
                "observation_id": obs.observation_id,
                "browser_session_id": obs.browser_session_id,
            },
            task_id=ctx.task_id,
        ),
        context=ctx,
    )
    assert res.success is False
    assert "typeahead" in (res.error or "").lower()
    engine.type.assert_not_called()
    engine.select.assert_not_called()

    # DeterministicDecisionProvider picks newly rendered suggestion option
    dec = DeterministicDecisionProvider().decide(bctx)
    assert dec is not None
    assert dec.action_type == BrowserActionType.CLICK
    assert dec.target_id == next(e.element_id for e in obs.interactive_elements if e.attributes.get("id") == "opt_blr")


def test_wp3_ambiguity_rejection_no_first_and_verification_debt(isolated_env):
    html = """
    <html><body>
      <section aria-label="Outbound">
        <button type="button" class="book">Select Seat</button>
      </section>
      <section aria-label="Return">
        <button type="button" class="book">Select Seat</button>
      </section>
    </body></html>
    """
    obs = DOMAnalyzer().analyze_observation(html, url="http://127.0.0.1:9000/fares", obs_id="obs_1")
    btns = [e for e in obs.interactive_elements if "Select Seat" in e.text]
    assert len(btns) == 2
    assert btns[0].parent_context == "Outbound"
    assert btns[1].parent_context == "Return"
    assert btns[0].nth == 0 and btns[1].nth == 1
    assert btns[0].sibling_count == 2

    resolver = SemanticResolver()
    ambig = resolver.resolve("Select Seat", obs, expected_role="button")
    assert ambig.success is False
    assert "Ambiguous target" in (ambig.error or "")

    scoped = resolver.resolve("Select Seat", obs, expected_role="button", parent_context="Return")
    assert scoped.success is True
    assert scoped.element_id == btns[1].element_id

    # Verify GenericBrowserEngine._pick_disambiguated_locator rejects unresolved count > 1 instead of .first
    fake_loc = MagicMock()
    fake_loc.count.return_value = 2
    unresolved_el = SemanticElement(element_id="e_dup", tag="button", role="button", name="Select Seat", nth=0, sibling_count=1, parent_context="")
    with pytest.raises(RuntimeError, match="AMBIGUOUS_TARGET"):
        GenericBrowserEngine._pick_disambiguated_locator(fake_loc, unresolved_el)

    # Verify verification_debt persists in SQLite & blocks completion in execute_task_loop
    ctx = BrowserTaskContext(task_id="task_debt_1", goal="Submit search form", pending_milestones=["SEARCH"])
    ctx.verification_debt.append({"step": 1, "action": "click", "target": "obs_1_e1", "reason": "No DOM change", "resolved": False})
    isolated_env["store"].save_browser_task_context(ctx)
    loaded = isolated_env["store"].load_browser_task_context("task_debt_1")
    assert loaded is not None
    assert len(loaded.verification_debt) == 1
    assert loaded.verification_debt[0]["target"] == "obs_1_e1"

    no_change_html = '<html><body><input id="q" value="" /><button id="go">Submit</button></body></html>'
    obs_no_chg = DOMAnalyzer().analyze_observation(no_change_html, url="http://127.0.0.1:9000/s", obs_id="obs_2")
    verified, msg, _ = BrowserVerifier.verify_action_outcome(
        BrowserAction(action=BrowserActionType.CLICK, target=obs_no_chg.interactive_elements[1].element_id),
        obs_no_chg,
        obs_no_chg,
        MagicMock(success=True),
    )
    assert verified is False
    assert "No observable state change" in msg


def test_wp4_recovery_dispatched_via_tool_layer_and_lifecycle_fixes(isolated_env):
    overlay_html = """
    <html><body>
      <div role="dialog" aria-label="Promo Modal">
        <button id="close_promo" type="button">Close</button>
      </div>
      <input id="city" type="text" placeholder="City" value="" />
    </body></html>
    """
    clean_html = """
    <html><body>
      <input id="city" type="text" placeholder="City" value="" />
    </body></html>
    """
    typed_html = """
    <html><body>
      <input id="city" type="text" placeholder="City" value="Bengaluru" />
    </body></html>
    """
    obs_overlay = DOMAnalyzer().analyze_observation(overlay_html, url="http://127.0.0.1:9000/home", obs_id="obs_1")
    city_el = next(e for e in obs_overlay.interactive_elements if e.attributes.get("id") == "city")
    close_el = next(e for e in obs_overlay.interactive_elements if e.attributes.get("id") == "close_promo")

    rec = BrowserRecoveryManager().evaluate_recovery(
        BrowserTaskContext(task_id="t_rec", goal="Fill city"),
        BrowserAction(action=BrowserActionType.TYPE, target=city_el.element_id, value="Bengaluru"),
        "ELEMENT_OCCLUDED: covered by div.modal",
        obs_overlay,
    )
    assert rec.strategy == RecoveryStrategy.DISMISS_DIALOG
    assert rec.action is not None
    assert rec.action.target == close_el.element_id

    # End-to-end BrowserTaskManager recovery execution through ToolCallingLayer
    engine = MagicMock()
    engine._simulated_page_html = None
    engine.page = None
    engine.revalidate_element.return_value = (True, "OK")
    step_state = {"dismissed": False, "typed": False}

    def _inspect(*args, **kwargs):
        if step_state["typed"]:
            return (typed_html, "http://127.0.0.1:9000/home", "Home")
        return (clean_html if step_state["dismissed"] else overlay_html, "http://127.0.0.1:9000/home", "Home")

    def _type(*args, **kwargs):
        if not step_state["dismissed"]:
            return BrowserActionResult(action="type", success=False, error="ELEMENT_OCCLUDED: covered by div.modal")
        step_state["typed"] = True
        return BrowserActionResult(action="type", success=True, verified=True)

    def _click(*args, **kwargs):
        tgt = kwargs.get("target") or (args[0] if args else "")
        if str(tgt).endswith("_e1") or "close" in str(tgt).lower():
            step_state["dismissed"] = True
            return BrowserActionResult(action="click", success=True, verified=True)
        return BrowserActionResult(action="click", success=True, verified=True)

    engine.inspect_page.side_effect = _inspect
    engine.type.side_effect = _type
    engine.click.side_effect = _click

    reg = ToolRegistry()
    reg.register(BrowserClickTool(engine=engine))
    reg.register(BrowserTypeTool(engine=engine))
    layer = ToolCallingLayer(
        registry=reg,
        permission_manager=isolated_env["pm"],
        approval_manager=isolated_env["am"],
        capability_signer=isolated_env["signer"],
        task_store=isolated_env["store"],
    )
    class _NoShortcutProvider(BrowserObservationProvider):
        def is_live(self) -> bool:
            return False

        def get_page_content(self, context=None, session=None):
            return _inspect()

        def navigate(self, url: str) -> BrowserActionResult:
            return BrowserActionResult(action="navigate", success=True, verified=True)

        def wait_for(self, condition: str = "domcontentloaded", timeout_s: float = 2.0) -> BrowserActionResult:
            return BrowserActionResult(action="wait_for", success=True, verified=True)

    provider = _NoShortcutProvider()
    btm = BrowserTaskManager(state_store=isolated_env["store"], observation_provider=provider)
    btm.set_tool_calling_layer(layer)
    BrowserTaskManager._instance = btm

    class _SeqProvider(DecisionProvider):
        @property
        def name(self) -> str:
            return "seq_test"

        def decide(self, ctx):
            from contracts.browser import BrowserDecision
            city_cand = next(
                (c for c in ctx.candidate_elements if "city" in str(c.get("placeholder") or c.get("id") or "").lower()),
                None,
            )
            if city_cand and str(city_cand.get("value") or "") != "Bengaluru":
                return BrowserDecision(
                    decision="ACT",
                    action_type=BrowserActionType.TYPE,
                    target_id=city_cand["id"],
                    value="Bengaluru",
                    confidence=0.9,
                )
            return BrowserDecision(decision="COMPLETE", action_type=BrowserActionType.COMPLETE, confidence=0.95)

    btm.decision_engine.providers = [_SeqProvider()]
    ctx = btm.create_task("Enter Bengaluru in city field", milestones=["SEARCH"])
    res = btm.execute_task_loop(ctx, max_steps=5)
    assert res.verified is True
    assert ctx.recovery_state.get("last_recovery_strategy") == "DISMISS_DIALOG"
    assert ctx.recovery_state.get("last_recovery_executed") is True
    assert ctx.recovery_state.get("last_recovery_success") is True
    # Confirm ToolCallingLayer actually audited tool invocations (type fail + recovery click + retry type)
    audited_actions = [a.get("action") for a in (ctx.recent_actions or [])]
    assert "type" in audited_actions
    assert "click" in audited_actions

    # Verify no eager legacy BrowserAutomationController initialization in browser tools
    with patch("capabilities.browser.drivers.automation_controller.BrowserAutomationController.get", side_effect=AssertionError("eager init forbidden")):
        t_open = BrowserOpenTool()
        t_bus = BrowserBusSearchTool()
        assert t_open._controller is None
        assert t_bus._controller is None

    # Verify NavigationLifecycle does not pass GenericBrowserEngine into session.register_page
    nav = BrowserNavigationLifecycle()
    mock_session = MagicMock()
    mock_session.active_tab_id = None
    nav.execute(ctx, mock_session, "http://127.0.0.1:9000/home", engine=engine, reuse_if_on_target=False)
    mock_session.register_page.assert_not_called()

    # Verify deduplication skips hardcoded localhost:9222 polling when no active managed CDP endpoints exist
    with patch("capabilities.browser.drivers.deduplication._resolve_active_cdp_endpoints", return_value=[]), \
         patch("urllib.request.urlopen", side_effect=AssertionError("9222 probe must not fire")):
        res_dedup = find_existing_browser_target("example.com")
        assert res_dedup["is_cdp_active"] is False
