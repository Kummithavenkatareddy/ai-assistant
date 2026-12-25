"""Unit tests for Phase P0-B pure contracts, configuration defaults, FrameRing, and isolated AppRuntimes."""

from __future__ import annotations

import ast
import os
import pathlib
import threading
import time
from dataclasses import FrozenInstanceError

import pytest

from config.settings import get_perception_config, is_continuous_perception_enabled
from contracts.perception import (
    CaptureFailureReason,
    CaptureGeometry,
    CaptureScope,
    CaptureScopeKind,
    ChangeDetectionResult,
    FrameAccessRequest,
    FrameAcquisitionResult,
    FrameMetadata,
    ObservationConsent,
    PerceptionLifecycleState,
    PrivacyClassification,
    hash_title_identifier,
    redact_title_summary,
)
from perception.ring import FrameRing


def _make_scope(hwnd: int = 101) -> CaptureScope:
    return CaptureScope(
        kind=CaptureScopeKind.WINDOW,
        target_hwnd=hwnd,
        target_pid=202,
        target_app_name="notepad.exe",
    )


def _make_consent(gen: int = 1, hwnd: int = 101) -> ObservationConsent:
    return ObservationConsent(
        consent_id=f"c_{gen}",
        consent_generation=gen,
        granted_by="test_user",
        allowed_scope=_make_scope(hwnd=hwnd),
        granted_monotonic=10.0,
    )


def _make_meta(
    *,
    cap_start: float = 100.0,
    cap_finish: float = 100.02,
    gen: int = 1,
    hwnd: int = 101,
    privacy: PrivacyClassification = PrivacyClassification.PUBLIC,
    meaningful: bool = True,
    byte_len: int = 500,
) -> FrameMetadata:
    return FrameMetadata(
        runtime_id="rt_test",
        runtime_generation=1,
        capture_session_id="sess_1",
        capture_session_generation=gen,
        capture_scope_kind=CaptureScopeKind.WINDOW,
        consent_id="c_1",
        consent_generation=1,
        privacy_policy_generation=1,
        frame_seq=0,
        capture_start_monotonic=cap_start,
        capture_finish_monotonic=cap_finish,
        last_permitted_monotonic=cap_finish,
        last_duplicate_check_monotonic=cap_finish,
        window_hwnd=hwnd,
        window_pid=202,
        app_name="notepad.exe",
        window_title_hash=hash_title_identifier("Secret Bank Title"),
        monitor_index=1,
        geometry=CaptureGeometry(width=640, height=360, original_width=1280, original_height=720),
        change=ChangeDetectionResult(
            should_retain=True,
            meaningful_change=meaningful,
            is_heartbeat=not meaningful,
            mean_abs_diff=4.2 if meaningful else 0.1,
            diff_fraction=0.12 if meaningful else 0.0,
            diff_box=(10, 10, 50, 50) if meaningful else None,
        ),
        privacy_class=privacy,
        byte_length=byte_len,
    )


def test_contracts_perception_purity_and_immutability():
    src = pathlib.Path("contracts/perception.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    forbidden_prefixes = (
        "execution", "security", "services", "core", "agents", "orchestration",
        "providers", "perception", "bootstrap", "capabilities", "server", "PIL", "mss", "numpy",
    )
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(forbidden_prefixes)
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(forbidden_prefixes)

    scope = CaptureScope(
        kind=CaptureScopeKind.WINDOW,
        target_hwnd=123,
        allow_monitor_fallback=True,  # Must coerce False for WINDOW scope!
    )
    assert scope.allow_monitor_fallback is False
    with pytest.raises(FrozenInstanceError):
        scope.target_hwnd = 999  # type: ignore[misc]

    meta = _make_meta()
    with pytest.raises(FrozenInstanceError):
        meta.app_name = "other"  # type: ignore[misc]

    pub = meta.to_public_dict()
    serialized = str(pub)
    assert "Secret Bank Title" not in serialized
    assert len(pub["window_title_hash"]) == 16
    assert redact_title_summary("My Secret Banking Password Exceeds Limit", max_len=16).endswith("...")


def test_perception_config_defaults_disabled_and_strict_offline(monkeypatch):
    monkeypatch.delenv("SAM_ENABLE_CONTINUOUS_PERCEPTION", raising=False)
    monkeypatch.delenv("SAM_PERCEPTION_ALLOW_CLOUD_VISION", raising=False)
    monkeypatch.setenv("SAM_ALLOW_CLOUD_INFERENCE", "0")
    assert is_continuous_perception_enabled() is False
    cfg = get_perception_config()
    assert cfg["enabled"] is False
    assert cfg["allow_cloud_vision"] is False
    assert cfg["active_fps"] == pytest.approx(4.0)
    assert cfg["low_activity_fps"] == pytest.approx(0.5)
    assert cfg["heartbeat_seconds"] == pytest.approx(2.0)
    assert cfg["max_image_edge"] == 1280
    assert cfg["ring_max_frames"] == 8
    assert cfg["ring_max_bytes"] == 36700160


def test_frame_ring_limits_oversized_and_byte_eviction():
    ring = FrameRing(max_frames=3, max_bytes=1024, max_age_sec=30.0)

    # Oversized frame rejected cleanly without evicting existing entries
    ok_big, _, r_big = ring.push(_make_meta(cap_start=10.0), b"X" * 1025, expected_generation=1)
    assert ok_big is False
    assert r_big == CaptureFailureReason.OVERSIZED_FRAME

    # Non-public frame rejected
    ok_priv, _, r_priv = ring.push(
        _make_meta(cap_start=10.0, privacy=PrivacyClassification.SENSITIVE_APP),
        b"X" * 100,
        expected_generation=1,
    )
    assert ok_priv is False
    assert r_priv == CaptureFailureReason.PRIVACY_BLOCKED

    # Byte-cap eviction: three 450-byte frames exceed 1000 bytes -> oldest evicted cleanly
    for i in range(3):
        ok, _, _ = ring.push(_make_meta(cap_start=20.0 + i, cap_finish=20.01 + i), b"A" * 450, expected_generation=1)
        assert ok is True
    assert ring.retained_count == 2
    assert ring.retained_bytes == 900


def test_frame_ring_post_action_monotonic_start_fence_and_duplicate_clock():
    ring = FrameRing(max_frames=8, max_bytes=100_000, max_age_sec=30.0)
    # Capture started at 100.0 (BEFORE action at 100.5) even though it finished at 101.0 (AFTER action!)
    ok, bound, _ = ring.push(_make_meta(cap_start=100.0, cap_finish=101.0), b"pre_action", expected_generation=1)
    assert ok is True and bound is not None

    # Advancing duplicate check does NOT overwrite capture_start_monotonic or capture_finish_monotonic
    assert ring.note_duplicate_check(105.0, expected_generation=1) is True
    m_meta, _, _ = ring.latest(now_monotonic=106.0, include_image_bytes=False)
    assert m_meta is not None
    assert m_meta.capture_start_monotonic == pytest.approx(100.0)
    assert m_meta.capture_finish_monotonic == pytest.approx(101.0)
    assert m_meta.last_duplicate_check_monotonic == pytest.approx(105.0)

    # Strict post-action query at 100.5 MUST reject frame whose capture_start_monotonic is 100.0
    late_meta, _, r_miss = ring.latest(
        now_monotonic=106.0,
        require_captured_after_monotonic=100.5,
    )
    assert late_meta is None
    assert r_miss == CaptureFailureReason.SCOPE_UNAVAILABLE

    # Frame started strictly after action (100.6) IS accepted
    ok2, _, _ = ring.push(_make_meta(cap_start=100.6, cap_finish=100.7), b"post_action", expected_generation=1)
    assert ok2 is True
    post_meta, post_bytes, r_ok = ring.latest(
        now_monotonic=106.0,
        require_captured_after_monotonic=100.5,
    )
    assert r_ok == CaptureFailureReason.NONE
    assert post_bytes == b"post_action"
    assert post_meta is not None and post_meta.capture_start_monotonic == pytest.approx(100.6)


def test_frame_ring_waiter_wakes_on_generation_invalidation_and_shutdown():
    ring = FrameRing(max_frames=4, max_bytes=10_000)
    results = []

    def _waiter():
        res = ring.wait_for_frame(
            after_capture_start_monotonic=500.0,
            timeout_sec=5.0,
            expected_generation=1,
        )
        results.append(res)

    t = threading.Thread(target=_waiter, daemon=True)
    t.start()
    time.sleep(0.05)
    new_gen = ring.invalidate_generation(bump_generation=True)
    assert new_gen == 2
    t.join(timeout=1.5)
    assert not t.is_alive()
    assert len(results) == 1
    assert results[0][0] is None
    assert results[0][2] == CaptureFailureReason.STALE_GENERATION

    # Stale generation push is rejected
    ok_stale, _, r_stale = ring.push(_make_meta(gen=1), b"stale", expected_generation=1)
    assert ok_stale is False
    assert r_stale == CaptureFailureReason.STALE_GENERATION

    # Shutdown wakes waiters with DISABLED
    ring.shutdown()
    meta_after, _, r_after = ring.latest()
    assert meta_after is None and r_after == CaptureFailureReason.DISABLED


def test_isolated_app_runtimes_do_not_share_perception_state(tmp_path):
    from bootstrap.composition import build_runtime
    from bootstrap.lifecycle import shutdown as shutdown_runtime

    db1 = str(tmp_path / "rt1.db")
    db2 = str(tmp_path / "rt2.db")
    rt1 = build_runtime(db_path=db1, isolated=True)
    rt2 = build_runtime(db_path=db2, isolated=True)
    try:
        p1 = rt1.perception_service
        p2 = rt2.perception_service
        assert p1 is not None and p2 is not None
        assert p1 is not p2
        assert p1.runtime_id != p2.runtime_id
        assert p1.runtime_generation != p2.runtime_generation

        # Even if enabled, BOTH start passive with zero consent on startup
        assert p1.state in (PerceptionLifecycleState.DISABLED, PerceptionLifecycleState.PAUSED)
        assert p1.get_status()["has_consent"] is False
        assert p2.get_status()["has_consent"] is False

        p1.set_enabled(True)
        assert p1.enabled is True
        assert p2.enabled is False
    finally:
        shutdown_runtime(rt1)
        shutdown_runtime(rt2)
        assert rt1.perception_service.state == PerceptionLifecycleState.STOPPED
        assert rt2.perception_service.state == PerceptionLifecycleState.STOPPED
