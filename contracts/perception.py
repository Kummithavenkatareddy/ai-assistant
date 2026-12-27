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


# ── Phase V1 Read-Only Visual Scene Observer Contracts ────────────────────────


class VisualSceneStatus(str, Enum):
    """Explicit outcome states for one read-only Visual Scene Observer evaluation."""

    OBSERVED = "OBSERVED"
    CACHE_REUSED = "CACHE_REUSED"
    UNCERTAIN = "UNCERTAIN"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    STALE_OBSERVATION = "STALE_OBSERVATION"
    PRIVACY_BLOCKED = "PRIVACY_BLOCKED"
    MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
    SUSPENDED_FOR_HUMAN = "SUSPENDED_FOR_HUMAN"


class VisualOverlayKind(str, Enum):
    """Visible foreground overlay / modal classification independent of DOM semantics."""

    NONE = "NONE"
    COOKIE_BANNER = "COOKIE_BANNER"
    GENERIC_MODAL = "GENERIC_MODAL"
    AUTH_DIALOG = "AUTH_DIALOG"
    CAPTCHA_CHALLENGE = "CAPTCHA_CHALLENGE"
    PAYMENT_GATE = "PAYMENT_GATE"
    CONSEQUENTIAL_CONFIRM = "CONSEQUENTIAL_CONFIRM"
    ERROR_BANNER = "ERROR_BANNER"
    TASK_WIDGET = "TASK_WIDGET"
    LOADING_BACKDROP = "LOADING_BACKDROP"
    UNKNOWN_OVERLAY = "UNKNOWN_OVERLAY"


class VisualLoadingState(str, Enum):
    """Visible loading / transition state."""

    IDLE = "IDLE"
    SPINNER = "SPINNER"
    SKELETON = "SKELETON"
    PROGRESS_BAR = "PROGRESS_BAR"
    DISABLED_OVERLAY = "DISABLED_OVERLAY"
    NAVIGATING = "NAVIGATING"
    UNKNOWN = "UNKNOWN"


class VisualErrorState(str, Enum):
    """Visible error / security warning state."""

    NONE = "NONE"
    INLINE_VALIDATION = "INLINE_VALIDATION"
    PAGE_ERROR = "PAGE_ERROR"
    NETWORK_ERROR = "NETWORK_ERROR"
    ACCESS_DENIED = "ACCESS_DENIED"
    SECURITY_WARNING = "SECURITY_WARNING"
    SESSION_EXPIRED = "SESSION_EXPIRED"


class VisualAuthoritySource(str, Enum):
    """Which evidence source is judged more reliable for a scene/disagreement."""

    CONSENSUS = "CONSENSUS"
    VISUAL = "VISUAL"
    DOM_ARIA = "DOM_ARIA"
    HUMAN_REQUIRED = "HUMAN_REQUIRED"
    UNCERTAIN = "UNCERTAIN"


class BrowserExecutionMode(str, Enum):
    """Target execution routing modes evaluated in Phase V1 (read-only pilot)."""

    STRUCTURED = "structured"
    VISUAL_PRIMARY = "visual_primary"
    ADAPTIVE_HYBRID = "adaptive_hybrid"


class HumanHandoffState(str, Enum):
    """Trusted pause/resume state for sensitive human browser interactions."""

    ACTIVE_AGENT = "ACTIVE_AGENT"
    PAUSED_LOGIN = "PAUSED_LOGIN"
    PAUSED_OTP = "PAUSED_OTP"
    PAUSED_CAPTCHA = "PAUSED_CAPTCHA"
    PAUSED_SECURITY_WARNING = "PAUSED_SECURITY_WARNING"
    PAUSED_PROTECTED_SCREEN = "PAUSED_PROTECTED_SCREEN"
    PAUSED_PAYMENT = "PAUSED_PAYMENT"
    REACQUIRING = "REACQUIRING"


@dataclass(frozen=True)
class VisualTargetRegion:
    """Immutable visible control or salient region proposed by read-only VLM scene analysis."""

    label: str
    role_hint: str = ""
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0
    center_x: int = 0
    center_y: int = 0
    coordinate_space: str = "css_viewport"
    ui_state: str = "interactive"  # interactive | disabled | occluded | canvas | loading | decorative
    visible_text: str = ""
    is_in_overlay: bool = False
    is_focused: bool = False
    importance: str = "primary"  # primary | secondary | dismissal | hazard

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "label": self.label,
            "role_hint": self.role_hint,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "center_x": self.center_x,
            "center_y": self.center_y,
            "coordinate_space": self.coordinate_space,
            "ui_state": self.ui_state,
            "visible_text": self.visible_text[:80],
            "is_in_overlay": self.is_in_overlay,
            "is_focused": self.is_focused,
            "importance": self.importance,
        }


@dataclass(frozen=True)
class VisualFocusedControl:
    """Visible keyboard/cursor focus indicator summary."""

    present: bool = False
    label: str = ""
    role_hint: str = ""
    region: Optional[Tuple[int, int, int, int]] = None  # (x, y, w, h) css viewport
    evidence: str = ""

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "present": self.present,
            "label": self.label,
            "role_hint": self.role_hint,
            "region": self.region,
            "evidence": self.evidence[:120],
        }


@dataclass(frozen=True)
class VisualTransitionEvidence:
    """Deterministic evidence comparing consecutive scoped scene observations."""

    has_previous: bool = False
    frame_hash_changed: bool = False
    luma_mean_abs_diff: float = 0.0
    luma_diff_fraction: float = 0.0
    url_changed: bool = False
    document_changed: bool = False
    dom_fingerprint_changed: bool = False
    overlay_appeared: bool = False
    overlay_dismissed: bool = False
    overlay_kind_changed: bool = False
    focus_changed: bool = False
    loading_started: bool = False
    loading_settled: bool = False
    error_changed: bool = False
    vlm_invoked: bool = False
    vlm_skip_reason: str = ""
    summary: str = ""

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "has_previous": self.has_previous,
            "frame_hash_changed": self.frame_hash_changed,
            "luma_mean_abs_diff": round(self.luma_mean_abs_diff, 3),
            "luma_diff_fraction": round(self.luma_diff_fraction, 4),
            "url_changed": self.url_changed,
            "document_changed": self.document_changed,
            "dom_fingerprint_changed": self.dom_fingerprint_changed,
            "overlay_appeared": self.overlay_appeared,
            "overlay_dismissed": self.overlay_dismissed,
            "overlay_kind_changed": self.overlay_kind_changed,
            "focus_changed": self.focus_changed,
            "loading_started": self.loading_started,
            "loading_settled": self.loading_settled,
            "error_changed": self.error_changed,
            "vlm_invoked": self.vlm_invoked,
            "vlm_skip_reason": self.vlm_skip_reason,
            "summary": self.summary[:180],
        }


@dataclass(frozen=True)
class SceneDisagreement:
    """Structured record of one visual-vs-DOM/ARIA disagreement."""

    category: str
    severity: str  # info | warning | critical
    visual_claim: str
    dom_claim: str
    more_reliable_source: VisualAuthoritySource
    rationale: str = ""

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "category": self.category,
            "severity": self.severity,
            "visual_claim": self.visual_claim[:160],
            "dom_claim": self.dom_claim[:160],
            "more_reliable_source": self.more_reliable_source.value,
            "rationale": self.rationale[:180],
        }


class SceneTriageMode(str, Enum):
    """Scene observation contract mode (Phase V1.1)."""

    COMPACT_TRIAGE = "compact_triage"
    FULL_SCENE_DIAGNOSTIC = "full_scene_diagnostic"


class TriageTriState(str, Enum):
    """Explicit tri-state for compact visual triage fields (never defaults unknown to no)."""

    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"


class ObstructionKind(str, Enum):
    """Deterministic read-only DOM/geometry obstruction classification (Phase V1.1)."""

    NONE = "NONE"
    TARGET_OBSTRUCTED = "TARGET_OBSTRUCTED"
    RESULT_REGION_OBSTRUCTED = "RESULT_REGION_OBSTRUCTED"
    BENIGN_FLOATING_WIDGET = "BENIGN_FLOATING_WIDGET"
    NONBLOCKING_NOTIFICATION = "NONBLOCKING_NOTIFICATION"
    ACTIVE_TASK_PORTAL = "ACTIVE_TASK_PORTAL"
    UNCERTAIN = "UNCERTAIN"


class VerificationGoalKind(str, Enum):
    """Task-level verification objective separating visible access from extraction (Phase V1.2)."""

    VISIBLE_ACCESS = "visible_access"
    EXTRACTION_ONLY = "extraction_only"
    UI_STATE_CHECK = "ui_state_check"


class HandoffReason(str, Enum):
    """Canonical trusted human-handoff reasons (Phase V1.2)."""

    LOGIN_REQUIRED = "LOGIN_REQUIRED"
    SESSION_EXPIRED = "SESSION_EXPIRED"
    OTP_2FA = "OTP_2FA"
    CAPTCHA_HUMAN_VERIFICATION = "CAPTCHA_HUMAN_VERIFICATION"
    SECURITY_WARNING = "SECURITY_WARNING"
    CONSEQUENTIAL_APPROVAL = "CONSEQUENTIAL_APPROVAL"
    SUSPECTED_CHALLENGE_UNCERTAIN = "SUSPECTED_CHALLENGE_UNCERTAIN"


@dataclass(frozen=True)
class ChallengeCorroborationResult:
    """Result of corroborating a visual challenge report against structured/geometry evidence."""

    status: str  # CLEAR | CONFIRMED_GENUINE | SUSPECTED_UNCORROBORATED | POSSIBLE_INJECTION
    corroborating_signals: Tuple[str, ...] = ()
    reversible_pause: bool = False
    requires_human: bool = False
    reason: str = ""

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "corroborating_signals": list(self.corroborating_signals),
            "reversible_pause": self.reversible_pause,
            "requires_human": self.requires_human,
            "reason": self.reason[:180],
        }


@dataclass(frozen=True)
class CompactSceneTriage:
    """Minimal validated compact scene triage payload (Phase V1.1).

    No important_regions, no coordinates, no free-form reasoning, no next-action plan.
    """

    overlay: str = "unknown"  # none|cookie|modal|auth|captcha|security|unknown
    blocking: TriageTriState = TriageTriState.UNKNOWN
    loading: TriageTriState = TriageTriState.UNKNOWN
    error: TriageTriState = TriageTriState.UNKNOWN
    handoff: str = "unknown"  # none|auth|captcha|security|approval|unknown
    raw_valid: bool = False
    truncated: bool = False
    malformed: bool = False
    finish_reason: str = ""

    @property
    def is_clear_confirmed(self) -> bool:
        return (
            self.raw_valid
            and not self.truncated
            and not self.malformed
            and self.overlay == "none"
            and self.blocking == TriageTriState.NO
            and self.loading == TriageTriState.NO
            and self.error == TriageTriState.NO
            and self.handoff == "none"
        )

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "overlay": self.overlay,
            "blocking": self.blocking.value,
            "loading": self.loading.value,
            "error": self.error.value,
            "handoff": self.handoff,
            "raw_valid": self.raw_valid,
            "truncated": self.truncated,
            "malformed": self.malformed,
            "finish_reason": self.finish_reason,
            "is_clear_confirmed": self.is_clear_confirmed,
        }


@dataclass(frozen=True)
class DimensionAuthority:
    """Per-dimension evidence authority decision (never collapses scene into one blind label)."""

    dimension: str
    value: str
    authoritative_source: VisualAuthoritySource
    rationale: str = ""

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "dimension": self.dimension,
            "value": self.value[:100],
            "authoritative_source": self.authoritative_source.value,
            "rationale": self.rationale[:160],
        }


@dataclass(frozen=True)
class DeterministicObstructionReport:
    """Read-only DOM/geometry obstruction evidence (zero clicks, zero aria_snapshot calls)."""

    obstruction_kind: ObstructionKind = ObstructionKind.NONE
    target_obstructed: bool = False
    result_region_obstructed: bool = False
    blocking_overlay_detected: bool = False
    overlay_coverage_ratio: float = 0.0
    blocker_label: str = ""
    blocker_dismiss_hint: str = ""
    blocker_is_top_layer: bool = False
    blocker_is_fixed_or_sticky: bool = False
    blocker_pointer_events: str = ""
    hit_test_target_matched: Optional[bool] = None
    in_shadow_dom: bool = False
    in_nested_frame: bool = False
    is_task_portal: bool = False
    is_benign_floating: bool = False
    evidence_notes: Tuple[str, ...] = ()

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "obstruction_kind": self.obstruction_kind.value,
            "target_obstructed": self.target_obstructed,
            "result_region_obstructed": self.result_region_obstructed,
            "blocking_overlay_detected": self.blocking_overlay_detected,
            "overlay_coverage_ratio": round(self.overlay_coverage_ratio, 3),
            "blocker_label": self.blocker_label[:120],
            "blocker_dismiss_hint": self.blocker_dismiss_hint[:80],
            "blocker_is_top_layer": self.blocker_is_top_layer,
            "blocker_is_fixed_or_sticky": self.blocker_is_fixed_or_sticky,
            "blocker_pointer_events": self.blocker_pointer_events[:24],
            "hit_test_target_matched": self.hit_test_target_matched,
            "in_shadow_dom": self.in_shadow_dom,
            "in_nested_frame": self.in_nested_frame,
            "is_task_portal": self.is_task_portal,
            "is_benign_floating": self.is_benign_floating,
            "evidence_notes": list(self.evidence_notes),
        }


@dataclass(frozen=True)
class SceneDOMReconciliation:
    """Result of reconciling a VisualSceneObservation with available DOM/ARIA metadata."""

    dom_available: bool = False
    agreement_status: str = "DOM_UNAVAILABLE"  # AGREED | PARTIAL_DISAGREEMENT | CRITICAL_DISAGREEMENT | DOM_UNAVAILABLE | STALE_VISUAL
    disagreements: Tuple[SceneDisagreement, ...] = ()
    recommended_source: VisualAuthoritySource = VisualAuthoritySource.UNCERTAIN
    requires_human: bool = False
    summary: str = ""
    dimension_authorities: Tuple[DimensionAuthority, ...] = ()

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "dom_available": self.dom_available,
            "agreement_status": self.agreement_status,
            "disagreements": [d.to_public_dict() for d in self.disagreements],
            "recommended_source": self.recommended_source.value,
            "requires_human": self.requires_human,
            "summary": self.summary[:200],
            "dimension_authorities": [da.to_public_dict() for da in self.dimension_authorities],
        }


@dataclass(frozen=True)
class VisualSceneObservation:
    """Immutable, scoped, metadata-only read-only visual scene observation (Phase V1).

    INVARIANT: Never stores raw screenshot bytes, base64 images, credentials, or
    unredacted query strings. Raw image bytes remain strictly in volatile memory
    only during transient VLM invocation.
    """

    scene_id: str
    status: VisualSceneStatus
    # Frame identity & timestamp
    frame_id: str = ""
    frame_seq: int = 0
    frame_hash: str = ""
    capture_monotonic_ts: float = 0.0
    captured_at_epoch: float = 0.0
    # Authorized scope: window, tab, viewport identity
    window_hwnd: int = 0
    window_pid: int = 0
    browser_session_id: str = ""
    tab_id: str = ""
    page_id: str = ""
    frame_id_dom: str = "main"
    url_redacted: str = ""
    document_id: str = ""
    document_epoch: int = 0
    viewport_width: int = 0
    viewport_height: int = 0
    device_scale_factor: float = 1.0
    zoom_factor: float = 1.0
    scroll_x: float = 0.0
    scroll_y: float = 0.0
    # Safety & consent generations
    safety_generation: int = 0
    consent_generation: int = 0
    capture_session_generation: int = 0
    observer_generation: int = 0
    privacy_classification: PrivacyClassification = PrivacyClassification.UNKNOWN_FAIL_CLOSED
    consent_verified: bool = False
    # Scene interpretation (untrusted proposal, read-only)
    overlay_kind: VisualOverlayKind = VisualOverlayKind.NONE
    overlay_blocks_background: bool = False
    overlay_label: str = ""
    overlay_dismiss_hint: str = ""
    focused_control: VisualFocusedControl = field(default_factory=VisualFocusedControl)
    loading_state: VisualLoadingState = VisualLoadingState.UNKNOWN
    loading_evidence: str = ""
    error_state: VisualErrorState = VisualErrorState.NONE
    error_evidence: str = ""
    page_summary: str = ""
    important_regions: Tuple[VisualTargetRegion, ...] = ()
    transition_evidence: VisualTransitionEvidence = field(default_factory=VisualTransitionEvidence)
    reconciliation: SceneDOMReconciliation = field(default_factory=SceneDOMReconciliation)
    uncertainty_reasons: Tuple[str, ...] = ()
    # Provenance & resource metadata
    shadow_mode: bool = True
    cloud_vision_used: bool = False
    provider_used: str = ""
    model_used: str = ""
    vlm_invoked: bool = False
    inference_latency_ms: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    screenshot_bytes_len: int = 0
    dom_fingerprint: str = ""
    # Phase V1.1 scope isolation, compact triage & deterministic obstruction fields
    runtime_id: str = ""
    task_id: str = ""
    intent_revision: int = 0
    privacy_policy_generation: int = 0
    triage_mode: SceneTriageMode = SceneTriageMode.COMPACT_TRIAGE
    prompt_kind: str = "compact_triage"
    finish_reason: str = ""
    truncated: bool = False
    malformed: bool = False
    triage: Optional[CompactSceneTriage] = None
    obstruction: Optional[DeterministicObstructionReport] = None

    def to_public_dict(self) -> Dict[str, Any]:
        """Serialize sanitized metadata only (never raw screenshot bytes or secrets)."""
        return {
            "scene_id": self.scene_id,
            "status": self.status.value,
            "frame_id": self.frame_id,
            "frame_seq": self.frame_seq,
            "frame_hash": self.frame_hash,
            "capture_monotonic_ts": round(self.capture_monotonic_ts, 6),
            "captured_at_epoch": round(self.captured_at_epoch, 3),
            "window_hwnd": self.window_hwnd,
            "window_pid": self.window_pid,
            "browser_session_id": self.browser_session_id,
            "tab_id": self.tab_id,
            "page_id": self.page_id,
            "frame_id_dom": self.frame_id_dom,
            "url_redacted": self.url_redacted,
            "document_id": self.document_id,
            "document_epoch": self.document_epoch,
            "viewport_width": self.viewport_width,
            "viewport_height": self.viewport_height,
            "device_scale_factor": round(self.device_scale_factor, 3),
            "zoom_factor": round(self.zoom_factor, 3),
            "scroll_x": round(self.scroll_x, 1),
            "scroll_y": round(self.scroll_y, 1),
            "safety_generation": self.safety_generation,
            "consent_generation": self.consent_generation,
            "capture_session_generation": self.capture_session_generation,
            "observer_generation": self.observer_generation,
            "privacy_classification": self.privacy_classification.value,
            "consent_verified": self.consent_verified,
            "overlay_kind": self.overlay_kind.value,
            "overlay_blocks_background": self.overlay_blocks_background,
            "overlay_label": self.overlay_label[:120],
            "overlay_dismiss_hint": self.overlay_dismiss_hint[:80],
            "focused_control": self.focused_control.to_public_dict(),
            "loading_state": self.loading_state.value,
            "loading_evidence": self.loading_evidence[:120],
            "error_state": self.error_state.value,
            "error_evidence": self.error_evidence[:120],
            "page_summary": self.page_summary[:200],
            "important_regions": [r.to_public_dict() for r in self.important_regions],
            "transition_evidence": self.transition_evidence.to_public_dict(),
            "reconciliation": self.reconciliation.to_public_dict(),
            "uncertainty_reasons": list(self.uncertainty_reasons),
            "shadow_mode": self.shadow_mode,
            "cloud_vision_used": self.cloud_vision_used,
            "provider_used": self.provider_used,
            "model_used": self.model_used,
            "vlm_invoked": self.vlm_invoked,
            "inference_latency_ms": round(self.inference_latency_ms, 2),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "screenshot_bytes_len": self.screenshot_bytes_len,
            "dom_fingerprint": self.dom_fingerprint,
            "runtime_id": self.runtime_id,
            "task_id": self.task_id,
            "intent_revision": self.intent_revision,
            "privacy_policy_generation": self.privacy_policy_generation,
            "triage_mode": self.triage_mode.value,
            "prompt_kind": self.prompt_kind,
            "finish_reason": self.finish_reason,
            "truncated": self.truncated,
            "malformed": self.malformed,
            "triage": self.triage.to_public_dict() if self.triage is not None else None,
            "obstruction": self.obstruction.to_public_dict() if self.obstruction is not None else None,
        }


@dataclass(frozen=True)
class VisualSceneShadowConfig:
    """Configuration lock enforcing read-only shadow pilot invariants."""

    shadow_mode: bool = True
    allow_cloud_vision: bool = False
    allow_action_dispatch: bool = False
    luma_change_threshold: float = 1.5
    max_frame_age_sec: float = 5.0
    max_regions: int = 12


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
    "VisualSceneStatus",
    "VisualOverlayKind",
    "VisualLoadingState",
    "VisualErrorState",
    "VisualAuthoritySource",
    "BrowserExecutionMode",
    "HumanHandoffState",
    "SceneTriageMode",
    "TriageTriState",
    "ObstructionKind",
    "VerificationGoalKind",
    "HandoffReason",
    "ChallengeCorroborationResult",
    "CompactSceneTriage",
    "DimensionAuthority",
    "DeterministicObstructionReport",
    "VisualTargetRegion",
    "VisualFocusedControl",
    "VisualTransitionEvidence",
    "SceneDisagreement",
    "SceneDOMReconciliation",
    "VisualSceneObservation",
    "VisualSceneShadowConfig",
    "hash_title_identifier",
    "redact_title_summary",
]
