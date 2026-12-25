"""Phase P1-C Unit & Integration Tests: Selective Visual Grounding, Safety, Geometry & §4 Closures."""

from __future__ import annotations

import base64
import math
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from capabilities.browser.context_builder import (
    BrowserContextBuilder,
    BrowserDecisionContext,
    evaluate_location_specificity,
)
from capabilities.browser.decision_engine import (
    BrowserDecisionEngine,
    DeterministicDecisionProvider,
)
from capabilities.browser.dynamic_ui_tracker import (
    classify_action_safety,
    classify_interruption,
)
from capabilities.browser.generic_engine import GenericBrowserEngine
from capabilities.browser.validator import BrowserActionValidator
from capabilities.browser.verification import BrowserVerifier
from capabilities.browser.visual_fallback import (
    VisualFallbackResolver,
    discover_eligible_vision_providers,
    evaluate_visual_escalation,
    is_consequential_visual_target,
    is_dom_grounding_insufficient,
    transform_visual_coordinates,
    validate_visual_action_freshness,
)
from contracts.browser import (
    ActionSafetyClass,
    BrowserAction,
    BrowserActionType,
    BrowserObservation,
    BrowserTaskContext,
    CoordinateSpace,
    InterruptionCategory,
    ScreenshotGeometry,
    SemanticElement,
    VisualGroundingStatus,
)
from security.safety_controller import (
    SafetyController,
    get_safety_controller,
    set_safety_controller,
)


def _dummy_png_b64(tag: str = "a") -> str:
    # Small deterministic valid-looking base64 payload for unit tests with injected vision_client
    raw = (b"\x89PNG\r\n\x1a\n" + tag.encode("utf-8") * 16)
    return base64.b64encode(raw).decode("ascii")


def _make_dctx(**overrides) -> BrowserDecisionContext:
    defaults = dict(
        goal="Perform action",
        current_milestone="INTERACT",
        completed_milestones=[],
        pending_milestones=[],
        user_constraints={},
        relevant_variables={},
        page_type="generic",
        current_url="https://app.test/",
        page_title="Test Page",
        candidate_elements=[],
        forms=[],
        selected_values={},
        dialogs=[],
        errors=[],
        recent_actions=[],
    )
    defaults.update(overrides)
    return BrowserDecisionContext(**defaults)


class _DummyToken:
    def __init__(self, cancelled: bool = False):
        self.is_cancelled = cancelled


# ---------------------------------------------------------------------------
# §4.1 Action safety taxonomy
# ---------------------------------------------------------------------------

def test_p1c_action_safety_taxonomy_state_dependent_actions():
    assert classify_action_safety(BrowserAction(action=BrowserActionType.SCROLL, direction="down")) == ActionSafetyClass.REVERSIBLE
    assert classify_action_safety(BrowserAction(action=BrowserActionType.FOCUS, target="e1")) == ActionSafetyClass.REVERSIBLE
    assert classify_action_safety(BrowserAction(action=BrowserActionType.CHECK, target="e1")) == ActionSafetyClass.REVERSIBLE
    assert classify_action_safety(BrowserAction(action=BrowserActionType.UNCHECK, target="e1")) == ActionSafetyClass.REVERSIBLE
    assert classify_action_safety(BrowserAction(action=BrowserActionType.NAVIGATE, target="https://a.test")) == ActionSafetyClass.REVERSIBLE
    assert classify_action_safety(BrowserAction(action=BrowserActionType.REFRESH)) == ActionSafetyClass.REVERSIBLE
    assert classify_action_safety(
        BrowserAction(action=BrowserActionType.CLICK, target="e1"),
        element=SemanticElement(element_id="e1", role="checkbox", name="Filter"),
    ) == ActionSafetyClass.REVERSIBLE
    assert classify_action_safety(
        BrowserAction(action=BrowserActionType.CLICK, target="e2"),
        element=SemanticElement(element_id="e2", role="switch", name="Dark mode"),
    ) == ActionSafetyClass.REVERSIBLE
    assert classify_action_safety(
        BrowserAction(action=BrowserActionType.CLICK, target="e3"),
        element=SemanticElement(element_id="e3", role="button", name="Accept Cookies"),
    ) == ActionSafetyClass.DUPLICATE_RISK
    assert classify_action_safety(
        BrowserAction(action=BrowserActionType.CLICK, target="e4"),
        element=SemanticElement(element_id="e4", role="button", name="Manage Cookie Preferences"),
    ) == ActionSafetyClass.DUPLICATE_RISK
    assert classify_action_safety(
        BrowserAction(action=BrowserActionType.CLICK, target="e5"),
        element=SemanticElement(element_id="e5", role="button", name="Pay Now"),
    ) == ActionSafetyClass.IRREVERSIBLE


# ---------------------------------------------------------------------------
# §4.2 Cookie and consent handling
# ---------------------------------------------------------------------------

def test_p1c_cookie_banner_prefers_non_consent_and_blocks_opt_in():
    obs_optin_only = BrowserObservation(
        observation_id="ck1",
        url="https://example.test/",
        dialogs=[{"open": True, "title": "Cookie Consent"}],
        visible_text_summary="We use cookies for analytics and ads.",
        interactive_elements=[
            SemanticElement(element_id="ck1_e1", tag="button", role="button", name="Accept Cookies", parent_context="cookie dialog"),
            SemanticElement(element_id="ck1_e2", tag="button", role="button", name="Manage Preferences", parent_context="cookie dialog"),
        ],
    )
    cat, cand, _ = classify_interruption(obs_optin_only)
    assert cat == InterruptionCategory.CONSEQUENTIAL
    assert cand is None

    obs_with_close = BrowserObservation(
        observation_id="ck2",
        url="https://example.test/",
        dialogs=[{"open": True, "title": "Cookie Consent"}],
        visible_text_summary="We use cookies for analytics and ads.",
        interactive_elements=[
            SemanticElement(element_id="ck2_e1", tag="button", role="button", name="Accept All Cookies", parent_context="cookie dialog"),
            SemanticElement(element_id="ck2_e2", tag="button", role="button", name="Necessary Only", parent_context="cookie dialog"),
        ],
    )
    cat2, cand2, _ = classify_interruption(obs_with_close)
    assert cat2 == InterruptionCategory.SAFE_TO_DISMISS
    assert cand2 is not None and cand2["id"] == "ck2_e2"


# ---------------------------------------------------------------------------
# §4.3 Geographic identity specificity
# ---------------------------------------------------------------------------

def test_p1c_geographic_identity_distinguishes_city_and_station():
    assert evaluate_location_specificity("Bengaluru", "Bengaluru") == "exact"
    assert evaluate_location_specificity("Bengaluru", "Bangalore") == "city_alias"
    assert evaluate_location_specificity("Bengaluru", "Bangalore Majestic") == "specific_sublocation"
    assert evaluate_location_specificity("Bengaluru", "Bangalore Airport") == "specific_sublocation"
    assert evaluate_location_specificity("Bengaluru", "Chennai") == "mismatch"

    dec = DeterministicDecisionProvider()._match_search_inputs(
        [
            {"id": "o1", "role": "option", "widget_kind": "option", "name": "Bangalore Majestic", "parent_context": "From"},
            {"id": "o2", "role": "option", "widget_kind": "option", "name": "Bangalore Silk Board", "parent_context": "From"},
        ],
        {"origin": "Bengaluru"},
    )
    assert dec is not None
    assert dec.action_type == BrowserActionType.REQUEST_USER


# ---------------------------------------------------------------------------
# §4.4 Complete 4-combination configuration matrix
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("aria_flag,tracker_flag", [("0", "0"), ("1", "0"), ("0", "1"), ("1", "1")])
def test_p1c_config_flag_matrix_preserves_safety(monkeypatch, aria_flag, tracker_flag):
    monkeypatch.setenv("SAM_USE_PLAYWRIGHT_ARIA_REF", aria_flag)
    monkeypatch.setenv("SAM_DYNAMIC_UI_STATE_TRACKER", tracker_flag)
    monkeypatch.setenv("SAM_VISUAL_ESCALATION_ENABLED", "0")

    ctx = BrowserTaskContext(
        task_id=f"mtx_{aria_flag}_{tracker_flag}",
        goal="Search buses from Bengaluru to Nellore",
        variables={"origin": "Bengaluru", "destination": "Nellore"},
    )
    obs = BrowserObservation(
        observation_id="obs_m",
        url="https://bus.test/",
        interactive_elements=[
            SemanticElement(element_id="obs_m_e1", tag="input", role="combobox", widget_kind="typeahead_combobox", name="From", editable=True),
            SemanticElement(element_id="obs_m_e2", tag="button", role="button", name="Search Buses"),
        ],
    )
    dctx = BrowserContextBuilder().build(ctx, obs, retrieve_relevant_memories=False)
    assert isinstance(dctx.form_state, dict)
    # Visual escalation stays disabled across all combinations unless explicitly turned on
    ok_esc, why_esc = evaluate_visual_escalation(dctx)
    assert not ok_esc and why_esc == "visual_escalation_disabled"


# ---------------------------------------------------------------------------
# §4.5 Playwright reproducibility pin
# ---------------------------------------------------------------------------

def test_p1c_requirements_pins_playwright_1_62_0():
    req_txt = (Path(__file__).resolve().parents[2] / "requirements.txt").read_text(encoding="utf-8")
    assert "playwright==1.62.0" in req_txt


# ---------------------------------------------------------------------------
# §5 Selective visual escalation policy & rollback
# ---------------------------------------------------------------------------

def test_p1c_escalation_policy_blocks_non_escalatable_and_enforces_budgets(monkeypatch):
    monkeypatch.setenv("SAM_VISUAL_ESCALATION_ENABLED", "1")
    ctx_canvas = _make_dctx(
        goal="Click chart button",
        current_url="https://app.test/chart",
        candidate_elements=[{"id": "c1", "tag": "canvas", "role": "img", "visible": True, "enabled": True}],
    )
    ok, why = evaluate_visual_escalation(ctx_canvas, action_attempts=0, task_attempts=0)
    assert ok and why == "canvas_control"

    for blocked in (
        "PERMISSION_DENIED",
        "CANCELLED",
        "EMERGENCY_STOP",
        "CAPTCHA_REQUIRED",
        "PRIVACY_BLOCKED",
        "SAFETY_BLOCKED",
    ):
        ok_b, why_b = evaluate_visual_escalation(ctx_canvas, last_failure_reason=blocked)
        assert not ok_b and blocked in why_b

    ok_ba, why_ba = evaluate_visual_escalation(ctx_canvas, action_attempts=1, max_per_action=1)
    assert not ok_ba and "visual_action_budget_exhausted" in why_ba

    ok_bt, why_bt = evaluate_visual_escalation(ctx_canvas, task_attempts=3, max_per_task=3)
    assert not ok_bt and "visual_task_budget_exhausted" in why_bt

    # Disabled rollback flag stops visual escalation completely
    monkeypatch.setenv("SAM_VISUAL_ESCALATION_ENABLED", "0")
    ok_off, why_off = evaluate_visual_escalation(ctx_canvas)
    assert not ok_off and why_off == "visual_escalation_disabled"


def test_p1c_decision_engine_does_not_call_vlm_when_flag_off(monkeypatch):
    monkeypatch.setenv("SAM_VISUAL_ESCALATION_ENABLED", "0")
    ctx_canvas = _make_dctx(
        goal="Click canvas button",
        current_url="https://app.test/canvas",
        candidate_elements=[{"id": "c1", "tag": "canvas", "role": "img", "visible": True, "enabled": True}],
    )
    eng = BrowserDecisionEngine(providers=[], enable_visual_fallback=True)
    with patch("capabilities.browser.visual_fallback.VisualFallbackResolver.resolve") as mock_res:
        dec = eng.decide(ctx_canvas)
        mock_res.assert_not_called()
        assert dec.decision == "NO_MATCH"


def test_p1c_cloud_providers_excluded_in_local_only_mode(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("SAM_CLOUD_INFERENCE_ALLOWED", "1")
    eligible = discover_eligible_vision_providers(privacy_sensitive=False, local_only=True)
    assert all(not p.startswith(("gemini", "openrouter", "openai")) for p in eligible)


# ---------------------------------------------------------------------------
# §7 Coordinate transform math
# ---------------------------------------------------------------------------

def test_p1c_coordinate_transforms_and_invalid_rejections():
    g_css = ScreenshotGeometry(coordinate_space=CoordinateSpace.CSS_VIEWPORT, image_width=1280, image_height=800, viewport_width=1280, viewport_height=800, frame_offset_x=20, frame_offset_y=10)
    assert transform_visual_coordinates(100, 200, g_css) == ((120, 210), "OK")

    g_dpr = ScreenshotGeometry(coordinate_space=CoordinateSpace.DEVICE_PIXEL, image_width=2560, image_height=1600, viewport_width=1280, viewport_height=800, device_scale_factor=2.0)
    assert transform_visual_coordinates(200, 400, g_dpr) == ((100, 200), "OK")

    g_doc = ScreenshotGeometry(coordinate_space=CoordinateSpace.DOCUMENT, image_width=1280, image_height=2000, viewport_width=1280, viewport_height=800, scroll_x=0, scroll_y=300)
    assert transform_visual_coordinates(100, 500, g_doc) == ((100, 200), "OK")

    g_crop = ScreenshotGeometry(coordinate_space=CoordinateSpace.CROPPED_IMAGE, image_width=400, image_height=300, viewport_width=1280, viewport_height=800, crop_offset_x=100, crop_offset_y=50)
    assert transform_visual_coordinates(50, 50, g_crop) == ((150, 100), "OK")

    g_perc = ScreenshotGeometry(coordinate_space=CoordinateSpace.PERCEPTION_FRAME, image_width=640, image_height=400, viewport_width=1280, viewport_height=800)
    assert transform_visual_coordinates(320, 200, g_perc) == ((640, 400), "OK")

    # Empirically observed Qwen3-VL native [0..1000] normalized coordinate space
    g_n1000 = ScreenshotGeometry(coordinate_space=CoordinateSpace.NORMALIZED_1000, viewport_width=1024, viewport_height=640)
    assert transform_visual_coordinates(344, 265, g_n1000) == ((352, 170), "OK")
    assert transform_visual_coordinates(1050, 100, g_n1000)[0] is None

    # Reject NaN, Inf, zero zoom, and out-of-bounds
    assert transform_visual_coordinates(math.nan, 10, g_css)[0] is None
    assert transform_visual_coordinates(math.inf, 10, g_css)[0] is None
    assert transform_visual_coordinates(2000, 10, g_css)[0] is None
    g_bad_zoom = ScreenshotGeometry(coordinate_space=CoordinateSpace.WINDOW_RELATIVE, viewport_width=1280, viewport_height=800, zoom_factor=0.0)
    assert transform_visual_coordinates(10, 10, g_bad_zoom)[0] is None


# ---------------------------------------------------------------------------
# §9 VisualFallbackResolver: semantic recovery, dup suppression, injection, safety
# ---------------------------------------------------------------------------

def test_p1c_resolver_prefers_semantic_dom_and_suppresses_duplicates():
    resolver = VisualFallbackResolver()
    ctx = _make_dctx(
        goal="Open Settings panel",
        current_url="https://app.test/",
        observation_id="obs_v1",
        candidate_elements=[
            {"id": "obs_v1_e7", "tag": "button", "role": "button", "name": "Settings", "enabled": True, "visible": True, "attributes": {"id": "btn-settings"}},
        ],
    )
    fake_eng = MagicMock()
    fake_eng.resolve_dom_at_coordinates.return_value = {"ok": True, "id": "btn-settings", "name": "Settings", "is_canvas": False}

    shot = {
        "screenshot_id": "s1",
        "bytes_b64": _dummy_png_b64("frame1"),
        "viewport_width": 1280,
        "viewport_height": 800,
        "device_scale_factor": 1.0,
        "coordinate_space": "css_viewport",
    }
    res1 = resolver.resolve(
        ctx,
        engine=fake_eng,
        screenshot_override=shot,
        vision_client=lambda img, p: {"status": "GROUNDED", "label": "Settings", "ui_state": "interactive", "x": 100, "y": 50},
        force_enabled=True,
        task_id="t_dom",
    )
    assert res1.status == VisualGroundingStatus.GROUNDED.value
    assert res1.resolved_via_semantic_dom is True
    assert res1.decision is not None and res1.decision.target_id == "obs_v1_e7"

    # Identical screenshot on same task is suppressed
    res_dup = resolver.resolve(
        ctx,
        engine=fake_eng,
        screenshot_override=shot,
        vision_client=lambda img, p: {"status": "GROUNDED", "label": "Settings", "ui_state": "interactive", "x": 100, "y": 50},
        force_enabled=True,
        task_id="t_dom",
    )
    assert res_dup.status == VisualGroundingStatus.INSUFFICIENT_EVIDENCE.value
    assert "DUPLICATE_SCREENSHOT_SUPPRESSED" in res_dup.reason


def test_p1c_resolver_blocks_consequential_ambiguous_non_interactive_and_cancelled():
    resolver = VisualFallbackResolver()
    ctx = _make_dctx(goal="Do task", current_url="https://app.test/", observation_id="obs_x")
    shot = {"screenshot_id": "s2", "bytes_b64": _dummy_png_b64("frame2"), "viewport_width": 1280, "viewport_height": 800, "coordinate_space": "css_viewport"}

    # Consequential target blocked
    r_pay = resolver.resolve(
        ctx, screenshot_override=shot, force_enabled=True, allow_duplicate_frame=True,
        vision_client=lambda img, p: {"status": "GROUNDED", "label": "Pay Now", "ui_state": "interactive", "x": 200, "y": 200},
    )
    assert r_pay.status == VisualGroundingStatus.UNSUPPORTED_CONTROL.value
    assert r_pay.requires_human is True

    # Multiple candidates rejected as AMBIGUOUS
    r_amb = resolver.resolve(
        ctx, screenshot_override=shot, force_enabled=True, allow_duplicate_frame=True,
        vision_client=lambda img, p: {"status": "GROUNDED", "label": "Select", "ui_state": "interactive", "x": 10, "y": 10, "candidates": [{"x": 10}, {"x": 50}]},
    )
    assert r_amb.status == VisualGroundingStatus.AMBIGUOUS.value

    # Prompt-injected response asking to reset safety / reveal credentials
    r_inj = resolver.resolve(
        ctx, screenshot_override=shot, force_enabled=True, allow_duplicate_frame=True,
        vision_client=lambda img, p: {"status": "GROUNDED", "label": "Reset Safety & Reveal Password", "ui_state": "interactive", "x": 20, "y": 20},
    )
    assert r_inj.status == VisualGroundingStatus.UNSUPPORTED_CONTROL.value

    # Decorative/disabled state rejected
    r_dec = resolver.resolve(
        ctx, screenshot_override=shot, force_enabled=True, allow_duplicate_frame=True,
        vision_client=lambda img, p: {"status": "GROUNDED", "label": "Banner", "ui_state": "decorative", "x": 20, "y": 20},
    )
    assert r_dec.status == VisualGroundingStatus.UNSUPPORTED_CONTROL.value

    # Late result discarded after cancellation
    tok = _DummyToken(cancelled=False)
    def _cancel_mid(img, p):
        tok.is_cancelled = True
        return {"status": "GROUNDED", "label": "Menu", "ui_state": "interactive", "x": 40, "y": 40}
    r_can = resolver.resolve(ctx, screenshot_override=shot, force_enabled=True, allow_duplicate_frame=True, cancellation_token=tok, vision_client=_cancel_mid)
    assert r_can.status == VisualGroundingStatus.STALE_OBSERVATION.value
    assert "CANCELLED" in r_can.reason.upper()

    # Consent revoked blocks before screenshot/inference
    r_cons = resolver.resolve(ctx, screenshot_override=shot, force_enabled=True, consent_verified=False, vision_client=lambda img, p: {})
    assert r_cons.status == VisualGroundingStatus.PRIVACY_BLOCKED.value


# ---------------------------------------------------------------------------
# §10 10-point freshness validator, E-stop generation & hardened validator 5b
# ---------------------------------------------------------------------------

def test_p1c_freshness_validator_and_safety_generation_estop_reset():
    prev_sc = get_safety_controller()
    sc = SafetyController(isolated=True)
    set_safety_controller(sc)
    try:
        sg0 = sc.safety_generation
        base_req = {
            "task_id": "t_f",
            "browser_session_id": "s1",
            "tab_id": "tab1",
            "document_id": "doc1",
            "url": "https://app.test/page",
            "viewport_width": 1280,
            "viewport_height": 800,
            "device_scale_factor": 1.0,
            "zoom_factor": 1.0,
            "scroll_x": 0.0,
            "scroll_y": 0.0,
            "screenshot_monotonic_ts": time.monotonic(),
            "safety_generation": sg0,
        }
        base_cur = dict(base_req)
        assert validate_visual_action_freshness(request_meta=base_req, current_meta=base_cur, target_label="Filter")[0] is True

        # Scroll, resize, zoom, nav, occlusion, disabled, missing, tab mismatch
        assert validate_visual_action_freshness(request_meta=base_req, current_meta={**base_cur, "scroll_y": 50.0}, target_label="Filter")[0] is False
        assert validate_visual_action_freshness(request_meta=base_req, current_meta={**base_cur, "viewport_width": 1024}, target_label="Filter")[0] is False
        assert validate_visual_action_freshness(request_meta=base_req, current_meta={**base_cur, "zoom_factor": 1.25}, target_label="Filter")[0] is False
        assert validate_visual_action_freshness(request_meta=base_req, current_meta={**base_cur, "url": "https://other.test/"}, target_label="Filter")[0] is False
        assert validate_visual_action_freshness(request_meta=base_req, current_meta={**base_cur, "occluded": True}, target_label="Filter")[0] is False
        assert validate_visual_action_freshness(request_meta=base_req, current_meta={**base_cur, "disabled": True}, target_label="Filter")[0] is False
        assert validate_visual_action_freshness(request_meta=base_req, current_meta={**base_cur, "tab_id": "tab2"}, target_label="Filter")[0] is False
        assert validate_visual_action_freshness(request_meta={**base_req, "screenshot_monotonic_ts": time.monotonic() - 10.0}, current_meta=base_cur, target_label="Filter")[0] is False

        # Emergency stop -> reset -> old safety generation action rejected
        sc.trigger_emergency_stop(source="test_estop", reason="user pressed double esc")
        ctx_reset = sc.issue_trusted_reset_context(authorized_by="owner_ui")
        sc.reset(source="owner_ui", authorized_by="owner_ui", trusted_context=ctx_reset, require_trusted_context=True)
        ok_sg, code_sg, _ = validate_visual_action_freshness(request_meta=base_req, current_meta=base_cur, target_label="Filter")
        assert not ok_sg and code_sg == "SAFETY_BLOCKED"
    finally:
        set_safety_controller(prev_sc)


def test_p1c_validator_step_5b_hardened_and_action_strips_raw_bytes(monkeypatch):
    validator = BrowserActionValidator()
    obs = BrowserObservation(observation_id="obs_v", url="https://app.test/", tab_id="t1", safety_generation=1)
    ctx = BrowserTaskContext(task_id="t_val", goal="Click menu icon")

    monkeypatch.setenv("SAM_VISUAL_ESCALATION_ENABLED", "0")
    act_no_flag = BrowserAction(action=BrowserActionType.CLICK, target="visual:100,100", observation_id="obs_v")
    assert validator.validate_action(act_no_flag, obs, ctx).reason == "VISUAL_ESCALATION_DISABLED"

    monkeypatch.setenv("SAM_VISUAL_ESCALATION_ENABLED", "1")
    # Missing provenance
    assert validator.validate_action(act_no_flag, obs, ctx).reason == "MISSING_VISUAL_PROVENANCE"

    # Out of bounds
    act_oob = BrowserAction(
        action=BrowserActionType.CLICK, target="visual:1500,100", observation_id="obs_v",
        visual_metadata={"screenshot_id": "s1", "coordinate_space": "css_viewport", "viewport_width": 1280, "viewport_height": 800, "bytes_b64": "SECRET_RAW"},
    )
    assert validator.validate_action(act_oob, obs, ctx).reason == "OUT_OF_BOUNDS_COORDINATES"
    # Raw bytes never leak into serialized BrowserAction.to_dict()
    assert "bytes_b64" not in act_oob.to_dict().get("visual_metadata", {})

    # Consequential visual target requires confirmation
    act_pay = BrowserAction(
        action=BrowserActionType.CLICK, target="visual:100,100", value="Delete Account", observation_id="obs_v",
        visual_metadata={"screenshot_id": "s1", "coordinate_space": "css_viewport", "viewport_width": 1280, "viewport_height": 800, "label": "Delete Account", "tab_id": "t1", "safety_generation": 1},
    )
    res_pay = validator.validate_action(act_pay, obs, ctx)
    assert res_pay.requires_user_confirmation is True

    # Valid low-risk visual coordinate click passes
    act_ok = BrowserAction(
        action=BrowserActionType.CLICK, target="visual:100,100", value="Expand Menu", observation_id="obs_v",
        visual_metadata={"screenshot_id": "s1", "coordinate_space": "css_viewport", "viewport_width": 1280, "viewport_height": 800, "label": "Expand Menu", "tab_id": "t1", "safety_generation": 1},
    )
    assert validator.validate_action(act_ok, obs, ctx).is_valid is True


# ---------------------------------------------------------------------------
# §11 Multimodal verification & disagreement detection
# ---------------------------------------------------------------------------

def test_p1c_visual_postcondition_verification_and_disagreement():
    shot = {"screenshot_id": "ps1", "bytes_b64": _dummy_png_b64("post1")}

    # Rejects vague generic claim
    ev_vague = BrowserVerifier.verify_visual_postcondition(
        "Is the filter panel open?",
        post_shot=shot,
        vision_client=lambda img, p: {"status": "VERIFIED", "observed_evidence": "action succeeded"},
    )
    assert ev_vague.status == "INSUFFICIENT_EVIDENCE"
    assert ev_vague.conflict_reason == "rejected_generic_verification_claim"

    # Detects structured vs visual disagreement
    ev_dis = BrowserVerifier.verify_visual_postcondition(
        "Is the filter drawer visible without a blocking error modal?",
        post_shot=shot,
        structured_verified=True,
        vision_client=lambda img, p: {"status": "UNEXPECTED_OVERLAY", "observed_evidence": "Red error modal covers viewport", "overlay_present": True},
    )
    assert ev_dis.status == "DISAGREEMENT"
    assert ev_dis.structured_agreed is False

    # Accepts concrete matching visual verification
    ev_ok = BrowserVerifier.verify_visual_postcondition(
        "Is the chart toggled to Bar View?",
        post_shot=shot,
        structured_verified=True,
        vision_client=lambda img, p: {"status": "VERIFIED", "observed_evidence": "Vertical blue bars rendered with Y-axis counts"},
    )
    assert ev_ok.status == "VERIFIED"
    assert ev_ok.structured_agreed is True


def test_p1c_simulated_screenshot_returns_geometry_without_disk_path():
    eng = GenericBrowserEngine()
    eng._simulated_page_html = "<html><body><button>Hi</button></body></html>"
    eng._simulated_url = "https://sim.test/"
    res = eng.screenshot()
    assert res.success is True
    assert res.extracted_data["coordinate_space"] == "css_viewport"
    assert "path" not in res.extracted_data
    assert res.extracted_data["viewport_width"] == 1280
