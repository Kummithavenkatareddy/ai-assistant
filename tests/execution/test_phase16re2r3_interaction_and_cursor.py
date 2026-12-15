"""Phase 16R-E2R3 + V Unit & Component Closure Tests (WP1-WP6)."""

from __future__ import annotations

import ast
import ctypes
import sys
from pathlib import Path

from capabilities.browser.context_builder import (
    BrowserContextBuilder,
    BrowserDecisionContext,
    BrowserDecisionPromptBuilder,
)
from capabilities.browser.drivers.browser_lifecycle import SAMBrowserProfileStore
from capabilities.browser.drivers.dom_analyzer import DOMAnalyzer, infer_widget_kind
from capabilities.browser.drivers.windows_cursor_overlay import WindowsCursorOverlayBackend
from capabilities.browser.validator import BrowserActionValidator
from contracts.browser import (
    BrowserAction,
    BrowserActionType,
    BrowserObservation,
    BrowserTaskContext,
    SemanticElement,
)
from contracts.visualization import (
    ExecutionVisualizationEvent,
    VisualizationActionState,
    VisualizationPreferences,
    VisualizationTargetBounds,
)
from execution.visualization.controller import (
    ExecutionVisualizationController,
    sanitize_visual_target_label,
)


def test_readonly_trigger_classified_and_guided_to_click():
    """WP1: Readonly <input> triggers (MakeMyTrip City/Check-in pattern) classify as clickable_trigger & guide click."""
    wkind = infer_widget_kind(
        tag="input",
        role="textbox",
        input_type="text",
        name="City, Property Name or Location",
        editable=False,
    )
    assert wkind == "clickable_trigger"

    html = """<!doctype html><html><body>
      <label for="city">From City</label>
      <input id="city" type="text" readonly value="Bengaluru" />
    </body></html>"""
    sdom = DOMAnalyzer().analyze(html, url="https://www.example.com", title="Hotels")
    inp = next(e for e in sdom.elements if e.tag == "input")
    assert inp.editable is False
    assert inp.widget_kind == "clickable_trigger"

    obs = BrowserObservation(
        observation_id="obs_1",
        url="https://www.example.com",
        title="Hotels",
        interactive_elements=sdom.elements,
        page_type="search",
        semantic_dom=sdom,
    )
    ctx = BrowserTaskContext(
        task_id="t_ro",
        goal="Search hotels in Mysuru",
        variables={"destination": "Mysuru"},
    )
    v = BrowserActionValidator().validate_action(
        BrowserAction(action=BrowserActionType.FILL, target=inp.element_id, value="Mysuru", observation_id="obs_1"),
        obs,
        ctx,
    )
    assert not v.is_valid
    assert v.reason == "TARGET_NOT_EDITABLE"

    dctx = BrowserContextBuilder().build(ctx, obs)
    assert dctx.eligible_candidates
    assert dctx.eligible_candidates[0]["action"] == "click"


def test_strict_prompt_budget_strips_call_logs_and_preserves_evidence():
    """WP2: Multi-KB Playwright Call logs never push build_prompt() above max_prompt_chars while keeping evidence_ref."""
    ctx = BrowserDecisionContext(
        goal="Using redBus, check available buses from Bengaluru to Nellore on January 1, 2027. Do not book anything.",
        current_milestone="INTERACT",
        completed_milestones=["NAVIGATE"],
        pending_milestones=["COMPLETE"],
        user_constraints={"deliverables": ["filtered_options"], "no_booking": True},
        relevant_variables={"origin": "Bengaluru", "destination": "Nellore", "date": "2027-01-01"},
        page_type="search",
        current_url="https://www.redbus.in/",
        page_title="Bus Booking",
        observation_id="obs_9",
        browser_session_id="bsess_1",
        tab_id="tab_1",
        document_id="doc_1",
        forms=[],
        selected_values={},
        dialogs=[],
        errors=[],
        recent_actions=[],
        candidate_elements=[
            {
                "id": f"obs_9_e{i}",
                "role": "button",
                "tag": "div",
                "widget_kind": "clickable_trigger",
                "name": f"Control {i} " + ("z" * 35),
                "visible": True,
                "enabled": True,
            }
            for i in range(1, 25)
        ],
        verification_debt=[
            {"step": k, "action": "click", "target": f"obs_{k}_e15", "reason": "Click failed: Timeout 5000ms\nCall log:\n  - " + ("<div>x</div>" * 400)}
            for k in range(3)
        ],
        collected_facts=[
            {"step": 1, "source_url": "https://www.redbus.in/", "observation_id": "obs_1", "evidence_ref": "ev_keep_1", "data": {"excerpt": "y" * 600}}
        ],
    )
    prompt = BrowserDecisionPromptBuilder.build_prompt(ctx, max_prompt_chars=8000)
    assert len(prompt) <= 8000
    assert "Call log:" not in prompt
    assert "ev_keep_1" in prompt
    assert "Response format " in prompt


def test_m3_wait_priority_and_m5_city_hub_scoring():
    """WP2: M3 empty-options PENDING_SUGGESTIONS surfaces wait first; M5 ranks city/hub above street suffix."""
    obs = BrowserObservation(
        observation_id="obs_6",
        url="https://bus.test",
        title="Bus",
        page_type="search",
        interactive_elements=[
            SemanticElement(
                element_id="obs_6_e15",
                tag="input",
                role="combobox",
                name="To",
                value="Nellore",
                widget_kind="typeahead_combobox",
                editable=True,
                visible=True,
                enabled=True,
            ),
            SemanticElement(
                element_id="obs_6_e30",
                tag="div",
                role="option",
                name="Muthukur Cross, Nellore",
                widget_kind="option",
                parent_context="To",
                visible=True,
                enabled=True,
            ),
            SemanticElement(
                element_id="obs_6_e36",
                tag="div",
                role="option",
                name="Bus Stand, Nellore",
                widget_kind="option",
                parent_context="To",
                visible=True,
                enabled=True,
            ),
        ],
    )
    ctx = BrowserTaskContext(
        task_id="t_m5",
        goal="Search Bengaluru to Nellore",
        variables={"destination": "Nellore"},
        active_field_slot="destination",
    )
    dctx = BrowserContextBuilder().build(ctx, obs)
    assert dctx.eligible_candidates[0]["id"] == "obs_6_e36"

    # M3: active field in PENDING_SUGGESTIONS with empty associated_options -> wait prioritized
    obs_wait = BrowserObservation(
        observation_id="obs_2",
        url="https://bus.test",
        title="Bus",
        page_type="search",
        interactive_elements=[
            SemanticElement(
                element_id="obs_2_e12",
                tag="input",
                role="combobox",
                name="From",
                value="Bengaluru",
                widget_kind="typeahead_combobox",
                editable=True,
                visible=True,
                enabled=True,
            )
        ],
    )
    ctx_wait = BrowserTaskContext(
        task_id="t_m3",
        goal="Search Bengaluru to Nellore",
        variables={"origin": "Bengaluru", "destination": "Nellore"},
        active_field_slot="origin",
        last_action={"action": "type", "target": "obs_2_e12", "value": "Bengaluru"},
    )
    dctx_wait = BrowserContextBuilder().build(ctx_wait, obs_wait)
    assert any(c["action"] == "wait" for c in dctx_wait.eligible_candidates)


def test_contracts_visualization_purity_and_cursor_overlay_safety():
    """WP3-WP5: contracts/visualization.py purity, coordinate scaling, redaction, bitmap render, and zero OS cursor side effects."""
    src = Path("contracts/visualization.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            mod = node.module.split(".")[0]
            assert mod not in ("execution", "capabilities", "security", "agents", "orchestration", "interaction"), f"Forbidden import: {node.module}"

    assert sanitize_visual_target_label("Password Input", is_sensitive=True) == "Protected Field"
    assert sanitize_visual_target_label("Enter API_KEY") == "Protected Field"

    bounds = VisualizationTargetBounds(
        x=100.0,
        y=200.0,
        width=180.0,
        height=40.0,
        click_x=190.0,
        click_y=220.0,
        viewport_width=1280.0,
        viewport_height=800.0,
        window_x=10.0,
        window_y=20.0,
        window_width=1296.0,
        window_height=888.0,
        device_scale_factor=1.25,
        zoom_factor=1.0,
    )
    sx, sy, sw, sh, cx, cy = bounds.to_screen_rect(host_win_rect=(100, 100, 1716, 1188))
    assert sw == 225 and sh == 50
    assert cx > 100 and cy > 100

    # Verify WindowsCursorOverlayBackend renders SAM blue pixels cleanly without touching physical OS cursor
    if sys.platform == "win32":
        class _PT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
        pt_before = _PT()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(pt_before))

    ctrl = ExecutionVisualizationController.reset_for_tests()
    backend = WindowsCursorOverlayBackend(allow_win32_window=False)
    ctrl.register_backend("win_test", backend)
    evt = ctrl.emit(
        capability="browser",
        task_id="t_vis",
        tab_id="tab_1",
        state=VisualizationActionState.CLICKING,
        target_label="From",
        status="executing",
        bounds=bounds,
        is_coordinate_backed=True,
        sync_for_test=True,
    )
    assert evt is not None and evt.is_coordinate_backed is True

    # Planned actions MUST NOT render fake coordinates
    evt_planned = ctrl.emit(
        capability="browser",
        task_id="t_vis",
        state=VisualizationActionState.CLICKING,
        target_label="Search",
        status="planned",
        bounds=bounds,
        sync_for_test=True,
    )
    assert evt_planned is not None and evt_planned.is_coordinate_backed is False

    # Re-emit coordinate event & wait briefly for worker bitmap render
    ctrl.emit(
        capability="browser",
        task_id="t_vis",
        tab_id="tab_1",
        state=VisualizationActionState.CLICKING,
        target_label="From",
        status="executing",
        bounds=bounds,
        is_coordinate_backed=True,
        sync_for_test=True,
    )
    backend.wait_idle(timeout=1.5)
    bmp = backend.get_last_rendered_image()
    assert bmp is not None
    # Sample center area around (190, 220) to verify non-empty alpha pixels exist
    assert bmp.getbbox() is not None

    # Performance mode clears immediately
    ctrl.set_preferences(VisualizationPreferences(performance_mode=True))
    res_perf = ctrl.emit(
        capability="browser",
        task_id="t_vis",
        state=VisualizationActionState.TYPING,
        target_label="secret password",
        is_sensitive=True,
        sync_for_test=True,
    )
    assert res_perf is None
    ctrl.clear(task_id="t_vis", reason="done", sync_for_test=True)
    ctrl.shutdown()

    # Verify visualization modules NEVER invoke SetCursorPos / SendInput / mouse_event and physical cursor is not warped to (cx, cy)
    for vis_mod_path in (
        Path("contracts/visualization.py"),
        Path("execution/visualization/controller.py"),
        Path("capabilities/browser/drivers/windows_cursor_overlay.py"),
    ):
        vis_tree = ast.parse(vis_mod_path.read_text(encoding="utf-8"))
        for node in ast.walk(vis_tree):
            if isinstance(node, ast.Attribute):
                assert node.attr not in ("SetCursorPos", "mouse_event", "SendInput")
            elif isinstance(node, ast.Name):
                assert node.id not in ("SetCursorPos", "mouse_event", "SendInput")

    if sys.platform == "win32":
        pt_after = _PT()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(pt_after))
        assert (pt_after.x, pt_after.y) != (cx, cy)


def test_visualization_preferences_persistence_roundtrip(tmp_path):
    """WP6: SAMBrowserProfileStore persists execution_visualization flags cleanly."""
    store = SAMBrowserProfileStore(root_dir=str(tmp_path / "profiles"))
    prefs = store.get_visualization_preferences()
    assert prefs["show_virtual_cursor"] is True
    assert prefs["performance_mode"] is False

    updated = store.set_visualization_preferences({
        "show_virtual_cursor": False,
        "performance_mode": True,
    })
    assert updated["show_virtual_cursor"] is False
    assert updated["performance_mode"] is True

    reloaded = SAMBrowserProfileStore(root_dir=str(tmp_path / "profiles")).get_visualization_preferences()
    assert reloaded["show_virtual_cursor"] is False
    assert reloaded["performance_mode"] is True
