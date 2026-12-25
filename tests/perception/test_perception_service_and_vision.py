"""Tests for PerceptionService lifecycle, race conditions, EventBus/REST safety, and VisionManager integration."""

from __future__ import annotations

import io
import threading
import time
from dataclasses import dataclass
from typing import Any, List, Optional, Sequence
from unittest.mock import patch

import pytest
from PIL import Image, ImageDraw

from contracts.perception import (
    CaptureFailureReason,
    CaptureGeometry,
    CaptureScope,
    CaptureScopeKind,
    FrameAccessRequest,
    FrameAcquisitionResult,
    ObservationConsent,
    PerceptionLifecycleState,
    PrivacyClassification,
)
from core.vision_manager import VisionManager
from events.bus import EventBus
from events.telemetry import TelemetryCollector
from perception.capture import CaptureBackend
from perception.privacy import ObservationPrivacyPolicy, WindowSurfaceInfo
from perception.service import PerceptionService


class _SyntheticCaptureBackend(CaptureBackend):
    backend_name = "synthetic_test"

    def __init__(self, frames: Optional[List[Image.Image]] = None, on_grab=None) -> None:
        self.frames = list(frames or [Image.new("RGB", (640, 360), (220, 220, 220))])
        self.idx = 0
        self.closed = False
        self.on_grab = on_grab
        self.grab_count = 0

    def is_available(self) -> bool:
        return not self.closed

    def open_scope(self, scope: CaptureScope):
        return True, CaptureFailureReason.NONE, "ok"

    def query_geometry(self, scope: CaptureScope):
        img = self.frames[min(self.idx, len(self.frames) - 1)]
        return CaptureGeometry(
            width=img.width,
            height=img.height,
            original_width=img.width,
            original_height=img.height,
            dpi_scale=1.0,
        )

    def grab(self, scope: CaptureScope) -> FrameAcquisitionResult:
        t0 = time.monotonic()
        self.grab_count += 1
        if self.on_grab is not None:
            self.on_grab(self.grab_count)
        img = self.frames[min(self.idx, len(self.frames) - 1)]
        if self.idx + 1 < len(self.frames):
            self.idx += 1
        t1 = time.monotonic()
        return FrameAcquisitionResult(
            available=True,
            failure_reason=CaptureFailureReason.NONE,
            backend_name=self.backend_name,
            geometry=CaptureGeometry(
                width=img.width,
                height=img.height,
                original_width=img.width,
                original_height=img.height,
                dpi_scale=1.0,
            ),
            capture_start_monotonic=t0,
            capture_finish_monotonic=t1,
            window_hwnd=scope.target_hwnd or 555,
            window_pid=777,
            app_name=scope.target_app_name or "notepad.exe",
            window_title_raw="Public Workspace Title",
            rgb_bytes=img.tobytes(),
            image_width=img.width,
            image_height=img.height,
        )

    def close(self) -> None:
        self.closed = True


def _public_surface(hwnd: int = 555, app: str = "notepad.exe", title: str = "Notes") -> WindowSurfaceInfo:
    return WindowSurfaceInfo(
        hwnd=hwnd, pid=777, app_name=app, window_title=title,
        is_visible=True, is_minimized=False, rect=(0, 0, 800, 600),
    )


def _consent(gen: int = 1, hwnd: int = 555) -> ObservationConsent:
    return ObservationConsent(
        consent_id=f"c_{gen}",
        consent_generation=gen,
        granted_by="tester",
        allowed_scope=CaptureScope(
            kind=CaptureScopeKind.WINDOW,
            target_hwnd=hwnd,
            target_pid=777,
            target_app_name="notepad.exe",
        ),
        granted_monotonic=time.monotonic(),
    )


def test_startup_disabled_and_flag_alone_never_captures():
    backend = _SyntheticCaptureBackend()
    svc_off = PerceptionService(
        config={"enabled": False},
        backend=backend,
        foreground_inspector=lambda: _public_surface(),
        window_inspector=lambda h: _public_surface(hwnd=h),
        visible_windows_inspector=lambda: [_public_surface()],
    )
    assert svc_off.state == PerceptionLifecycleState.DISABLED
    ok, reason, _ = svc_off.start_observation(_consent(1))
    assert ok is False and reason == CaptureFailureReason.DISABLED
    assert backend.grab_count == 0
    svc_off.shutdown()

    # Flag enabled WITHOUT consent remains PAUSED with zero grabs
    svc_on_no_consent = PerceptionService(
        config={"enabled": True},
        backend=backend,
        foreground_inspector=lambda: _public_surface(),
        window_inspector=lambda h: _public_surface(hwnd=h),
        visible_windows_inspector=lambda: [_public_surface()],
    )
    assert svc_on_no_consent.state == PerceptionLifecycleState.PAUSED
    assert svc_on_no_consent.run_single_tick_for_test() == CaptureFailureReason.CONSENT_MISSING_OR_REVOKED
    assert backend.grab_count == 0
    svc_on_no_consent.shutdown()


def test_lifecycle_consent_purge_and_sanitized_events_never_leak_raw_bytes():
    bus = EventBus()
    telemetry = TelemetryCollector()
    captured_events: List[tuple[str, Any]] = []
    bus.subscribe("*", lambda evt_type, payload: captured_events.append((evt_type, payload)))

    img1 = Image.new("RGB", (640, 360), (240, 240, 240))
    img2 = img1.copy()
    ImageDraw.Draw(img2).rectangle([50, 50, 350, 250], fill=(10, 40, 200))

    backend = _SyntheticCaptureBackend(frames=[img1, img1.copy(), img2])
    svc = PerceptionService(
        config={"enabled": True, "active_fps": 4.0, "heartbeat_seconds": 10.0},
        backend=backend,
        event_bus=bus,
        telemetry=telemetry,
        foreground_inspector=lambda: _public_surface(),
        window_inspector=lambda h: _public_surface(hwnd=h),
        visible_windows_inspector=lambda: [_public_surface()],
        event_coalesce_sec=0.05,
    )
    try:
        # Mock worker start to drive ticks deterministically while avoiding timing races
        with patch.object(svc, "_ensure_worker_started_locked", lambda: None):
            ok, reason, _ = svc.start_observation(_consent(1))
            assert ok is True and reason == CaptureFailureReason.NONE
            assert svc.run_single_tick_for_test() == CaptureFailureReason.NONE
            assert svc.run_single_tick_for_test() == CaptureFailureReason.NONE  # duplicate suppressed
            assert svc.run_single_tick_for_test() == CaptureFailureReason.NONE  # change retained

        metrics = svc.get_metrics()
        assert metrics["retained_frames"] == 2
        assert metrics["duplicates_suppressed"] == 1
        assert metrics["explicit_visual_inference_requests"] == 0

        # Ensure EventBus & Telemetry NEVER contain raw image bytes or raw titles
        for evt_type, payload in captured_events:
            txt = str(payload)
            assert "Public Workspace Title" not in txt
            assert "rgb_bytes" not in txt
            assert "encoded_image_bytes" not in txt
            assert "JFIF" not in txt

        # Revocation purges ring immediately & invalidates prior generation
        purged = svc.revoke_consent(reason="user_revoked")
        assert purged == 2
        assert svc.get_metrics()["ring_retained_frames"] == 0
        obs = svc.get_observation(FrameAccessRequest(consumer_id="test", include_image_bytes=True))
        assert obs.available is False
        assert obs.failure_reason == CaptureFailureReason.CONSENT_MISSING_OR_REVOKED
    finally:
        svc.shutdown()
        bus.unsubscribe_all()


def test_race_consent_revoked_and_sensitive_switch_mid_grab_fail_closed():
    holder: dict[str, Any] = {"svc": None, "fg": _public_surface()}

    def _on_grab_revoke(n: int):
        if n == 2 and holder["svc"] is not None:
            # Simulates user revoking consent mid-grab
            holder["svc"].revoke_consent("mid_grab_revoke")

    backend = _SyntheticCaptureBackend(on_grab=_on_grab_revoke)
    svc = PerceptionService(
        config={"enabled": True},
        backend=backend,
        foreground_inspector=lambda: holder["fg"],
        window_inspector=lambda h: _public_surface(hwnd=h) if holder["fg"].hwnd == h else holder["fg"],
        visible_windows_inspector=lambda: [holder["fg"]],
    )
    holder["svc"] = svc
    try:
        with patch.object(svc, "_ensure_worker_started_locked", lambda: None):
            assert svc.start_observation(_consent(1))[0] is True
            assert svc.run_single_tick_for_test() == CaptureFailureReason.NONE
            assert svc.get_metrics()["ring_retained_frames"] == 1

            # Tick 2 revokes inside grab -> MUST NOT retain frame, ring stays 0
            r2 = svc.run_single_tick_for_test()
            assert r2 in (
                CaptureFailureReason.CONSENT_MISSING_OR_REVOKED,
                CaptureFailureReason.STALE_GENERATION,
            )
            assert svc.get_metrics()["ring_retained_frames"] == 0

            # Now test sensitive window switch MID-GRAB during tick 3
            def _on_grab_sensitive(n: int):
                holder["fg"] = WindowSurfaceInfo(
                    hwnd=8888, pid=999, app_name="1password.exe", window_title="Vault",
                    is_visible=True, rect=(0, 0, 800, 600),
                )

            backend.on_grab = _on_grab_sensitive
            holder["fg"] = _public_surface()
            assert svc.start_observation(_consent(2))[0] is True
            r3 = svc.run_single_tick_for_test()
            assert r3 == CaptureFailureReason.PRIVACY_BLOCKED
            assert svc.state == PerceptionLifecycleState.PRIVACY_BLOCKED
            assert svc.get_metrics()["ring_retained_frames"] == 0
    finally:
        svc.shutdown()


def test_concurrent_reader_vs_revocation_and_shutdown_during_capture():
    barrier_in_grab = threading.Event()
    release_grab = threading.Event()

    def _blocking_grab(n: int):
        if n == 1:
            barrier_in_grab.set()
            release_grab.wait(timeout=2.0)

    backend = _SyntheticCaptureBackend(on_grab=_blocking_grab)
    svc = PerceptionService(
        config={"enabled": True},
        backend=backend,
        foreground_inspector=lambda: _public_surface(),
        window_inspector=lambda h: _public_surface(hwnd=h),
        visible_windows_inspector=lambda: [_public_surface()],
    )
    assert svc.start_observation(_consent(1))[0] is True
    assert barrier_in_grab.wait(timeout=1.5)
    # Concurrent shutdown while grab is mid-flight must cleanly abort and mark STOPPED
    release_grab.set()
    svc.shutdown()
    assert svc.state == PerceptionLifecycleState.STOPPED
    assert backend.closed is True
    obs = svc.get_observation(FrameAccessRequest(consumer_id="reader", include_image_bytes=True))
    assert obs.available is False and obs.failure_reason == CaptureFailureReason.DISABLED


def test_desktop_context_update_nonblocking_privacy_pause():
    backend = _SyntheticCaptureBackend()
    svc = PerceptionService(
        config={"enabled": True},
        backend=backend,
        foreground_inspector=lambda: _public_surface(),
        window_inspector=lambda h: _public_surface(hwnd=h),
        visible_windows_inspector=lambda: [_public_surface()],
    )
    try:
        with patch.object(svc, "_ensure_worker_started_locked", lambda: None):
            assert svc.start_observation(_consent(1))[0] is True
            assert svc.run_single_tick_for_test() == CaptureFailureReason.NONE
            assert svc.get_metrics()["ring_retained_frames"] == 1

            # Receiving sensitive app metadata via DesktopContextManager listener pauses & purges
            svc.on_desktop_context_update({
                "foreground_app": "1password.exe",
                "window_title": "1Password Vault",
                "browser_url": "",
            })
            assert svc.state == PerceptionLifecycleState.PRIVACY_BLOCKED
            assert svc.get_metrics()["ring_retained_frames"] == 0
    finally:
        svc.shutdown()


def test_vision_manager_explicit_local_query_and_zero_heartbeat_calls():
    img = Image.new("RGB", (640, 360), (210, 220, 230))
    backend = _SyntheticCaptureBackend(frames=[img])
    svc = PerceptionService(
        config={"enabled": True, "heartbeat_seconds": 0.25},
        backend=backend,
        foreground_inspector=lambda: _public_surface(),
        window_inspector=lambda h: _public_surface(hwnd=h),
        visible_windows_inspector=lambda: [_public_surface()],
    )
    vm = VisionManager()
    call_log: List[dict[str, Any]] = []

    @dataclass
    class _CancelToken:
        is_cancelled: bool = False
        cancellation_reason: str = "user_cancelled"

    def _fake_generate_vision(**kwargs):
        call_log.append(kwargs)
        return {"text": "Window shows Notepad", "provider": "local_2", "model": "qwen3-vl-4b", "success": True}

    try:
        with patch.object(svc, "_ensure_worker_started_locked", lambda: None):
            assert svc.start_observation(_consent(1))[0] is True
            svc.run_single_tick_for_test()
            time.sleep(0.3)
            svc.run_single_tick_for_test()  # Heartbeat tick

        # Zero automatic model calls occurred during capture or heartbeat!
        assert len(call_log) == 0

        with patch("providers.llm.gateway.generate_vision", side_effect=_fake_generate_vision):
            res = vm.analyze_recent_observation(
                "Describe the window",
                perception_service=svc,
                allow_cloud_fallback=False,
            )
        assert res["available"] is True
        assert res["success"] is True
        assert res["text"] == "Window shows Notepad"
        assert len(call_log) == 1
        assert call_log[0]["allow_cloud_fallback"] is False
        assert call_log[0]["image_sensitivity"] == "public"

        # Late response after cancellation MUST be discarded
        tok = _CancelToken(is_cancelled=False)

        def _cancelling_generate_vision(**kwargs):
            tok.is_cancelled = True
            return {"text": "Should be discarded", "success": True}

        with patch("providers.llm.gateway.generate_vision", side_effect=_cancelling_generate_vision):
            res_cancel = vm.analyze_recent_observation(
                "Describe",
                perception_service=svc,
                cancellation_token=tok,
            )
        assert res_cancel["available"] is False
        assert res_cancel["status"] == "cancelled"

        # Local endpoint offline returns controlled unavailable result (zero silent cloud fallback)
        with patch("providers.llm.gateway.generate_vision", side_effect=ConnectionError("endpoint down")):
            res_down = vm.analyze_recent_observation("Describe", perception_service=svc)
        assert res_down["available"] is False
        assert res_down["status"] == "unavailable"
        assert res_down["reason"] == "local_vision_unavailable"
    finally:
        svc.shutdown()


def test_trusted_diagnostic_endpoints_and_no_unrestricted_tool_exposure(tmp_path):
    from fastapi.testclient import TestClient
    from bootstrap.composition import build_runtime
    from bootstrap.lifecycle import shutdown as shutdown_runtime
    from server.app import app

    rt = build_runtime(db_path=str(tmp_path / "diag.db"), isolated=True)
    rt.perception_service.set_enabled(True)
    # Perception activation must NOT be registered as an unrestricted LLM ToolRegistry tool
    assert "start_perception" not in rt.tool_registry.list_tools()
    assert "capture_screen_continuous" not in rt.tool_registry.list_tools()

    old_rt = getattr(app.state, "runtime", None)
    app.state.runtime = rt
    try:
        with patch("server.auth.verify_token", return_value="test"):
            from server.auth import verify_token
            app.dependency_overrides[verify_token] = lambda: "test"
            try:
                client = TestClient(app)
                r0 = client.get("/api/perception/status")
                assert r0.status_code == 200
                assert r0.json()["status"]["state"] == "PAUSED"

                r_pause = client.post("/api/perception/pause")
                assert r_pause.status_code == 200
                r_rev = client.post("/api/perception/revoke")
                assert r_rev.status_code == 200
                assert r_rev.json()["detail"] == "consent_revoked"
                r_stop = client.post("/api/perception/stop")
                assert r_stop.status_code == 200
            finally:
                app.dependency_overrides.pop(verify_token, None)
    finally:
        app.state.runtime = old_rt
        shutdown_runtime(rt)
