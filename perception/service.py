"""Runtime-owned local continuous perception orchestrator service (Phase P0-B).

Implements a single bounded capture/change worker thread without introducing
a fifth agent or auto-invoking any LLM/VLM on capture ticks or heartbeats.
All observations stay local and volatile in RAM unless explicitly retrieved
by an authorized local consumer (e.g., VisionManager).
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import replace
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

from PIL import Image

from config.settings import get_perception_config, is_perception_cloud_vision_allowed
from contracts.perception import (
    CaptureFailureReason,
    CaptureGeometry,
    CaptureScope,
    CaptureScopeKind,
    FrameAccessRequest,
    FrameAcquisitionResult,
    FrameMetadata,
    ObservationConsent,
    PerceptionLifecycleState,
    PermittedObservation,
    PrivacyClassification,
    hash_title_identifier,
)
from core.system_events.event_types import SystemEventType
from events.bus import EventBus, get_event_bus
from events.telemetry import TelemetryCollector, get_telemetry_collector
from logs.logger import logger
from perception.capture import (
    CaptureBackend,
    create_capture_backend,
    enumerate_visible_windows,
    inspect_foreground_surface,
    inspect_win32_window,
)
from perception.gate import ChangeGate, downscale, encode_jpeg
from perception.privacy import ObservationPrivacyPolicy, WindowSurfaceInfo
from perception.ring import FrameRing


SurfaceInspector = Callable[[], Optional[WindowSurfaceInfo]]
WindowInspector = Callable[[int], Optional[WindowSurfaceInfo]]
VisibleWindowsInspector = Callable[[], Sequence[WindowSurfaceInfo]]


def _close_pil(img: Optional[Image.Image]) -> None:
    if img is not None:
        try:
            img.close()
        except Exception:
            pass


class PerceptionService:
    """Shared runtime-owned read-only local perception infrastructure."""

    def __init__(
        self,
        *,
        runtime_id: str = "default",
        runtime_generation: int = 1,
        isolated: bool = False,
        config: Optional[Dict[str, Any]] = None,
        backend: Optional[CaptureBackend] = None,
        privacy_policy: Optional[ObservationPrivacyPolicy] = None,
        event_bus: Optional[EventBus] = None,
        telemetry: Optional[TelemetryCollector] = None,
        foreground_inspector: Optional[SurfaceInspector] = None,
        window_inspector: Optional[WindowInspector] = None,
        visible_windows_inspector: Optional[VisibleWindowsInspector] = None,
        cloud_allowed_fn: Optional[Callable[[], bool]] = None,
        event_coalesce_sec: float = 0.25,
    ) -> None:
        cfg = dict(get_perception_config() if config is None else config)
        self._runtime_id = runtime_id
        self._runtime_generation = max(1, int(runtime_generation))
        self._isolated = bool(isolated)

        self._enabled = bool(cfg.get("enabled", False))
        self._active_fps = max(0.1, float(cfg.get("active_fps", 4.0)))
        self._low_activity_fps = max(0.05, float(cfg.get("low_activity_fps", 0.5)))
        self._heartbeat_seconds = max(0.25, float(cfg.get("heartbeat_seconds", 2.0)))
        self._max_image_edge = max(320, int(cfg.get("max_image_edge", 1280)))
        self._jpeg_quality = max(20, min(95, int(cfg.get("jpeg_quality", 70))))
        self._change_threshold = max(0.1, float(cfg.get("change_threshold", 1.5)))
        self._max_frame_age_sec = max(0.5, float(cfg.get("max_frame_age_sec", 10.0)))
        self._event_coalesce_sec = max(0.05, float(event_coalesce_sec))

        self._privacy = privacy_policy or ObservationPrivacyPolicy(
            excluded_apps=cfg.get("excluded_apps") or ()
        )
        self._gate = ChangeGate(
            threshold=self._change_threshold,
            heartbeat_s=self._heartbeat_seconds,
        )
        self._ring = FrameRing(
            max_frames=int(cfg.get("ring_max_frames", 8)),
            max_bytes=int(cfg.get("ring_max_bytes", 36_700_160)),
            max_age_sec=self._max_frame_age_sec,
        )
        self._backend_name = str(cfg.get("capture_backend", "mss"))
        self._backend: Optional[CaptureBackend] = backend
        self._event_bus = event_bus
        self._telemetry = telemetry
        self._cloud_allowed_fn = cloud_allowed_fn or is_perception_cloud_vision_allowed

        self._foreground_inspector = foreground_inspector or inspect_foreground_surface
        self._window_inspector = window_inspector or inspect_win32_window
        self._visible_windows_inspector = visible_windows_inspector or enumerate_visible_windows

        self._lock = threading.RLock()
        self._wake_cond = threading.Condition(self._lock)
        self._pending_trigger = False
        self._worker_stop_requested = False
        self._worker: Optional[threading.Thread] = None

        # Startup MUST remain passive/disabled until explicit user consent is granted.
        self._state = (
            PerceptionLifecycleState.PAUSED if self._enabled else PerceptionLifecycleState.DISABLED
        )
        self._consent: Optional[ObservationConsent] = None
        self._capture_session_id = ""
        self._capture_session_generation = 0
        self._active_mode = True
        self._last_failure_reason = (
            CaptureFailureReason.NONE if self._enabled else CaptureFailureReason.DISABLED
        )
        self._last_failure_detail = ""
        self._last_state_change_monotonic = time.monotonic()
        self._last_event_emit_monotonic: Dict[str, float] = {}
        self._last_blocked_signature: Optional[Tuple[str, str, str]] = None
        self._overlay_suppression_hook: Optional[Callable[[bool], None]] = None

        # Telemetry metrics
        self._metrics: Dict[str, Any] = {
            "capture_attempts": 0,
            "successful_captures": 0,
            "failed_captures": 0,
            "retained_frames": 0,
            "duplicates_suppressed": 0,
            "heartbeat_frames": 0,
            "significant_changes": 0,
            "privacy_blocked_captures": 0,
            "capture_unavailable_count": 0,
            "dropped_capture_work": 0,
            "buffer_purges": 0,
            "explicit_visual_inference_requests": 0,
            "last_capture_latency_ms": 0.0,
            "last_change_gate_latency_ms": 0.0,
            "capture_latency_ms_total": 0.0,
            "change_gate_latency_ms_total": 0.0,
            "capture_latency_samples": 0,
            "change_gate_samples": 0,
        }

    # ── Read-only properties ──────────────────────────────────────────────────

    @property
    def runtime_id(self) -> str:
        return self._runtime_id

    @property
    def runtime_generation(self) -> int:
        return self._runtime_generation

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def state(self) -> PerceptionLifecycleState:
        with self._lock:
            return self._state

    @property
    def privacy_policy(self) -> ObservationPrivacyPolicy:
        return self._privacy

    @property
    def capture_session_generation(self) -> int:
        with self._lock:
            return self._capture_session_generation

    def register_overlay_suppression_hook(self, hook: Optional[Callable[[bool], None]]) -> None:
        """Register fallback hook used only if cursor overlay cannot set WDA_EXCLUDEFROMCAPTURE."""
        with self._lock:
            self._overlay_suppression_hook = hook

    def set_enabled(self, enabled: bool) -> None:
        """Toggle feature gate; disabling immediately revokes active capture."""
        enabled_b = bool(enabled)
        with self._lock:
            self._enabled = enabled_b
            if not enabled_b:
                self._revoke_locked(
                    new_state=PerceptionLifecycleState.DISABLED,
                    reason="feature_disabled",
                    failure_reason=CaptureFailureReason.DISABLED,
                )
            elif self._state == PerceptionLifecycleState.DISABLED:
                self._state = PerceptionLifecycleState.PAUSED
                self._last_failure_reason = CaptureFailureReason.CONSENT_MISSING_OR_REVOKED

    def set_activity_mode(self, active_mode: bool) -> None:
        """Switch between active (default 4 FPS) and low-activity (0.5 FPS) cadence."""
        with self._lock:
            self._active_mode = bool(active_mode)
            self._wake_cond.notify_all()

    def trigger_capture_check(self) -> bool:
        """Coalesced trigger for an immediate tick without queueing backlog."""
        with self._lock:
            if self._state != PerceptionLifecycleState.OBSERVING or self._worker_stop_requested:
                return False
            if self._pending_trigger:
                self._metrics["dropped_capture_work"] += 1
                self._inc_telemetry_counter("perception.dropped_capture_work")
                return False
            self._pending_trigger = True
            self._wake_cond.notify_all()
            return True

    # ── Explicit Consent & Lifecycle Control ──────────────────────────────────

    def start_observation(
        self,
        consent: ObservationConsent,
        *,
        active_mode: bool = True,
    ) -> Tuple[bool, CaptureFailureReason, str]:
        """Start read-only local observation ONLY after explicit valid consent."""
        now = time.monotonic()
        with self._lock:
            if self._state == PerceptionLifecycleState.STOPPED:
                self._ring.reopen()
                self._state = (
                    PerceptionLifecycleState.PAUSED
                    if self._enabled
                    else PerceptionLifecycleState.DISABLED
                )
            if not self._enabled:
                return False, CaptureFailureReason.DISABLED, "perception_disabled"
            valid_c, c_reason = consent.is_valid(now)
            if not valid_c:
                return False, c_reason, f"invalid_consent:{c_reason.value}"

            backend = self._ensure_backend_locked()
            if not backend.is_available():
                self._state = PerceptionLifecycleState.CAPTURE_UNAVAILABLE
                self._last_failure_reason = CaptureFailureReason.BACKEND_ERROR
                self._last_failure_detail = "capture_backend_unavailable"
                self._emit_event_locked(
                    SystemEventType.PERCEPTION_CAPTURE_UNAVAILABLE,
                    {"reason": "backend_unavailable"},
                    force=True,
                )
                return False, CaptureFailureReason.BACKEND_ERROR, "capture_backend_unavailable"

            ok_open, open_reason, open_detail = backend.open_scope(consent.allowed_scope)
            if not ok_open:
                self._last_failure_reason = open_reason
                self._last_failure_detail = open_detail
                if open_reason in (
                    CaptureFailureReason.PRIVACY_BLOCKED,
                    CaptureFailureReason.SECURE_DESKTOP,
                ):
                    self._state = PerceptionLifecycleState.PRIVACY_BLOCKED
                    self._emit_event_locked(
                        SystemEventType.PERCEPTION_PRIVACY_BLOCKED,
                        {"reason": open_detail},
                        force=True,
                    )
                else:
                    self._state = PerceptionLifecycleState.CAPTURE_UNAVAILABLE
                    self._emit_event_locked(
                        SystemEventType.PERCEPTION_CAPTURE_UNAVAILABLE,
                        {"reason": open_detail},
                        force=True,
                    )
                return False, open_reason, open_detail

            self._consent = consent
            self._active_mode = bool(active_mode)
            self._capture_session_generation += 1
            self._capture_session_id = f"pc_{uuid.uuid4().hex[:12]}"
            self._gate.reset()
            self._ring.invalidate_generation(bump_generation=True)
            # Align ring generation with service session generation for monotonic fencing.
            self._state = PerceptionLifecycleState.OBSERVING
            self._last_failure_reason = CaptureFailureReason.NONE
            self._last_failure_detail = ""
            self._last_state_change_monotonic = now
            self._worker_stop_requested = False
            self._ensure_worker_started_locked()

            meta_payload = {
                "runtime_id": self._runtime_id,
                "runtime_generation": self._runtime_generation,
                "capture_session_id": self._capture_session_id,
                "capture_session_generation": self._capture_session_generation,
                "consent_id": consent.consent_id,
                "consent_generation": consent.consent_generation,
                "scope": consent.allowed_scope.to_public_dict(),
                "active_mode": self._active_mode,
            }
            self._emit_event_locked(SystemEventType.PERCEPTION_STARTED, meta_payload, force=True)
            self._wake_cond.notify_all()
            return True, CaptureFailureReason.NONE, "started"

    def pause(self, reason: str = "paused_by_request") -> bool:
        """Pause scheduled capture without purging existing valid consent unless revoked."""
        with self._lock:
            if self._state in (
                PerceptionLifecycleState.DISABLED,
                PerceptionLifecycleState.STOPPED,
                PerceptionLifecycleState.STOPPING,
            ):
                return False
            self._state = PerceptionLifecycleState.PAUSED
            self._last_state_change_monotonic = time.monotonic()
            self._emit_event_locked(
                SystemEventType.PERCEPTION_PAUSED,
                {"reason": str(reason)[:80], "capture_session_id": self._capture_session_id},
                force=True,
            )
            self._wake_cond.notify_all()
            return True

    def resume(self) -> Tuple[bool, CaptureFailureReason, str]:
        """Resume capture only if explicit consent is still active and valid."""
        now = time.monotonic()
        with self._lock:
            if not self._enabled:
                return False, CaptureFailureReason.DISABLED, "perception_disabled"
            if self._consent is None:
                return False, CaptureFailureReason.CONSENT_MISSING_OR_REVOKED, "no_consent"
            valid_c, c_reason = self._consent.is_valid(now)
            if not valid_c:
                self._revoke_locked(
                    new_state=PerceptionLifecycleState.PAUSED,
                    reason="consent_expired_on_resume",
                    failure_reason=c_reason,
                )
                return False, c_reason, "consent_invalid"
            self._state = PerceptionLifecycleState.OBSERVING
            self._last_failure_reason = CaptureFailureReason.NONE
            self._last_failure_detail = ""
            self._last_state_change_monotonic = now
            self._ensure_worker_started_locked()
            self._emit_event_locked(
                SystemEventType.PERCEPTION_STARTED,
                {"reason": "resumed", "capture_session_id": self._capture_session_id},
                force=True,
            )
            self._wake_cond.notify_all()
            return True, CaptureFailureReason.NONE, "resumed"

    def revoke_consent(self, reason: str = "consent_revoked") -> int:
        """Immediately revoke consent, invalidate generation, and purge all volatile frames."""
        with self._lock:
            new_state = (
                PerceptionLifecycleState.PAUSED
                if self._enabled
                else PerceptionLifecycleState.DISABLED
            )
            return self._revoke_locked(
                new_state=new_state,
                reason=reason,
                failure_reason=CaptureFailureReason.CONSENT_MISSING_OR_REVOKED,
            )

    def stop(self, reason: str = "stopped_by_request") -> int:
        """Stop current observation session and purge volatile frame ring."""
        with self._lock:
            new_state = (
                PerceptionLifecycleState.PAUSED
                if self._enabled
                else PerceptionLifecycleState.DISABLED
            )
            purged = self._revoke_locked(
                new_state=new_state,
                reason=reason,
                failure_reason=CaptureFailureReason.CONSENT_MISSING_OR_REVOKED,
                emit_stopped=True,
            )
            return purged

    def shutdown(self) -> None:
        """Cleanly terminate worker thread, release backend resources, and purge all memory."""
        worker_ref: Optional[threading.Thread] = None
        backend_ref: Optional[CaptureBackend] = None
        with self._lock:
            if self._state == PerceptionLifecycleState.STOPPED and self._worker is None:
                return
            self._state = PerceptionLifecycleState.STOPPING
            self._worker_stop_requested = True
            self._consent = None
            self._capture_session_generation += 1
            self._gate.reset()
            purged = self._ring.retained_count
            self._ring.shutdown()
            if purged > 0:
                self._metrics["buffer_purges"] += 1
            worker_ref = self._worker
            self._worker = None
            backend_ref = self._backend
            self._wake_cond.notify_all()

        if worker_ref is not None and worker_ref is not threading.current_thread():
            try:
                worker_ref.join(timeout=2.0)
            except Exception:
                pass

        if backend_ref is not None:
            try:
                backend_ref.close()
            except Exception:
                pass

        with self._lock:
            self._state = PerceptionLifecycleState.STOPPED
            self._last_state_change_monotonic = time.monotonic()

    # ── External Metadata Integration (DesktopContextManager) ────────────────

    def on_desktop_context_update(self, ctx: Any) -> None:
        """Non-blocking listener for DesktopContextManager metadata events.

        Does NOT trust 1-second polled metadata for pixel privacy decisions; simply
        pauses immediately if an excluded/sensitive window appears and wakes the
        capture loop so scope changes are inspected promptly.
        """
        if ctx is None:
            return
        if isinstance(ctx, dict):
            app_name = str(ctx.get("foreground_app") or ctx.get("active_app") or ctx.get("app_name") or "")
            win_title = str(ctx.get("window_title") or "")
            browser_url = str(ctx.get("browser_url") or "")
            if browser_url in ("None", "unknown"):
                browser_url = ""
            pid = int(ctx.get("process_id") or ctx.get("pid") or 0)
        else:
            app_name = str(getattr(ctx, "foreground_app", "") or getattr(ctx, "active_app", "") or "")
            win_title = str(getattr(ctx, "window_title", "") or "")
            browser_url = str(getattr(ctx, "browser_url", "") or "")
            pid = int(getattr(ctx, "process_id", 0) or 0)
        with self._lock:
            if self._state != PerceptionLifecycleState.OBSERVING or self._consent is None:
                return
            surface = WindowSurfaceInfo(
                hwnd=0,
                pid=pid,
                app_name=app_name,
                window_title=win_title,
                browser_url=browser_url,
                is_visible=True,
            )
            pclass, preason = self._privacy.classify_surface(surface)
            if pclass != PrivacyClassification.PUBLIC:
                # Immediately purge/block without trusting 1s poll to restore.
                self._capture_session_generation += 1
                self._ring.invalidate_generation(bump_generation=True)
                self._gate.reset()
                self._metrics["buffer_purges"] += 1
                self._metrics["privacy_blocked_captures"] += 1
                self._state = PerceptionLifecycleState.PRIVACY_BLOCKED
                self._last_failure_reason = CaptureFailureReason.PRIVACY_BLOCKED
                self._last_failure_detail = f"ctx_{preason}"
                self._emit_event_locked(
                    SystemEventType.PERCEPTION_PRIVACY_BLOCKED,
                    {"reason": f"ctx_{preason}", "privacy_class": pclass.value},
                )
                self._wake_cond.notify_all()
                return
            self._emit_event_locked(
                SystemEventType.PERCEPTION_SCOPE_CHANGED,
                {"app_name": app_name[:60], "pid": pid},
            )
            if not self._pending_trigger:
                self._pending_trigger = True
                self._wake_cond.notify_all()

    # ── Read-Only Authorized Observation Retrieval ────────────────────────────

    def get_latest_metadata(
        self,
        *,
        requested_scope: Optional[CaptureScope] = None,
        max_age_sec: Optional[float] = None,
    ) -> PermittedObservation:
        """Return sanitized FrameMetadata without image bytes."""
        req = FrameAccessRequest(
            consumer_id="metadata_reader",
            requested_scope=requested_scope,
            max_age_sec=self._max_frame_age_sec if max_age_sec is None else max_age_sec,
            include_image_bytes=False,
            allow_cloud_egress=False,
        )
        return self.get_observation(req)

    def get_observation(self, request: FrameAccessRequest) -> PermittedObservation:
        """Retrieve a permitted observation satisfying all 7 privacy/freshness layers."""
        now = time.monotonic()
        with self._lock:
            if not self._enabled or self._state in (
                PerceptionLifecycleState.DISABLED,
                PerceptionLifecycleState.STOPPING,
                PerceptionLifecycleState.STOPPED,
            ):
                return PermittedObservation(
                    available=False,
                    failure_reason=CaptureFailureReason.DISABLED,
                    detail="perception_unavailable_or_stopped",
                )
            if self._state == PerceptionLifecycleState.PRIVACY_BLOCKED:
                return PermittedObservation(
                    available=False,
                    failure_reason=CaptureFailureReason.PRIVACY_BLOCKED,
                    detail=self._last_failure_detail or "perception_privacy_blocked",
                )
            if self._consent is None:
                return PermittedObservation(
                    available=False,
                    failure_reason=CaptureFailureReason.CONSENT_MISSING_OR_REVOKED,
                    detail="no_active_consent",
                )
            valid_c, c_reason = self._consent.is_valid(now)
            if not valid_c:
                return PermittedObservation(
                    available=False,
                    failure_reason=c_reason,
                    detail="consent_expired_or_revoked",
                )
            if (
                request.expected_consent_generation is not None
                and request.expected_consent_generation != self._consent.consent_generation
            ):
                return PermittedObservation(
                    available=False,
                    failure_reason=CaptureFailureReason.STALE_GENERATION,
                    detail="consent_generation_mismatch",
                )
            if (
                request.expected_capture_session_generation is not None
                and request.expected_capture_session_generation != self._capture_session_generation
            ):
                return PermittedObservation(
                    available=False,
                    failure_reason=CaptureFailureReason.STALE_GENERATION,
                    detail="capture_session_generation_mismatch",
                )

            consent_snap = self._consent
            ring_gen = self._ring.generation

        # Layer 6: revalidate active foreground surface when image bytes are requested
        if request.include_image_bytes:
            fg = self._safe_inspect_foreground()
            if fg is not None:
                fg_class, fg_reason = self._privacy.classify_surface(fg)
                if fg_class != PrivacyClassification.PUBLIC:
                    return PermittedObservation(
                        available=False,
                        failure_reason=CaptureFailureReason.PRIVACY_BLOCKED,
                        detail=f"live_foreground_blocked:{fg_reason}",
                    )

        meta, img_bytes, reason = self._ring.latest(
            now_monotonic=now,
            max_age_sec=request.max_age_sec,
            include_image_bytes=request.include_image_bytes,
            expected_generation=ring_gen,
            require_captured_after_monotonic=request.require_captured_after_monotonic,
            requested_scope=request.requested_scope,
        )
        if meta is None:
            return PermittedObservation(
                available=False,
                failure_reason=reason,
                detail="no_matching_frame_in_ring",
            )

        with self._lock:
            # Final race check against concurrent revocation/purge right after ring read
            if self._consent is None or self._consent.consent_generation != meta.consent_generation:
                return PermittedObservation(
                    available=False,
                    failure_reason=CaptureFailureReason.CONSENT_MISSING_OR_REVOKED,
                    detail="revoked_during_retrieval",
                )
            if self._ring.generation != ring_gen:
                return PermittedObservation(
                    available=False,
                    failure_reason=CaptureFailureReason.STALE_GENERATION,
                    detail="generation_invalidated_during_retrieval",
                )
            current_consent = self._consent

        # Layer 7: explicit model disclosure egress authorization
        egress_ok, egress_reason = self._privacy.authorize_model_egress(
            privacy_class=meta.privacy_class,
            allow_cloud_egress=request.allow_cloud_egress,
            perception_cloud_allowed=bool(self._cloud_allowed_fn()),
            consent=current_consent,
        )
        if not egress_ok:
            return PermittedObservation(
                available=False,
                failure_reason=CaptureFailureReason.PRIVACY_BLOCKED,
                detail=egress_reason,
            )

        return PermittedObservation(
            available=True,
            metadata=meta,
            encoded_image_bytes=img_bytes if request.include_image_bytes else None,
            failure_reason=CaptureFailureReason.NONE,
            detail="ok",
        )

    def wait_for_observation(
        self,
        request: FrameAccessRequest,
        *,
        after_capture_start_monotonic: float,
        timeout_sec: float = 2.0,
        require_change: bool = False,
    ) -> PermittedObservation:
        """Wait safely for a new frame captured strictly after `after_capture_start_monotonic`."""
        with self._lock:
            if not self._enabled or self._consent is None:
                return PermittedObservation(
                    available=False,
                    failure_reason=CaptureFailureReason.CONSENT_MISSING_OR_REVOKED,
                    detail="perception_not_active",
                )
            ring_gen = self._ring.generation
            expected_c_gen = self._consent.consent_generation

        meta, _bytes, reason = self._ring.wait_for_frame(
            after_capture_start_monotonic=after_capture_start_monotonic,
            timeout_sec=timeout_sec,
            require_change=require_change,
            include_image_bytes=False,
            expected_generation=ring_gen,
        )
        if meta is None:
            return PermittedObservation(
                available=False,
                failure_reason=reason,
                detail="wait_aborted_or_timed_out",
            )
        scoped_req = replace(
            request,
            require_captured_after_monotonic=after_capture_start_monotonic,
            expected_consent_generation=(
                expected_c_gen
                if request.expected_consent_generation is None
                else request.expected_consent_generation
            ),
        )
        return self.get_observation(scoped_req)

    def note_visual_inference_request(self) -> None:
        """Record an explicit local visual inference request."""
        with self._lock:
            self._metrics["explicit_visual_inference_requests"] += 1
        self._inc_telemetry_counter("perception.explicit_visual_inference_requests")

    # ── Status & Metrics Inspection ───────────────────────────────────────────

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            consent = self._consent
            return {
                "runtime_id": self._runtime_id,
                "runtime_generation": self._runtime_generation,
                "isolated": self._isolated,
                "enabled": self._enabled,
                "state": self._state.value,
                "active_mode": self._active_mode,
                "has_consent": consent is not None and not consent.revoked,
                "consent_id": consent.consent_id if consent else None,
                "consent_generation": consent.consent_generation if consent else 0,
                "capture_session_id": self._capture_session_id or None,
                "capture_session_generation": self._capture_session_generation,
                "scope": consent.allowed_scope.to_public_dict() if consent else None,
                "backend_name": self._backend_name,
                "cloud_vision_allowed": bool(self._cloud_allowed_fn()),
                "last_failure_reason": self._last_failure_reason.value,
                "last_failure_detail": self._last_failure_detail,
                "ring_retained_frames": self._ring.retained_count,
                "ring_retained_bytes": self._ring.retained_bytes,
                "ring_generation": self._ring.generation,
            }

    def get_metrics(self) -> Dict[str, Any]:
        with self._lock:
            out = dict(self._metrics)
            cap_n = max(1, int(out["capture_latency_samples"]))
            gate_n = max(1, int(out["change_gate_samples"]))
            out["mean_capture_latency_ms"] = round(out["capture_latency_ms_total"] / cap_n, 3) if out["capture_latency_samples"] else 0.0
            out["mean_change_gate_latency_ms"] = round(out["change_gate_latency_ms_total"] / gate_n, 3) if out["change_gate_samples"] else 0.0
            out["ring_retained_frames"] = self._ring.retained_count
            out["ring_retained_bytes"] = self._ring.retained_bytes
            out["ring_max_bytes"] = self._ring.max_bytes
            out["ring_max_frames"] = self._ring.max_frames
            out["ring_generation"] = self._ring.generation
            out["active_fps"] = self._active_fps
            out["low_activity_fps"] = self._low_activity_fps
            return out

    # ── Internal Worker & Helpers ─────────────────────────────────────────────

    def _ensure_backend_locked(self) -> CaptureBackend:
        if self._backend is None:
            self._backend = create_capture_backend(self._backend_name)
        return self._backend

    def _ensure_worker_started_locked(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._worker = threading.Thread(
            target=self._worker_loop,
            name=f"sam-perception-{self._runtime_id[:12]}",
            daemon=True,
        )
        self._worker.start()

    def _revoke_locked(
        self,
        *,
        new_state: PerceptionLifecycleState,
        reason: str,
        failure_reason: CaptureFailureReason,
        emit_stopped: bool = False,
    ) -> int:
        purged = self._ring.retained_count
        self._consent = None
        self._capture_session_generation += 1
        self._ring.invalidate_generation(bump_generation=True)
        self._gate.reset()
        self._state = new_state
        self._last_failure_reason = failure_reason
        self._last_failure_detail = str(reason)[:100]
        self._last_state_change_monotonic = time.monotonic()
        if purged > 0:
            self._metrics["buffer_purges"] += 1
            self._emit_event_locked(
                SystemEventType.PERCEPTION_BUFFER_PURGED,
                {"purged_frames": purged, "reason": str(reason)[:80]},
                force=True,
            )
        evt = SystemEventType.PERCEPTION_STOPPED if emit_stopped else SystemEventType.PERCEPTION_PAUSED
        self._emit_event_locked(
            evt,
            {"reason": str(reason)[:80], "capture_session_generation": self._capture_session_generation},
            force=True,
        )
        self._wake_cond.notify_all()
        return purged

    def _worker_loop(self) -> None:
        next_due = time.monotonic()
        while True:
            with self._lock:
                if self._worker_stop_requested or self._state in (
                    PerceptionLifecycleState.STOPPING,
                    PerceptionLifecycleState.STOPPED,
                ):
                    return
                observing = self._state in (
                    PerceptionLifecycleState.OBSERVING,
                    PerceptionLifecycleState.PRIVACY_BLOCKED,
                    PerceptionLifecycleState.CAPTURE_UNAVAILABLE,
                ) and self._consent is not None and self._enabled
                if not observing:
                    self._pending_trigger = False
                    self._wake_cond.wait(timeout=0.5)
                    next_due = time.monotonic()
                    continue

                interval = 1.0 / (self._active_fps if self._active_mode else self._low_activity_fps)
                now = time.monotonic()
                if not self._pending_trigger and now < next_due:
                    self._wake_cond.wait(timeout=min(0.25, max(0.01, next_due - now)))
                    continue
                self._pending_trigger = False
                next_due = time.monotonic() + interval

            try:
                self._run_capture_iteration()
            except Exception as exc:
                logger.debug(f"[PerceptionService] Unexpected capture tick error: {exc}")

    def run_single_tick_for_test(self) -> CaptureFailureReason:
        """Deterministic single-tick execution helper for controlled unit/integration tests."""
        return self._run_capture_iteration()

    def _safe_inspect_foreground(self) -> Optional[WindowSurfaceInfo]:
        try:
            return self._foreground_inspector()
        except Exception:
            return None

    def _safe_inspect_window(self, hwnd: int) -> Optional[WindowSurfaceInfo]:
        try:
            return self._window_inspector(hwnd)
        except Exception:
            return None

    def _safe_inspect_overlaps(self) -> Sequence[WindowSurfaceInfo]:
        try:
            return tuple(self._visible_windows_inspector() or ())
        except Exception:
            return ()

    def _run_capture_iteration(self) -> CaptureFailureReason:
        now = time.monotonic()
        with self._lock:
            if not self._enabled or self._worker_stop_requested:
                return CaptureFailureReason.DISABLED
            if self._consent is None:
                return CaptureFailureReason.CONSENT_MISSING_OR_REVOKED
            consent_snap = self._consent
            consent_gen = consent_snap.consent_generation
            session_gen = self._capture_session_generation
            session_id = self._capture_session_id
            ring_gen = self._ring.generation
            policy_gen = self._privacy.policy_generation
            backend = self._ensure_backend_locked()
            overlay_hook = self._overlay_suppression_hook

        fg_surface = self._safe_inspect_foreground()
        # Check foreground sensitive state first (lock screen / UAC / password manager)
        if fg_surface is not None:
            fg_class, _fg_r = self._privacy.classify_surface(fg_surface)
            target_surface: Optional[WindowSurfaceInfo] = fg_surface if fg_class != PrivacyClassification.PUBLIC else None
        else:
            target_surface = None

        if target_surface is None:
            scope = consent_snap.allowed_scope
            if scope.kind == CaptureScopeKind.WINDOW and scope.target_hwnd:
                target_surface = self._safe_inspect_window(scope.target_hwnd)
            else:
                target_surface = fg_surface

        overlaps = self._safe_inspect_overlaps()
        pre_ok, pre_class, pre_reason, pre_detail = self._privacy.validate_before_acquisition(
            enabled=self._enabled,
            consent=consent_snap,
            now_monotonic=now,
            target_surface=target_surface,
            overlapping_surfaces=overlaps,
        )
        if not pre_ok:
            self._handle_tick_failure(
                reason=pre_reason,
                detail=pre_detail,
                privacy_class=pre_class,
                expected_session_gen=session_gen,
            )
            return pre_reason

        # Fallback overlay suppression hook only registered if WDA_EXCLUDEFROMCAPTURE failed
        if overlay_hook is not None:
            try:
                overlay_hook(True)
            except Exception:
                pass
        try:
            acq: FrameAcquisitionResult = backend.grab(consent_snap.allowed_scope)
        finally:
            if overlay_hook is not None:
                try:
                    overlay_hook(False)
                except Exception:
                    pass

        cap_ms = max(0.0, (acq.capture_finish_monotonic - acq.capture_start_monotonic) * 1000.0)
        cap_ok = bool(acq.available and acq.rgb_bytes and acq.image_width > 0 and acq.image_height > 0)
        with self._lock:
            self._metrics["capture_attempts"] += 1
            if cap_ok:
                self._metrics["successful_captures"] += 1
            else:
                self._metrics["failed_captures"] += 1
            self._metrics["last_capture_latency_ms"] = cap_ms
            self._metrics["capture_latency_ms_total"] += cap_ms
            self._metrics["capture_latency_samples"] += 1
        self._inc_telemetry_counter("perception.capture_attempts")
        self._record_telemetry_ms("perception.capture_latency_ms", cap_ms)

        if not cap_ok:
            self._handle_tick_failure(
                reason=acq.failure_reason if acq.failure_reason != CaptureFailureReason.NONE else CaptureFailureReason.BACKEND_ERROR,
                detail=acq.error_detail or "acquisition_failed",
                privacy_class=(
                    PrivacyClassification.SCREEN_LOCKED
                    if acq.failure_reason == CaptureFailureReason.SECURE_DESKTOP
                    else PrivacyClassification.PUBLIC
                ),
                expected_session_gen=session_gen,
            )
            return acq.failure_reason

        # Layer 4 TOCTOU revalidation right after acquiring pixels
        post_now = time.monotonic()
        post_fg = self._safe_inspect_foreground()
        if post_fg is not None and self._privacy.classify_surface(post_fg)[0] != PrivacyClassification.PUBLIC:
            post_surface = post_fg
        elif consent_snap.allowed_scope.kind == CaptureScopeKind.WINDOW and consent_snap.allowed_scope.target_hwnd:
            post_surface = self._safe_inspect_window(consent_snap.allowed_scope.target_hwnd)
        else:
            post_surface = WindowSurfaceInfo(
                hwnd=acq.window_hwnd,
                pid=acq.window_pid,
                app_name=acq.app_name,
                window_title=acq.window_title_raw,
                is_visible=True,
            ) if (acq.window_hwnd or acq.app_name or acq.window_title_raw) else post_fg

        post_overlaps = self._safe_inspect_overlaps()
        with self._lock:
            current_consent = self._consent
            current_session_gen = self._capture_session_generation

        if current_session_gen != session_gen:
            return CaptureFailureReason.STALE_GENERATION

        post_ok, post_class, post_reason, post_detail = self._privacy.validate_after_acquisition(
            consent=current_consent,
            expected_consent_generation=consent_gen,
            expected_policy_generation=policy_gen,
            now_monotonic=post_now,
            post_surface=post_surface,
            overlapping_surfaces=post_overlaps,
        )
        if not post_ok:
            self._handle_tick_failure(
                reason=post_reason,
                detail=post_detail,
                privacy_class=post_class,
                expected_session_gen=session_gen,
            )
            return post_reason

        # Process acquired pixels locally: downscale + ChangeGate + JPEG encoding
        raw_img: Optional[Image.Image] = None
        scaled_img: Optional[Image.Image] = None
        try:
            raw_img = Image.frombytes("RGB", (acq.image_width, acq.image_height), acq.rgb_bytes)
            scaled_img = downscale(raw_img, self._max_image_edge)
            change = self._gate.evaluate(scaled_img, post_now)

            with self._lock:
                self._metrics["last_change_gate_latency_ms"] = change.latency_ms
                self._metrics["change_gate_latency_ms_total"] += change.latency_ms
                self._metrics["change_gate_samples"] += 1
            self._record_telemetry_ms("perception.change_gate_latency_ms", change.latency_ms)

            if not change.should_retain:
                self._ring.note_duplicate_check(post_now, expected_generation=ring_gen)
                with self._lock:
                    self._metrics["duplicates_suppressed"] += 1
                    if self._state != PerceptionLifecycleState.OBSERVING:
                        self._state = PerceptionLifecycleState.OBSERVING
                        self._last_failure_reason = CaptureFailureReason.NONE
                self._inc_telemetry_counter("perception.duplicates_suppressed")
                return CaptureFailureReason.NONE

            jpeg_bytes = encode_jpeg(scaled_img, quality=self._jpeg_quality)
            orig_geom = acq.geometry or CaptureGeometry(
                width=acq.image_width,
                height=acq.image_height,
                original_width=acq.image_width,
                original_height=acq.image_height,
            )
            sx = float(scaled_img.width) / max(1, int(orig_geom.original_width))
            sy = float(scaled_img.height) / max(1, int(orig_geom.original_height))
            scaled_geom = CaptureGeometry(
                width=scaled_img.width,
                height=scaled_img.height,
                original_width=orig_geom.original_width,
                original_height=orig_geom.original_height,
                origin_x=orig_geom.origin_x,
                origin_y=orig_geom.origin_y,
                dpi_scale=orig_geom.dpi_scale,
                scale_factor_x=sx,
                scale_factor_y=sy,
                monitor_index=orig_geom.monitor_index,
            )
            title_src = post_surface.window_title if post_surface and post_surface.window_title else acq.window_title_raw
            meta = FrameMetadata(
                runtime_id=self._runtime_id,
                runtime_generation=self._runtime_generation,
                capture_session_id=session_id,
                capture_session_generation=ring_gen,
                capture_scope_kind=consent_snap.allowed_scope.kind,
                consent_id=consent_snap.consent_id,
                consent_generation=consent_gen,
                privacy_policy_generation=policy_gen,
                frame_seq=0,
                capture_start_monotonic=acq.capture_start_monotonic,
                capture_finish_monotonic=acq.capture_finish_monotonic,
                last_permitted_monotonic=post_now,
                last_duplicate_check_monotonic=post_now,
                window_hwnd=acq.window_hwnd or (post_surface.hwnd if post_surface else 0),
                window_pid=acq.window_pid or (post_surface.pid if post_surface else 0),
                app_name=acq.app_name or (post_surface.app_name if post_surface else ""),
                window_title_hash=hash_title_identifier(title_src),
                monitor_index=scaled_geom.monitor_index,
                geometry=scaled_geom,
                change=change,
                privacy_class=PrivacyClassification.PUBLIC,
                byte_length=len(jpeg_bytes),
                image_format="JPEG",
            )
        finally:
            if scaled_img is not raw_img:
                _close_pil(scaled_img)
            _close_pil(raw_img)

        # Final pre-push fence against concurrent consent revocation
        with self._lock:
            if (
                self._consent is None
                or self._consent.revoked
                or self._consent.consent_generation != consent_gen
                or self._capture_session_generation != session_gen
                or self._ring.generation != ring_gen
            ):
                return CaptureFailureReason.STALE_GENERATION

        pushed, bound_meta, push_reason = self._ring.push(meta, jpeg_bytes, expected_generation=ring_gen)
        if not pushed or bound_meta is None:
            return push_reason

        with self._lock:
            self._state = PerceptionLifecycleState.OBSERVING
            self._last_failure_reason = CaptureFailureReason.NONE
            self._last_failure_detail = ""
            self._last_blocked_signature = None
            self._metrics["retained_frames"] += 1
            if change.is_heartbeat and not change.meaningful_change:
                self._metrics["heartbeat_frames"] += 1
                self._inc_telemetry_counter("perception.heartbeat_frames")
            if change.meaningful_change:
                self._metrics["significant_changes"] += 1
                self._inc_telemetry_counter("perception.significant_changes")
                self._emit_event_locked(
                    SystemEventType.PERCEPTION_CHANGE_DETECTED,
                    {
                        "frame_seq": bound_meta.frame_seq,
                        "capture_session_id": bound_meta.capture_session_id,
                        "capture_session_generation": bound_meta.capture_session_generation,
                        "change": bound_meta.change.to_public_dict(),
                        "geometry": bound_meta.geometry.to_public_dict(),
                        "app_name": bound_meta.app_name,
                        "window_title_hash": bound_meta.window_title_hash,
                    },
                )
        return CaptureFailureReason.NONE

    def _handle_tick_failure(
        self,
        *,
        reason: CaptureFailureReason,
        detail: str,
        privacy_class: PrivacyClassification,
        expected_session_gen: int,
    ) -> None:
        with self._lock:
            if self._capture_session_generation != expected_session_gen:
                return
            self._last_failure_reason = reason
            self._last_failure_detail = detail[:120]

            if reason in (
                CaptureFailureReason.CONSENT_MISSING_OR_REVOKED,
                CaptureFailureReason.CONSENT_EXPIRED,
            ):
                self._revoke_locked(
                    new_state=PerceptionLifecycleState.PAUSED,
                    reason=detail,
                    failure_reason=reason,
                )
                return

            if reason in (
                CaptureFailureReason.PRIVACY_BLOCKED,
                CaptureFailureReason.SECURE_DESKTOP,
                CaptureFailureReason.SCOPE_MISMATCH,
            ):
                # Immediately purge volatile frames & bump ring generation when a sensitive surface blocks observation
                purged = self._ring.retained_count
                if purged > 0:
                    self._ring.invalidate_generation(bump_generation=True)
                    self._gate.reset()
                    self._metrics["buffer_purges"] += 1
                    self._emit_event_locked(
                        SystemEventType.PERCEPTION_BUFFER_PURGED,
                        {"purged_frames": purged, "reason": detail[:80]},
                        force=True,
                    )
                self._metrics["privacy_blocked_captures"] += 1
                self._inc_telemetry_counter("perception.privacy_blocked_captures")
                self._state = PerceptionLifecycleState.PRIVACY_BLOCKED
                sig = (self._state.value, reason.value, detail[:80])
                is_transition = (sig != self._last_blocked_signature)
                self._last_blocked_signature = sig
                self._emit_event_locked(
                    SystemEventType.PERCEPTION_PRIVACY_BLOCKED,
                    {
                        "reason": detail[:80],
                        "failure_reason": reason.value,
                        "privacy_class": privacy_class.value,
                    },
                    force=is_transition,
                    coalesce_override_sec=5.0,
                )
                return

            self._metrics["capture_unavailable_count"] += 1
            self._inc_telemetry_counter("perception.capture_unavailable_count")
            self._state = PerceptionLifecycleState.CAPTURE_UNAVAILABLE
            sig_u = (self._state.value, reason.value, detail[:80])
            is_u_trans = (sig_u != self._last_blocked_signature)
            self._last_blocked_signature = sig_u
            self._emit_event_locked(
                SystemEventType.PERCEPTION_CAPTURE_UNAVAILABLE,
                {"reason": detail[:80], "failure_reason": reason.value},
                force=is_u_trans,
                coalesce_override_sec=5.0,
            )

    def _emit_event_locked(
        self,
        event_type: SystemEventType,
        payload: Dict[str, Any],
        *,
        force: bool = False,
        coalesce_override_sec: Optional[float] = None,
    ) -> None:
        now = time.monotonic()
        topic = event_type.value
        last = self._last_event_emit_monotonic.get(topic, 0.0)
        eff_coalesce = self._event_coalesce_sec if coalesce_override_sec is None else float(coalesce_override_sec)
        if not force and (now - last) < eff_coalesce:
            return
        self._last_event_emit_monotonic[topic] = now
        bus = self._event_bus or get_event_bus()
        safe_payload = dict(payload)
        safe_payload.setdefault("runtime_id", self._runtime_id)
        safe_payload.setdefault("runtime_generation", self._runtime_generation)
        safe_payload["emitted_monotonic"] = round(now, 6)
        try:
            bus.publish(topic, safe_payload)
        except Exception:
            pass

    def _inc_telemetry_counter(self, name: str, delta: int = 1) -> None:
        try:
            tc = self._telemetry or get_telemetry_collector()
            if hasattr(tc, "increment_counter"):
                tc.increment_counter(name, delta)
        except Exception:
            pass

    def _record_telemetry_ms(self, name: str, value_ms: float) -> None:
        try:
            tc = self._telemetry or get_telemetry_collector()
            if hasattr(tc, "record_duration_ms"):
                tc.record_duration_ms(name, value_ms)
        except Exception:
            pass


# ── Process Singleton Helpers (mirrored cleanly by bootstrap/composition.py) ─

_service_lock = threading.Lock()
_service: Optional[PerceptionService] = None


def get_perception_service() -> PerceptionService:
    global _service
    with _service_lock:
        if _service is None:
            _service = PerceptionService(isolated=False)
        return _service


def set_perception_service(service: Optional[PerceptionService]) -> None:
    global _service
    with _service_lock:
        _service = service


def reset_perception_service() -> None:
    global _service
    old: Optional[PerceptionService] = None
    with _service_lock:
        old = _service
        _service = None
    if old is not None:
        try:
            old.shutdown()
        except Exception:
            pass
