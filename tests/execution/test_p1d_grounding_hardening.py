"""Phase P1-D0 Unit & Security Hardening Tests.

Covers degenerate coordinates, NORMALIZED_1000 multi-viewport/DPR matrix,
trusted screenshot permission provenance, canvas-vs-semantic target distinction,
and all 8 browser rollback feature-flag combinations.
"""

from __future__ import annotations

import base64
import math
from unittest.mock import MagicMock

import pytest

from capabilities.browser.context_builder import BrowserDecisionContext
from capabilities.browser.generic_engine import GenericBrowserEngine
from capabilities.browser.validator import BrowserActionValidator
from capabilities.browser.visual_fallback import (
    VisualFallbackResolver,
    evaluate_visual_escalation,
    transform_visual_coordinates,
    validate_browser_screenshot_permission,
)
from contracts.browser import (
    BrowserAction,
    BrowserActionType,
    BrowserObservation,
    BrowserTaskContext,
    CoordinateSpace,
    ScreenshotGeometry,
    VisualGroundingStatus,
)
from security.safety_controller import (
    SafetyController,
    get_safety_controller,
    set_safety_controller,
)


def _dummy_b64(seed: str = "d0") -> str:
    return base64.b64encode(b"\x89PNG\r\n\x1a\n" + seed.encode("utf-8") * 12).decode("ascii")


def _dctx(**ov) -> BrowserDecisionContext:
    d = dict(
        goal="Click target control",
        current_milestone="INTERACT",
        completed_milestones=[],
        pending_milestones=[],
        user_constraints={},
        relevant_variables={},
        page_type="generic",
        current_url="https://fixture.test/app",
        page_title="Fixture",
        candidate_elements=[],
        forms=[],
        selected_values={},
        dialogs=[],
        errors=[],
        recent_actions=[],
    )
    d.update(ov)
    return BrowserDecisionContext(**d)


def test_p1d0_degenerate_origin_and_bad_box_and_contradictory_space_rejected():
    resolver = VisualFallbackResolver()
    shot = {
        "screenshot_id": "s_d0",
        "bytes_b64": _dummy_b64("origin"),
        "viewport_width": 1024,
        "viewport_height": 640,
        "device_scale_factor": 1.0,
        "coordinate_space": "css_viewport",
    }

    # (0,0) raw coordinate rejected by default
    r0 = resolver.resolve(
        _dctx(), screenshot_override=shot, force_enabled=True, allow_duplicate_frame=True,
        vision_client=lambda i, p: {"status": "GROUNDED", "label": "Settings", "coord_space": "normalized_1000", "ui_state": "interactive", "x": 0, "y": 0},
    )
    assert r0.status == VisualGroundingStatus.INSUFFICIENT_EVIDENCE.value
    assert "DEGENERATE_ORIGIN_COORDINATES" in r0.reason

    # (0,0) resolved to a UNIQUE semantic DOM element executes structured locator (NOT raw visual:0,0)
    fake_eng = MagicMock()
    fake_eng.resolve_dom_at_coordinates.return_value = {"ok": True, "id": "topLogo", "name": "Home", "is_canvas": False}
    r0_sem = resolver.resolve(
        _dctx(observation_id="o1", candidate_elements=[{"id": "o1_e1", "tag": "a", "role": "link", "name": "Home", "enabled": True, "visible": True, "attributes": {"id": "topLogo"}}]),
        engine=fake_eng, screenshot_override=shot, force_enabled=True, allow_duplicate_frame=True,
        vision_client=lambda i, p: {"status": "GROUNDED", "label": "Home", "coord_space": "css_viewport", "ui_state": "interactive", "x": 0, "y": 0},
    )
    assert r0_sem.status == VisualGroundingStatus.GROUNDED.value
    assert r0_sem.resolved_via_semantic_dom is True
    assert r0_sem.decision is not None and r0_sem.decision.target_id == "o1_e1"

    # Zero-size bounding box rejected
    r_zero_box = resolver.resolve(
        _dctx(), screenshot_override=shot, force_enabled=True, allow_duplicate_frame=True,
        vision_client=lambda i, p: {"status": "GROUNDED", "label": "Icon", "coord_space": "normalized_1000", "ui_state": "interactive", "x": 100, "y": 100, "width": 0, "height": 20},
    )
    assert r_zero_box.status == VisualGroundingStatus.INSUFFICIENT_EVIDENCE.value
    assert "DEGENERATE_ZERO_SIZE_BOX" in r_zero_box.reason

    # Negative coordinates rejected
    r_neg = resolver.resolve(
        _dctx(), screenshot_override=shot, force_enabled=True, allow_duplicate_frame=True,
        vision_client=lambda i, p: {"status": "GROUNDED", "label": "Icon", "coord_space": "normalized_1000", "ui_state": "interactive", "x": -10, "y": 50},
    )
    assert r_neg.status == VisualGroundingStatus.INSUFFICIENT_EVIDENCE.value
    assert "INVALID_VISUAL_COORDINATES" in r_neg.reason

    # Contradictory coordinate space rejected instead of guessing
    r_bad_sp = resolver.resolve(
        _dctx(), screenshot_override=shot, force_enabled=True, allow_duplicate_frame=True,
        vision_client=lambda i, p: {"status": "GROUNDED", "label": "Icon", "coord_space": "device_pixel", "ui_state": "interactive", "x": 100, "y": 100},
    )
    assert r_bad_sp.status == VisualGroundingStatus.INSUFFICIENT_EVIDENCE.value
    assert "CONTRADICTORY_COORD_SPACE" in r_bad_sp.reason


def test_p1d0_engine_and_validator_block_visual_0_0(monkeypatch):
    monkeypatch.setenv("SAM_VISUAL_ESCALATION_ENABLED", "1")
    eng = GenericBrowserEngine()
    eng._simulated_page_html = "<html><body><button>Hi</button></body></html>"
    eng._simulated_url = "https://sim.test/"
    res = eng.click_coordinates(0, 0)
    assert not res.success
    assert (res.extracted_data or {}).get("error_code") == "DEGENERATE_ORIGIN_COORDINATES"

    validator = BrowserActionValidator()
    obs = BrowserObservation(observation_id="o_z", url="https://sim.test/", tab_id="t1", safety_generation=1)
    act = BrowserAction(
        action=BrowserActionType.CLICK, target="visual:0,0", observation_id="o_z",
        visual_metadata={"screenshot_id": "s1", "coordinate_space": "css_viewport", "viewport_width": 1024, "viewport_height": 640},
    )
    vr = validator.validate_action(act, obs, BrowserTaskContext(task_id="t_z", goal="Click"))
    assert not vr.is_valid and vr.reason == "DEGENERATE_ORIGIN_COORDINATES"


@pytest.mark.parametrize("vp_w,vp_h", [(1024, 640), (1280, 720), (1366, 768), (1920, 1080), (900, 900), (390, 844)])
@pytest.mark.parametrize("dpr", [1.0, 1.25, 1.5, 2.0])
def test_p1d0_normalized_1000_matrix_all_viewports_and_dprs(vp_w, vp_h, dpr):
    g_n = ScreenshotGeometry(
        coordinate_space=CoordinateSpace.NORMALIZED_1000,
        viewport_width=vp_w,
        viewport_height=vp_h,
        device_scale_factor=dpr,
    )
    pt, msg = transform_visual_coordinates(500, 250, g_n)
    assert msg == "OK" and pt is not None
    assert abs(pt[0] - round(0.5 * vp_w)) <= 1
    assert abs(pt[1] - round(0.25 * vp_h)) <= 1


def test_p1d0_canvas_hit_never_masquerades_as_semantic_dom():
    resolver = VisualFallbackResolver()
    fake_eng = MagicMock()
    fake_eng.resolve_dom_at_coordinates.return_value = {"ok": True, "id": "chartCanvas", "tag": "canvas", "is_canvas": True}
    shot = {"screenshot_id": "s_c", "bytes_b64": _dummy_b64("canvas"), "viewport_width": 1024, "viewport_height": 640, "coordinate_space": "css_viewport"}
    r = resolver.resolve(
        _dctx(candidate_elements=[{"id": "o1_c", "tag": "canvas", "role": "img", "enabled": True, "attributes": {"id": "chartCanvas"}}]),
        engine=fake_eng, screenshot_override=shot, force_enabled=True, allow_duplicate_frame=True,
        vision_client=lambda i, p: {"status": "GROUNDED", "label": "Bar View", "coord_space": "normalized_1000", "ui_state": "canvas", "x": 343, "y": 270},
    )
    assert r.status == VisualGroundingStatus.GROUNDED.value
    assert r.resolved_via_semantic_dom is False
    assert (r.coordinates or {}).get("target_surface") == "canvas_region"
    assert r.decision is not None and r.decision.target_id.startswith("visual:")


def test_p1d0_permission_provenance_cannot_be_bypassed_by_caller_boolean():
    prev_sc = get_safety_controller()
    sc = SafetyController(isolated=True)
    set_safety_controller(sc)
    try:
        # Restricted scheme fails closed EVEN if caller_consent_flag=True
        ok_r, code_r, _, _ = validate_browser_screenshot_permission(
            url="chrome://settings/passwords", caller_consent_flag=True, local_only=True,
        )
        assert not ok_r and code_r == VisualGroundingStatus.PRIVACY_BLOCKED.value

        # Cloud disclosure fails closed on sensitive page even if caller_consent_flag=True
        ok_c, code_c, _, is_p = validate_browser_screenshot_permission(
            url="https://bank.test/login?token=secret", caller_consent_flag=True, local_only=False,
        )
        assert not ok_c and is_p and code_c == VisualGroundingStatus.PRIVACY_BLOCKED.value

        # Revoked PerceptionService consent blocks even if caller_consent_flag=True
        fake_ps = MagicMock()
        fake_ps.active_consent = None
        fake_ps.get_status.return_value = {"consent_active": False}
        ok_p, code_p, _, _ = validate_browser_screenshot_permission(
            url="https://public.test/", caller_consent_flag=True, perception_service=fake_ps,
        )
        assert not ok_p and code_p == VisualGroundingStatus.PRIVACY_BLOCKED.value

        # Emergency stop blocks even if caller_consent_flag=True
        sc.trigger_emergency_stop(source="d0_test", reason="estop")
        ok_s, code_s, _, _ = validate_browser_screenshot_permission(
            url="https://public.test/", caller_consent_flag=True,
        )
        assert not ok_s and code_s == VisualGroundingStatus.STALE_OBSERVATION.value
    finally:
        set_safety_controller(prev_sc)


@pytest.mark.parametrize("aria_f", ["0", "1"])
@pytest.mark.parametrize("trk_f", ["0", "1"])
@pytest.mark.parametrize("vis_f", ["0", "1"])
def test_p1d0_all_8_feature_flag_combinations_consistent(monkeypatch, aria_f, trk_f, vis_f):
    monkeypatch.setenv("SAM_USE_PLAYWRIGHT_ARIA_REF", aria_f)
    monkeypatch.setenv("SAM_DYNAMIC_UI_STATE_TRACKER", trk_f)
    monkeypatch.setenv("SAM_VISUAL_ESCALATION_ENABLED", vis_f)
    from config.settings import (
        is_dynamic_ui_state_tracker_enabled,
        is_playwright_aria_ref_enabled,
        is_visual_escalation_enabled,
    )
    assert is_playwright_aria_ref_enabled() is (aria_f == "1")
    assert is_dynamic_ui_state_tracker_enabled() is (trk_f == "1")
    assert is_visual_escalation_enabled() is (vis_f == "1")
    ok_esc, why = evaluate_visual_escalation(_dctx(candidate_elements=[{"id": "c", "tag": "canvas", "visible": True, "enabled": True}]))
    assert ok_esc is (vis_f == "1")
