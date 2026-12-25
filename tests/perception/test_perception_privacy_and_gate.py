"""Unit tests for 7-layer ObservationPrivacyPolicy and MIT Freefall-adapted ChangeGate."""

from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw

from contracts.perception import (
    CaptureFailureReason,
    CaptureScope,
    CaptureScopeKind,
    ObservationConsent,
    PrivacyClassification,
)
from perception.gate import ChangeGate
from perception.privacy import ObservationPrivacyPolicy, WindowSurfaceInfo


def _consent(
    *,
    gen: int = 1,
    hwnd: int = 1001,
    expires: float | None = None,
    revoked: bool = False,
    cloud: bool = False,
    kind: CaptureScopeKind = CaptureScopeKind.WINDOW,
) -> ObservationConsent:
    return ObservationConsent(
        consent_id=f"c_{gen}",
        consent_generation=gen,
        granted_by="tester",
        allowed_scope=CaptureScope(
            kind=kind,
            target_hwnd=hwnd if kind == CaptureScopeKind.WINDOW else 0,
            target_app_name="chrome.exe" if kind == CaptureScopeKind.WINDOW else "",
            monitor_index=1 if kind == CaptureScopeKind.MONITOR else None,
        ),
        granted_monotonic=10.0,
        expires_monotonic=expires,
        cloud_vision_allowed=cloud,
        revoked=revoked,
    )


def test_privacy_policy_surface_classifications():
    policy = ObservationPrivacyPolicy(excluded_apps=["mysecretapp.exe"])

    assert policy.classify_surface(None)[0] == PrivacyClassification.UNKNOWN_FAIL_CLOSED
    assert policy.classify_surface(WindowSurfaceInfo(hwnd=1, pid=1, app_name="", window_title=""))[0] == PrivacyClassification.UNKNOWN_FAIL_CLOSED
    assert policy.classify_surface(WindowSurfaceInfo(hwnd=1, pid=1, app_name="1Password.exe", window_title="Vault"))[0] == PrivacyClassification.SENSITIVE_APP
    assert policy.classify_surface(WindowSurfaceInfo(hwnd=1, pid=1, app_name="consent.exe", window_title="User Account Control"))[0] == PrivacyClassification.SENSITIVE_APP
    assert policy.classify_surface(WindowSurfaceInfo(hwnd=1, pid=1, app_name="chrome.exe", window_title="Sign In - Google Accounts"))[0] == PrivacyClassification.AUTH_DIALOG
    assert policy.classify_surface(WindowSurfaceInfo(hwnd=1, pid=1, app_name="LockApp.exe", window_title="Lock Screen"))[0] == PrivacyClassification.SCREEN_LOCKED
    assert policy.classify_surface(WindowSurfaceInfo(hwnd=1, pid=1, app_name="chrome.exe", window_title="Dashboard - InPrivate"))[0] == PrivacyClassification.PRIVATE_BROWSING
    assert policy.classify_surface(WindowSurfaceInfo(hwnd=1, pid=1, app_name="chrome.exe", window_title="Online Login Page"))[0] == PrivacyClassification.AUTH_DIALOG
    assert policy.classify_surface(WindowSurfaceInfo(hwnd=1, pid=1, app_name="chrome.exe", window_title="Enter Password"))[0] == PrivacyClassification.CREDENTIAL_FIELD
    assert policy.classify_surface(WindowSurfaceInfo(hwnd=1, pid=1, app_name="chrome.exe", window_title="Chase Online Banking"))[0] == PrivacyClassification.SENSITIVE_APP
    assert policy.classify_surface(WindowSurfaceInfo(hwnd=1, pid=1, app_name="mysecretapp.exe", window_title="Notes"))[0] == PrivacyClassification.SENSITIVE_APP
    assert policy.classify_surface(WindowSurfaceInfo(hwnd=1, pid=1, app_name="notepad.exe", window_title="notes.txt - Notepad"))[0] == PrivacyClassification.PUBLIC


def test_privacy_policy_pre_and_post_acquisition_blocks_toctou_and_overlaps():
    policy = ObservationPrivacyPolicy()
    public_win = WindowSurfaceInfo(
        hwnd=1001, pid=10, app_name="chrome.exe", window_title="Example Page",
        is_visible=True, rect=(0, 0, 1000, 800),
    )
    overlapping_pw_mgr = WindowSurfaceInfo(
        hwnd=2002, pid=20, app_name="keepassxc.exe", window_title="KeePassXC",
        is_visible=True, rect=(200, 200, 500, 500),
    )
    non_overlapping_pw_mgr = WindowSurfaceInfo(
        hwnd=2003, pid=21, app_name="keepassxc.exe", window_title="KeePassXC",
        is_visible=True, rect=(1100, 0, 1400, 500),
    )

    # Overlapping sensitive window MUST block capture
    ok_ov, pclass, reason, _ = policy.validate_before_acquisition(
        enabled=True,
        consent=_consent(),
        now_monotonic=15.0,
        target_surface=public_win,
        overlapping_surfaces=[public_win, overlapping_pw_mgr],
    )
    assert ok_ov is False
    assert pclass == PrivacyClassification.SENSITIVE_APP
    assert reason == CaptureFailureReason.PRIVACY_BLOCKED

    # Disjoint sensitive window outside target rect does not contaminate window-scoped target
    ok_clear, pclass2, reason2, _ = policy.validate_before_acquisition(
        enabled=True,
        consent=_consent(),
        now_monotonic=15.0,
        target_surface=public_win,
        overlapping_surfaces=[public_win, non_overlapping_pw_mgr],
    )
    assert ok_clear is True and pclass2 == PrivacyClassification.PUBLIC and reason2 == CaptureFailureReason.NONE

    # Minimized target window fails explicitly
    min_win = WindowSurfaceInfo(hwnd=1001, pid=10, app_name="chrome.exe", window_title="Ex", is_minimized=True)
    ok_min, _, reason_min, _ = policy.validate_before_acquisition(
        enabled=True,
        consent=_consent(),
        now_monotonic=15.0,
        target_surface=min_win,
    )
    assert ok_min is False and reason_min == CaptureFailureReason.MINIMIZED_WINDOW

    # TOCTOU: window switches mid-grab to an unauthorized HWND -> blocked fail-closed
    switched_win = WindowSurfaceInfo(hwnd=9999, pid=99, app_name="notepad.exe", window_title="Other")
    ok_toctou, _, r_toctou, detail_toctou = policy.validate_after_acquisition(
        consent=_consent(),
        expected_consent_generation=1,
        expected_policy_generation=policy.policy_generation,
        now_monotonic=15.1,
        post_surface=switched_win,
    )
    assert ok_toctou is False
    assert r_toctou == CaptureFailureReason.SCOPE_MISMATCH
    assert "window_switched_during_capture" in detail_toctou

    # Model egress check: non-public NEVER permitted even locally
    eg_local_sens, _ = policy.authorize_model_egress(
        privacy_class=PrivacyClassification.SENSITIVE_APP,
        allow_cloud_egress=False,
        perception_cloud_allowed=False,
        consent=_consent(),
    )
    assert eg_local_sens is False

    # Cloud egress blocked by default
    eg_cloud_off, _ = policy.authorize_model_egress(
        privacy_class=PrivacyClassification.PUBLIC,
        allow_cloud_egress=True,
        perception_cloud_allowed=False,
        consent=_consent(cloud=True),
    )
    assert eg_cloud_off is False


def _canvas(bg=(240, 240, 240)) -> Image.Image:
    return Image.new("RGB", (960, 600), bg)


def test_change_gate_suppression_heartbeat_scroll_resize_and_micro_change_behavior():
    gate = ChangeGate(threshold=1.5, heartbeat_s=2.0)

    img0 = _canvas((240, 240, 240))
    draw = ImageDraw.Draw(img0)
    draw.rectangle([100, 100, 300, 140], fill=(30, 60, 180))

    # First frame is retained as initial change
    r0 = gate.evaluate(img0, 10.0)
    assert r0.should_retain is True
    assert r0.meaningful_change is True

    # Exact duplicate before heartbeat is suppressed
    r1 = gate.evaluate(img0.copy(), 10.25)
    assert r1.should_retain is False
    assert r1.meaningful_change is False
    assert r1.mean_abs_diff == 0.0

    # After heartbeat_seconds (2.0s), identical frame retained ONLY as heartbeat
    r_hb = gate.evaluate(img0.copy(), 12.1)
    assert r_hb.should_retain is True
    assert r_hb.is_heartbeat is True
    assert r_hb.meaningful_change is False

    # Scrolling / layout shift -> large luma delta clearly triggers
    img_scroll = _canvas((240, 240, 240))
    ImageDraw.Draw(img_scroll).rectangle([100, 260, 300, 300], fill=(30, 60, 180))
    r_scroll = gate.evaluate(img_scroll, 12.3)
    assert r_scroll.should_retain is True
    assert r_scroll.meaningful_change is True
    assert r_scroll.diff_box is not None

    # Resizing / major dialog change triggers clearly
    img_dialog = img_scroll.copy()
    ImageDraw.Draw(img_dialog).rectangle([280, 180, 680, 420], fill=(20, 20, 25))
    r_dlg = gate.evaluate(img_dialog, 12.5)
    assert r_dlg.should_retain is True
    assert r_dlg.meaningful_change is True

    # Blinking cursor (2x18px) must stay safely below 1.5 mean luma delta across full frame
    img_cursor = img_dialog.copy()
    ImageDraw.Draw(img_cursor).rectangle([320, 220, 322, 238], fill=(255, 255, 255))
    r_cursor = gate.evaluate(img_cursor, 12.7)
    assert r_cursor.meaningful_change is False
    assert r_cursor.mean_abs_diff < 1.5

    # Benchmark honest limitation: tiny 16x16 checkbox / same-luma color toggle at full-screen 96x60 luma gate
    img_chk = img_dialog.copy()
    ImageDraw.Draw(img_chk).rectangle([50, 50, 66, 66], fill=(255, 255, 255))
    r_chk = gate.evaluate(img_chk, 12.9)
    # 16x16 pixels on 960x600 is 0.044% area -> mean abs luma diff ~0.1, below global 1.5 threshold
    assert r_chk.mean_abs_diff < 1.5

    # Iso-luminance pure red vs pure green (ITU-R BT.601 luma matched: R=150 -> Y~45, G=77 -> Y~45)
    iso_a = Image.fromarray(np.full((600, 960, 3), [150, 0, 0], dtype=np.uint8), "RGB")
    iso_b = Image.fromarray(np.full((600, 960, 3), [0, 77, 0], dtype=np.uint8), "RGB")
    gate_iso = ChangeGate(threshold=1.5, heartbeat_s=2.0)
    gate_iso.evaluate(iso_a, 1.0)
    r_iso = gate_iso.evaluate(iso_b, 1.2)
    assert r_iso.mean_abs_diff < 1.5  # Known luminance-only limitation documented in P0-B
