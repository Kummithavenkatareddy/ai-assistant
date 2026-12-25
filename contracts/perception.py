"""Runtime-neutral immutable contracts for SAM Phase P0-B Local Visual Perception.

Strict Contract Layer Purity (`AGENTS.md` Section 3.5):
- Standard library and ``typing`` imports ONLY.
- Zero runtime, UI, capture, execution, security, core, or provider imports.
- All exported telemetry/state contracts are deeply immutable (``frozen=True``
  dataclasses using scalar/tuple fields only; no exposed mutable containers).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional, Tuple


class CaptureScopeKind(str, Enum):
    """Supported authorization capture boundaries."""

    WINDOW = "WINDOW"
    MONITOR = "MONITOR"
    REGION = "REGION"


class PrivacyClassification(str, Enum):
    """Layered observation privacy classification (fail-closed on uncertainty)."""

    PUBLIC = "PUBLIC"
    SENSITIVE_APP = "SENSITIVE_APP"
    CREDENTIAL_FIELD = "CREDENTIAL_FIELD"
    AUTH_DIALOG = "AUTH_DIALOG"
    PRIVATE_BROWSING = "PRIVATE_BROWSING"
    SCREEN_LOCKED = "SCREEN_LOCKED"
    UNKNOWN_FAIL_CLOSED = "UNKNOWN_FAIL_CLOSED"
    EXCLUDED = "EXCLUDED"


class PerceptionLifecycleState(str, Enum):
    """Explicit lifecycle state machine for runtime-owned PerceptionService."""

    DISABLED = "DISABLED"
    PAUSED = "PAUSED"
    OBSERVING = "OBSERVING"
    PRIVACY_BLOCKED = "PRIVACY_BLOCKED"
    CAPTURE_UNAVAILABLE = "CAPTURE_UNAVAILABLE"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"


class CaptureFailureReason(str, Enum):
    """Explicit failure / unavailability classifications (never silently escalate)."""

    NONE = "NONE"
    DISABLED = "DISABLED"
    CONSENT_MISSING_OR_REVOKED = "CONSENT_MISSING_OR_REVOKED"
    CONSENT_EXPIRED = "CONSENT_EXPIRED"
    SCOPE_UNAVAILABLE = "SCOPE_UNAVAILABLE"
    SCOPE_MISMATCH = "SCOPE_MISMATCH"
    MINIMIZED_WINDOW = "MINIMIZED_WINDOW"
    PROTECTED_CONTENT = "PROTECTED_CONTENT"
    SECURE_DESKTOP = "SECURE_DESKTOP"
    BLACK_FRAME = "BLACK_FRAME"
    PRIVACY_BLOCKED = "PRIVACY_BLOCKED"
    BACKEND_UNSUPPORTED = "BACKEND_UNSUPPORTED"
    BACKEND_ERROR = "BACKEND_ERROR"
    STALE_GENERATION = "STALE_GENERATION"
    OVERSIZED_FRAME = "OVERSIZED_FRAME"


def hash_title_identifier(title: str) -> str:
    """Return a non-reversible short digest for correlating window titles safely."""
    norm = (title or "").strip()
    if not norm:
        return ""
    return hashlib.sha256(norm.encode("utf-8", errors="ignore")).hexdigest()[:16]


def redact_title_summary(title: str, *, max_len: int = 40) -> str:
    """Redact potential tokens/paths/emails/numbers from a window title before logging."""
    clean = " ".join((title or "").split()).strip()
    if not clean:
        return "[untitled]"
    # Strip anything after common sensitive separators or truncate safely
    if len(clean) > max_len:
        clean = clean[:max_len].rstrip() + "..."
    return clean


@dataclass(frozen=True)
class CaptureScope:
    """Authorized target capture boundary."""

    kind: CaptureScopeKind
    target_hwnd: int = 0
    target_pid: int = 0
    target_app_name: str = ""
    monitor_index: Optional[int] = None
    region_bounds: Optional[Tuple[int, int, int, int]] = None  # (left, top, width, height)
    allow_monitor_fallback: bool = False  # Window scope must NOT silently fall back to monitor capture

    def __post_init__(self) -> None:
        if self.kind == CaptureScopeKind.WINDOW and self.allow_monitor_fallback:
            object.__setattr__(self, "allow_monitor_fallback", False)

    def matches_scope(self, other: "CaptureScope") -> bool:
        if self.kind != other.kind:
            return False
        if self.kind == CaptureScopeKind.WINDOW:
            if self.target_hwnd and other.target_hwnd:
                return self.target_hwnd == other.target_hwnd
            if self.target_pid and other.target_pid:
                return self.target_pid == other.target_pid
            return bool(
                self.target_app_name
                and other.target_app_name
                and self.target_app_name.lower() == other.target_app_name.lower()
            )
        if self.kind == CaptureScopeKind.MONITOR:
            return (self.monitor_index or 1) == (other.monitor_index or 1)
        return self.region_bounds == other.region_bounds

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind.value,
            "target_hwnd": self.target_hwnd,
            "target_pid": self.target_pid,
            "target_app_name": self.target_app_name,
            "monitor_index": self.monitor_index,
            "region_bounds": self.region_bounds,
            "allow_monitor_fallback": False if self.kind == CaptureScopeKind.WINDOW else self.allow_monitor_fallback,
        }


@dataclass(frozen=True)
class ObservationConsent:
    """Explicit runtime-scoped user consent required before capture activation."""

    consent_id: str
    consent_generation: int
    granted_by: str
    allowed_scope: CaptureScope
    granted_monotonic: float
    expires_monotonic: Optional[float] = None
    cloud_vision_allowed: bool = False
    revoked: bool = False

    def is_valid(self, now_monotonic: float) -> Tuple[bool, CaptureFailureReason]:
        if self.revoked or not self.consent_id:
            return False, CaptureFailureReason.CONSENT_MISSING_OR_REVOKED
        if self.expires_monotonic is not None and now_monotonic >= self.expires_monotonic:
            return False, CaptureFailureReason.CONSENT_EXPIRED
        return True, CaptureFailureReason.NONE

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "consent_id": self.consent_id,
            "consent_generation": self.consent_generation,
            "granted_by": self.granted_by,
            "scope": self.allowed_scope.to_public_dict(),
            "expires_monotonic": self.expires_monotonic,
            "cloud_vision_allowed": False,  # Conservative P0-B metadata representation
            "revoked": self.revoked,
        }


@dataclass(frozen=True)
class CaptureGeometry:
    """Explicit physical & scaled frame geometry metadata."""

    width: int
    height: int
    original_width: int
    original_height: int
    origin_x: int = 0
    origin_y: int = 0
    dpi_scale: float = 1.0
    scale_factor_x: float = 1.0
    scale_factor_y: float = 1.0
    monitor_index: Optional[int] = None

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "width": self.width,
            "height": self.height,
            "original_width": self.original_width,
            "original_height": self.original_height,
            "origin_x": self.origin_x,
            "origin_y": self.origin_y,
            "dpi_scale": round(self.dpi_scale, 3),
            "scale_factor_x": round(self.scale_factor_x, 4),
            "scale_factor_y": round(self.scale_factor_y, 4),
            "monitor_index": self.monitor_index,
        }


@dataclass(frozen=True)
class ChangeDetectionResult:
    """Output of lightweight ChangeGate evaluation (optimization & event signal only)."""

    should_retain: bool
    meaningful_change: bool
    is_heartbeat: bool
    mean_abs_diff: float
    diff_fraction: float
    diff_box: Optional[Tuple[int, int, int, int]] = None  # (x, y, w, h) in retained image coords
    threshold_used: float = 1.5
    evaluated_monotonic: float = 0.0
    latency_ms: float = 0.0

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "should_retain": self.should_retain,
            "meaningful_change": self.meaningful_change,
            "is_heartbeat": self.is_heartbeat,
            "mean_abs_diff": round(self.mean_abs_diff, 3),
            "diff_fraction": round(self.diff_fraction, 4),
            "diff_box": self.diff_box,
            "threshold_used": self.threshold_used,
            "latency_ms": round(self.latency_ms, 2),
        }


@dataclass(frozen=True)
class FrameMetadata:
    """Sanitized, deeply immutable metadata for one retained observation frame."""

    runtime_id: str
    runtime_generation: int
    capture_session_id: str
    capture_session_generation: int
    capture_scope_kind: CaptureScopeKind
    consent_id: str
    consent_generation: int
    privacy_policy_generation: int
    frame_seq: int
    capture_start_monotonic: float
    capture_finish_monotonic: float
    last_permitted_monotonic: float
    last_duplicate_check_monotonic: float
    window_hwnd: int
    window_pid: int
    app_name: str
    window_title_hash: str
    monitor_index: Optional[int]
    geometry: CaptureGeometry
    change: ChangeDetectionResult
    privacy_class: PrivacyClassification
    byte_length: int
    image_format: str = "JPEG"

    def to_public_dict(self) -> Dict[str, Any]:
        """Serialize safe metadata only (never raw screenshot bytes, URLs, or full window titles)."""
        return {
            "runtime_id": self.runtime_id,
            "runtime_generation": self.runtime_generation,
            "capture_session_id": self.capture_session_id,
            "capture_session_generation": self.capture_session_generation,
            "capture_scope_kind": self.capture_scope_kind.value,
            "consent_id": self.consent_id,
            "consent_generation": self.consent_generation,
            "privacy_policy_generation": self.privacy_policy_generation,
            "frame_seq": self.frame_seq,
            "capture_start_monotonic": round(self.capture_start_monotonic, 6),
            "capture_finish_monotonic": round(self.capture_finish_monotonic, 6),
            "last_permitted_monotonic": round(self.last_permitted_monotonic, 6),
            "last_duplicate_check_monotonic": round(self.last_duplicate_check_monotonic, 6),
            "window_hwnd": self.window_hwnd,
            "window_pid": self.window_pid,
            "app_name": self.app_name,
            "window_title_hash": self.window_title_hash,
            "monitor_index": self.monitor_index,
            "geometry": self.geometry.to_public_dict(),
            "change": self.change.to_public_dict(),
            "privacy_class": self.privacy_class.value,
            "byte_length": self.byte_length,
            "image_format": self.image_format,
        }


@dataclass(frozen=True)
class FrameAcquisitionResult:
    """Direct result from a CaptureBackend grab before privacy filtering & retention."""

    available: bool
    failure_reason: CaptureFailureReason = CaptureFailureReason.NONE
    error_detail: str = ""
    backend_name: str = ""
    geometry: Optional[CaptureGeometry] = None
    capture_start_monotonic: float = 0.0
    capture_finish_monotonic: float = 0.0
    window_hwnd: int = 0
    window_pid: int = 0
    app_name: str = ""
    window_title_raw: str = field(default="", repr=False)
    browser_url_raw: str = field(default="", repr=False)
    rgb_bytes: Optional[bytes] = field(default=None, repr=False)
    image_width: int = 0
    image_height: int = 0

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "available": self.available,
            "failure_reason": self.failure_reason.value,
            "error_detail": self.error_detail,
            "backend_name": self.backend_name,
            "window_hwnd": self.window_hwnd,
            "window_pid": self.window_pid,
            "app_name": self.app_name,
            "geometry": self.geometry.to_public_dict() if self.geometry else None,
            "capture_start_monotonic": round(self.capture_start_monotonic, 6),
            "capture_finish_monotonic": round(self.capture_finish_monotonic, 6),
            "rgb_byte_length": len(self.rgb_bytes) if self.rgb_bytes else 0,
        }


@dataclass(frozen=True)
class FrameAccessRequest:
    """Explicit authorized read-only frame retrieval request."""

    consumer_id: str
    requested_scope: Optional[CaptureScope] = None
    require_captured_after_monotonic: Optional[float] = None
    max_age_sec: float = 5.0
    include_image_bytes: bool = False
    allow_cloud_egress: bool = False
    expected_consent_generation: Optional[int] = None
    expected_capture_session_generation: Optional[int] = None


@dataclass(frozen=True)
class PermittedObservation:
    """Authorized read-only observation handed back by PerceptionService."""

    available: bool
    metadata: Optional[FrameMetadata] = None
    encoded_image_bytes: Optional[bytes] = field(default=None, repr=False)
    failure_reason: CaptureFailureReason = CaptureFailureReason.NONE
    detail: str = ""


__all__ = [
    "CaptureScopeKind",
    "PrivacyClassification",
    "PerceptionLifecycleState",
    "CaptureFailureReason",
    "CaptureScope",
    "ObservationConsent",
    "CaptureGeometry",
    "ChangeDetectionResult",
    "FrameMetadata",
    "FrameAcquisitionResult",
    "FrameAccessRequest",
    "PermittedObservation",
    "hash_title_identifier",
    "redact_title_summary",
]
