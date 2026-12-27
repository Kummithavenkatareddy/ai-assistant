"""Runtime-neutral contracts for SAM Phase V3-A Floating Desktop Dock.

Pure stdlib + typing ONLY (zero imports from execution, security, core, agents,
orchestration, providers, server, capabilities, or UI toolkits).

Responsibilities:
- 16-state authoritative `DockState` enum mapped from existing SAM runtime events.
- `DockPreferences` (window position/monitor/display prefs ONLY — never task state).
- `DockStatusSnapshot` sanitized user-facing projection (zero secrets/prompts/credentials).
- Multi-monitor, negative-coordinate, DPI-aware work-area clamping & recovery math.
- Minimal `AnnotationRegionBoundary` stub for later Phase V3-B highlights/annotations.
"""

from __future__ import annotations

import re
import threading
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Sequence, Tuple

_SECRET_TEXT_RE = re.compile(
    r"(?i)(?:password|passwd|passcode|otp|pin|cvv|cvc|secret|api[_\s-]?key|bearer\s+\S+|"
    r"access[_\s-]?token|session[_\s-]?id|credit[_\s-]?card|private[_\s-]?key)"
)


class DockState(str, Enum):
    """All 16 authoritative Phase V3-A floating dock UI states."""

    IDLE = "IDLE"
    LISTENING = "LISTENING"
    TRANSCRIBING = "TRANSCRIBING"
    THINKING = "THINKING"
    PLANNING = "PLANNING"
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    SPEAKING = "SPEAKING"
    WAITING_FOR_USER = "WAITING_FOR_USER"
    OBSERVATION_PAUSED = "OBSERVATION_PAUSED"
    REACQUIRING = "REACQUIRING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    EMERGENCY_STOPPED = "EMERGENCY_STOPPED"
    DISCONNECTED = "DISCONNECTED"


DOCK_STATE_LABELS: Dict[DockState, str] = {
    DockState.IDLE: "Ready",
    DockState.LISTENING: "Listening",
    DockState.TRANSCRIBING: "Transcribing",
    DockState.THINKING: "Thinking",
    DockState.PLANNING: "Planning",
    DockState.EXECUTING: "Working",
    DockState.VERIFYING: "Verifying",
    DockState.SPEAKING: "Speaking",
    DockState.WAITING_FOR_USER: "Waiting for you",
    DockState.OBSERVATION_PAUSED: "Observation paused",
    DockState.REACQUIRING: "Reacquiring",
    DockState.COMPLETED: "Task completed",
    DockState.FAILED: "Task failed",
    DockState.CANCELLED: "Cancelled",
    DockState.EMERGENCY_STOPPED: "Emergency stopped",
    DockState.DISCONNECTED: "Disconnected",
}


DOCK_STATE_COLORS: Dict[DockState, str] = {
    DockState.IDLE: "#2563EB",
    DockState.LISTENING: "#38BDF8",
    DockState.TRANSCRIBING: "#60A5FA",
    DockState.THINKING: "#A78BFA",
    DockState.PLANNING: "#818CF8",
    DockState.EXECUTING: "#34D399",
    DockState.VERIFYING: "#2DD4BF",
    DockState.SPEAKING: "#38BDF8",
    DockState.WAITING_FOR_USER: "#FBBF24",
    DockState.OBSERVATION_PAUSED: "#F59E0B",
    DockState.REACQUIRING: "#FCD34D",
    DockState.COMPLETED: "#22C55E",
    DockState.FAILED: "#F87171",
    DockState.CANCELLED: "#94A3B8",
    DockState.EMERGENCY_STOPPED: "#EF4444",
    DockState.DISCONNECTED: "#64748B",
}


@dataclass(frozen=True)
class MonitorWorkArea:
    """Usable desktop work area (excluding taskbar) in virtual screen coordinates."""

    name: str
    left: int
    top: int
    right: int
    bottom: int
    dpi_scale: float = 1.0
    is_primary: bool = False

    @property
    def width(self) -> int:
        return max(0, int(self.right) - int(self.left))

    @property
    def height(self) -> int:
        return max(0, int(self.bottom) - int(self.top))

    def contains_rect(self, x: int, y: int, w: int, h: int) -> bool:
        return (
            x >= self.left
            and y >= self.top
            and (x + w) <= self.right
            and (y + h) <= self.bottom
        )

    def intersection_area(self, x: int, y: int, w: int, h: int) -> int:
        ix0 = max(self.left, x)
        iy0 = max(self.top, y)
        ix1 = min(self.right, x + w)
        iy1 = min(self.bottom, y + h)
        if ix1 <= ix0 or iy1 <= iy0:
            return 0
        return (ix1 - ix0) * (iy1 - iy0)


@dataclass
class DockPreferences:
    """Persisted dock & opt-in startup UI preferences ONLY (zero task/permission state)."""

    x: Optional[int] = None
    y: Optional[int] = None
    monitor_name: str = ""
    show_status_card: bool = True
    show_virtual_cursor: bool = True
    show_target_highlights: bool = True
    show_contextual_feedback: bool = True
    dashboard_url: str = "http://127.0.0.1:5173"
    # Phase V3-C opt-in startup preferences (never auto-enable mic or observation!)
    launch_at_login: bool = False
    show_dock_on_startup: bool = True
    restore_dock_position: bool = True
    open_dashboard_on_demand: bool = True
    auto_start_mic: bool = False
    auto_start_observation: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "x": int(self.x) if self.x is not None else None,
            "y": int(self.y) if self.y is not None else None,
            "monitor_name": str(self.monitor_name or "")[:120],
            "show_status_card": bool(self.show_status_card),
            "show_virtual_cursor": bool(self.show_virtual_cursor),
            "show_target_highlights": bool(self.show_target_highlights),
            "show_contextual_feedback": bool(self.show_contextual_feedback),
            "dashboard_url": str(self.dashboard_url or "http://127.0.0.1:5173")[:240],
            "launch_at_login": bool(self.launch_at_login),
            "show_dock_on_startup": bool(self.show_dock_on_startup),
            "restore_dock_position": bool(self.restore_dock_position),
            "open_dashboard_on_demand": bool(self.open_dashboard_on_demand),
            "auto_start_mic": bool(self.auto_start_mic),
            "auto_start_observation": bool(self.auto_start_observation),
        }

    @classmethod
    def from_dict(cls, raw: Optional[Dict[str, Any]]) -> "DockPreferences":
        d = dict(raw or {})
        rx = d.get("x")
        ry = d.get("y")
        px = int(rx) if isinstance(rx, (int, float)) and not isinstance(rx, bool) else None
        py = int(ry) if isinstance(ry, (int, float)) and not isinstance(ry, bool) else None
        dash = str(d.get("dashboard_url") or "http://127.0.0.1:5173").strip()
        if not (dash.startswith("http://127.0.0.1") or dash.startswith("http://localhost")):
            dash = "http://127.0.0.1:5173"
        return cls(
            x=px,
            y=py,
            monitor_name=str(d.get("monitor_name") or "")[:120],
            show_status_card=bool(d.get("show_status_card", True)),
            show_virtual_cursor=bool(d.get("show_virtual_cursor", True)),
            show_target_highlights=bool(d.get("show_target_highlights", True)),
            show_contextual_feedback=bool(d.get("show_contextual_feedback", True)),
            dashboard_url=dash[:240],
            launch_at_login=bool(d.get("launch_at_login", False)),
            show_dock_on_startup=bool(d.get("show_dock_on_startup", True)),
            restore_dock_position=bool(d.get("restore_dock_position", True)),
            open_dashboard_on_demand=bool(d.get("open_dashboard_on_demand", True)),
            auto_start_mic=bool(d.get("auto_start_mic", False)),
            auto_start_observation=bool(d.get("auto_start_observation", False)),
        )


class PendingRequestCategory(str, Enum):
    """Unified read-only pending-request categories for the Dock Permission Centre."""

    PERMISSION_REQUEST = "permission_request"
    ACTION_APPROVAL = "action_approval"
    HUMAN_INTERVENTION = "human_intervention"
    CLARIFICATION = "clarification"


@dataclass(frozen=True)
class DockPendingRequestItem:
    """Sanitized read-only projection of one unresolved request from an authoritative store.

    Never acts as an authorization authority or approval database.
    """

    request_id: str
    request_type: PendingRequestCategory
    source_store: str  # approval_manager | pending_interaction_manager | confirmation_manager
    task_id: str = ""
    session_id: str = ""
    task_label: str = ""
    description: str = ""
    capability_or_action: str = ""
    target_resource: str = ""
    permission_scope: str = ""
    risk_level: str = ""
    resolution_options: Tuple[str, ...] = ()
    created_at: float = 0.0
    expires_at: Optional[float] = None
    status: str = "PENDING"
    state_revision: int = 1
    safety_generation: int = 0
    observation_suspended: bool = False
    unavailable_reason: str = ""
    candidates: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["request_type"] = self.request_type.value
        d["resolution_options"] = list(self.resolution_options)
        d["candidates"] = list(self.candidates)
        return d


def build_safe_pending_request_item(
    *,
    request_id: str,
    request_type: PendingRequestCategory,
    source_store: str,
    task_id: str = "",
    session_id: str = "",
    task_label: str = "",
    description: str = "",
    capability_or_action: str = "",
    target_resource: str = "",
    permission_scope: str = "",
    risk_level: str = "",
    resolution_options: Sequence[str] = (),
    created_at: float = 0.0,
    expires_at: Optional[float] = None,
    status: str = "PENDING",
    state_revision: int = 1,
    safety_generation: int = 0,
    observation_suspended: bool = False,
    unavailable_reason: str = "",
    candidates: Sequence[str] = (),
) -> DockPendingRequestItem:
    """Build a sanitized pending-request card item stripping credentials/tokens/raw secrets."""
    return DockPendingRequestItem(
        request_id=str(request_id or "").strip(),
        request_type=request_type,
        source_store=str(source_store or "").strip(),
        task_id=str(task_id or "").strip(),
        session_id=str(session_id or "").strip(),
        task_label=sanitize_dock_status_text(task_label or "Pending task", max_len=60),
        description=sanitize_dock_status_text(description or "", max_len=140),
        capability_or_action=sanitize_dock_status_text(capability_or_action or "", max_len=60),
        target_resource=sanitize_dock_status_text(target_resource or "", max_len=80),
        permission_scope=sanitize_dock_status_text(permission_scope or "", max_len=80),
        risk_level=str(risk_level or "")[:40],
        resolution_options=tuple(str(o) for o in resolution_options if str(o).strip() and "approve all" not in str(o).lower()),
        created_at=float(created_at or 0.0),
        expires_at=float(expires_at) if expires_at is not None else None,
        status=str(status or "PENDING").upper(),
        state_revision=int(state_revision or 1),
        safety_generation=int(safety_generation or 0),
        observation_suspended=bool(observation_suspended),
        unavailable_reason=str(unavailable_reason or "")[:80],
        candidates=tuple(sanitize_dock_status_text(c, max_len=60) for c in candidates if str(c).strip())[:8],
    )


def merge_pending_request_snapshots(
    existing: Sequence[Dict[str, Any]],
    incoming: Sequence[Dict[str, Any]],
    *,
    resolved_ids: Optional[Sequence[str]] = None,
) -> List[Dict[str, Any]]:
    """Ignore out-of-order stale revisions and never resurrect already-resolved request IDs."""
    dead = set(str(x) for x in (resolved_ids or ()))
    rev_map: Dict[str, int] = {
        str(it.get("request_id") or ""): int(it.get("state_revision") or 0)
        for it in existing
        if isinstance(it, dict) and it.get("request_id")
    }
    out: List[Dict[str, Any]] = []
    for it in incoming:
        if not isinstance(it, dict):
            continue
        rid = str(it.get("request_id") or "").strip()
        if not rid or rid in dead:
            continue
        inc_rev = int(it.get("state_revision") or 0)
        if rid in rev_map and inc_rev < rev_map[rid]:
            continue
        if str(it.get("status") or "PENDING").upper() not in ("PENDING", "WAITING_FOR_USER"):
            continue
        out.append(dict(it))
    return out


@dataclass(frozen=True)
class DockStatusSnapshot:
    """Sanitized authoritative dock view projected from backend events."""

    state: DockState
    label: str
    detail: str = ""
    active_task_id: str = ""
    active_task_goal: str = ""
    pending_interaction_id: str = ""
    pending_interaction_type: str = ""
    pending_count: int = 0
    pending_requests: Tuple[Dict[str, Any], ...] = ()
    mic_status: str = "OFF"
    mic_capturing: bool = False
    mic_rms: float = 0.0
    voice_state: str = "IDLE"
    observation_paused: bool = False
    emergency_stopped: bool = False
    connected: bool = False
    event_seq: int = 0
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["state"] = self.state.value
        d["pending_requests"] = list(self.pending_requests)
        return d


class AnnotationKind(str, Enum):
    """Supported passive Phase V3-B annotation primitives (zero execution authority)."""

    TARGET_OUTLINE = "target_outline"
    REGION_HIGHLIGHT = "region_highlight"
    CLICK_INDICATOR = "click_indicator"
    CONTEXT_CARD = "context_card"
    CONNECTOR_ARROW = "connector_arrow"


@dataclass(frozen=True)
class AnnotationRegionBoundary:
    """Passive, click-through, capture-excluded overlay annotation with strict provenance (Phase V3-B)."""

    region_id: str
    x: int
    y: int
    width: int
    height: int
    kind: AnnotationKind = AnnotationKind.TARGET_OUTLINE
    label: str = ""
    accent_hex: str = "#38BDF8"
    click_through: bool = True
    exclude_from_capture: bool = True
    # Provenance & freshness fields
    task_id: str = ""
    session_id: str = ""
    window_hwnd: int = 0
    observation_id: str = ""
    coord_space: str = "screen_physical"
    safety_generation: int = 0
    created_monotonic: float = field(default_factory=time.monotonic)
    expires_monotonic: float = 0.0
    purpose: str = "activity_feedback"
    # Optional connector arrow endpoints
    arrow_from_xy: Optional[Tuple[int, int]] = None
    arrow_to_xy: Optional[Tuple[int, int]] = None


def is_annotation_fresh(
    item: AnnotationRegionBoundary,
    *,
    now_monotonic: Optional[float] = None,
    active_task_id: str = "",
    active_session_id: str = "",
    active_hwnd: int = 0,
    active_safety_gen: Optional[int] = None,
    active_observation_id: str = "",
) -> Tuple[bool, str]:
    """Fail-closed freshness & provenance check; rejects stale/mismatched annotations."""
    now = time.monotonic() if now_monotonic is None else float(now_monotonic)
    if item.width <= 0 or item.height <= 0:
        return False, "invalid_dimensions"
    if item.expires_monotonic > 0.0 and now >= item.expires_monotonic:
        return False, "expired"
    if active_task_id and item.task_id and item.task_id != active_task_id:
        return False, "task_mismatch"
    if active_session_id and item.session_id and item.session_id != active_session_id:
        return False, "session_mismatch"
    if active_hwnd and item.window_hwnd and item.window_hwnd != active_hwnd:
        return False, "window_changed"
    if active_safety_gen is not None and item.safety_generation and item.safety_generation != active_safety_gen:
        return False, "safety_generation_changed"
    if active_observation_id and item.observation_id and item.observation_id != active_observation_id:
        return False, "observation_replaced"
    return True, "fresh"


class CoordinateSpace(str, Enum):
    """Explicit coordinate spaces for Phase V3-C ambiguity-free overlay alignment."""

    DOCUMENT_CSS = "document_css"      # Page coordinates (requires scroll subtraction to reach viewport)
    VIEWPORT_CSS = "viewport_css"      # getBoundingClientRect() / Playwright bounding_box() (NO scroll subtraction!)
    SCREEN_PHYSICAL = "screen_physical"  # Physical Windows desktop pixels (no DPR/zoom multiplication)
    QT_LOGICAL = "qt_logical"          # Qt device-independent logical pixels (multiply by DPI once for physical)


def map_viewport_box_to_screen(
    box: Tuple[float, float, float, float],
    *,
    window_rect: Tuple[int, int, int, int],
    chrome_top_offset_px: int = 0,
    dpi_scale: float = 1.0,
    zoom_factor: float = 1.0,
    scroll_x: float = 0.0,
    scroll_y: float = 0.0,
    source_space: CoordinateSpace = CoordinateSpace.VIEWPORT_CSS,
    host_client_origin_xy: Optional[Tuple[int, int]] = None,
) -> Optional[Tuple[int, int, int, int]]:
    """Transform a bounding box `(x, y, w, h)` unambiguously to physical screen pixels `(sx, sy, sw, sh)`.

    Phase V3-C rules (zero double-scaling, zero accidental scroll subtraction):
    - `VIEWPORT_CSS` (default, matches `Element.getBoundingClientRect()` & Playwright `bounding_box()`):
      NEVER subtracts `scroll_x` / `scroll_y`.
    - `DOCUMENT_CSS`: subtracts `scroll_x` / `scroll_y` once before scaling.
    - `SCREEN_PHYSICAL`: returns rounded physical pixels directly (ignores DPR/zoom/scroll).
    - `QT_LOGICAL`: scales by `dpi_scale` once (ignores zoom/scroll).
    - When `host_client_origin_xy` (e.g., Win32 `ClientToScreen(hwnd, (0, 0))`) is provided,
      uses the measured client origin instead of assumed `window_rect + chrome_top_offset_px`.
    """
    import math as _m
    bx, by, bw, bh = box
    if not all(_m.isfinite(float(v)) for v in (bx, by, bw, bh)):
        return None
    if bw <= 0 or bh <= 0:
        return None

    if source_space == CoordinateSpace.SCREEN_PHYSICAL:
        return (int(round(bx)), int(round(by)), max(1, int(round(bw))), max(1, int(round(bh))))

    if dpi_scale <= 0 or not _m.isfinite(float(dpi_scale)):
        return None
    if source_space == CoordinateSpace.QT_LOGICAL:
        ds = float(dpi_scale)
        return (int(round(bx * ds)), int(round(by * ds)), max(1, int(round(bw * ds))), max(1, int(round(bh * ds))))

    if zoom_factor <= 0 or not _m.isfinite(float(zoom_factor)):
        return None
    wl, wt, wr, wb = window_rect
    if wr <= wl or wb <= wt:
        return None

    if source_space == CoordinateSpace.DOCUMENT_CSS:
        vx = float(bx) - float(scroll_x)
        vy = float(by) - float(scroll_y)
    else:
        # VIEWPORT_CSS: already relative to visible viewport! Never subtract scroll offsets.
        vx = float(bx)
        vy = float(by)

    scale = float(dpi_scale) * float(zoom_factor)
    if host_client_origin_xy is not None:
        ox, oy = int(host_client_origin_xy[0]), int(host_client_origin_xy[1])
    else:
        ox = int(wl)
        oy = int(wt) + int(chrome_top_offset_px)

    sx = int(round(ox + vx * scale))
    sy = int(round(oy + vy * scale))
    sw = max(1, int(round(float(bw) * scale)))
    sh = max(1, int(round(float(bh) * scale)))
    return (sx, sy, sw, sh)


def physical_box_to_qt_logical(
    box: Tuple[int, int, int, int],
    *,
    dpi_scale: float = 1.0,
) -> Tuple[int, int, int, int]:
    """Convert physical Windows desktop pixels to Qt logical pixels (divide by DPR once)."""
    ds = float(dpi_scale) if dpi_scale and dpi_scale > 0 else 1.0
    x, y, w, h = box
    return (
        int(round(x / ds)),
        int(round(y / ds)),
        max(1, int(round(w / ds))),
        max(1, int(round(h / ds))),
    )


def annotations_from_visualization_event(
    evt: Dict[str, Any],
    *,
    window_rect: Tuple[int, int, int, int] = (0, 0, 1920, 1080),
    host_client_origin_xy: Optional[Tuple[int, int]] = None,
    chrome_top_offset_px: int = 80,
    safety_generation: int = 0,
    ttl_seconds: float = 4.0,
) -> List[AnnotationRegionBoundary]:
    """Convert a sanitized `ExecutionVisualizationEvent` dict into passive V3-B/V3-C annotations.

    Strict invariants:
    - Never renders speculative/planned coordinates (`status == 'planned'` or `not is_coordinate_backed`).
    - Returns empty list for `IDLE` or invalid geometry.
    - Labels are sanitized before rendering.
    """
    state = str(evt.get("state") or "IDLE").upper()
    status = str(evt.get("status") or "executing").lower()
    if state == "IDLE":
        return []
    bounds = evt.get("bounds")
    is_coord = bool(evt.get("is_coordinate_backed", False)) and status != "planned"
    if not isinstance(bounds, dict) or not is_coord:
        return []

    raw_space = str(bounds.get("coordinate_space") or "viewport").lower()
    if raw_space in ("screen", "screen_physical"):
        src_space = CoordinateSpace.SCREEN_PHYSICAL
    elif raw_space in ("document", "document_css"):
        src_space = CoordinateSpace.DOCUMENT_CSS
    elif raw_space == "qt_logical":
        src_space = CoordinateSpace.QT_LOGICAL
    else:
        src_space = CoordinateSpace.VIEWPORT_CSS

    dpi = float(bounds.get("device_scale_factor") or 1.0)
    zoom = float(bounds.get("zoom_factor") or 1.0)
    mapped = map_viewport_box_to_screen(
        (float(bounds.get("x", 0.0)), float(bounds.get("y", 0.0)), float(bounds.get("width", 0.0)), float(bounds.get("height", 0.0))),
        window_rect=window_rect,
        chrome_top_offset_px=chrome_top_offset_px,
        dpi_scale=dpi,
        zoom_factor=zoom,
        source_space=src_space,
        host_client_origin_xy=host_client_origin_xy,
    )
    if mapped is None:
        return []

    sx, sy, sw, sh = mapped
    now = time.monotonic()
    exp = now + max(0.5, float(ttl_seconds))
    eid = str(evt.get("event_id") or f"vis_{int(now * 1000)}")
    tid = str(evt.get("task_id") or "")
    sid = str(evt.get("session_id") or "")
    hwnd = int(evt.get("target_hwnd") or 0)
    obs_id = str(evt.get("observation_id") or "")

    accent = "#38BDF8"
    if state in ("ATTENTION_REQUIRED", "WAITING"):
        accent = "#F59E0B"
    elif state == "FAILED" or status == "failed":
        accent = "#F87171"
    elif state == "VERIFYING" or status == "succeeded":
        accent = "#22C55E"
    elif state == "CLICKING":
        accent = "#34D399"

    out: List[AnnotationRegionBoundary] = []
    if state == "CLICKING" and status == "executing":
        cx = sx + sw // 2
        cy = sy + sh // 2
        out.append(AnnotationRegionBoundary(
            region_id=f"{eid}_click",
            x=cx - 24, y=cy - 24, width=48, height=48,
            kind=AnnotationKind.CLICK_INDICATOR,
            accent_hex=accent,
            task_id=tid, session_id=sid, window_hwnd=hwnd,
            observation_id=obs_id, safety_generation=int(safety_generation or 0),
            created_monotonic=now, expires_monotonic=exp, purpose="validated_action_click",
        ))
    out.append(AnnotationRegionBoundary(
        region_id=f"{eid}_hl",
        x=sx, y=sy, width=sw, height=sh,
        kind=AnnotationKind.REGION_HIGHLIGHT if state in ("ATTENTION_REQUIRED", "WAITING") else AnnotationKind.TARGET_OUTLINE,
        accent_hex=accent,
        task_id=tid, session_id=sid, window_hwnd=hwnd,
        observation_id=obs_id, safety_generation=int(safety_generation or 0),
        created_monotonic=now, expires_monotonic=exp, purpose="validated_target_outline",
    ))
    act_lbl = str(evt.get("action_label") or "").strip()
    tgt_lbl = str(evt.get("target_label") or "").strip()
    card_txt = sanitize_dock_status_text(f"{act_lbl}: {tgt_lbl}" if (act_lbl and tgt_lbl) else (act_lbl or tgt_lbl or state.title()), max_len=60)
    if card_txt:
        card_y = max(4, sy - 46)
        card_w = max(140, min(320, 44 + len(card_txt) * 8))
        out.append(AnnotationRegionBoundary(
            region_id=f"{eid}_card",
            x=sx, y=card_y, width=card_w, height=34,
            kind=AnnotationKind.CONTEXT_CARD,
            label=card_txt, accent_hex=accent,
            task_id=tid, session_id=sid, window_hwnd=hwnd,
            observation_id=obs_id, safety_generation=int(safety_generation or 0),
            created_monotonic=now, expires_monotonic=exp, purpose="contextual_feedback",
        ))
    return out


def sanitize_dock_status_text(raw: Any, *, max_len: int = 84) -> str:
    """Sanitize status text so credentials, OTPs, raw prompts, or long prose never appear on the dock."""
    text = " ".join(str(raw or "").split()).strip()
    if not text:
        return ""
    if _SECRET_TEXT_RE.search(text):
        return "Protected interaction"
    if len(text) > max_len:
        return text[: max(1, max_len - 3)].rstrip() + "..."
    return text


def compute_default_top_center(
    width: int,
    height: int,
    monitors: Sequence[MonitorWorkArea],
    *,
    top_margin: int = 18,
) -> Tuple[int, int, str]:
    """Place dock near top center of the primary monitor (respecting DPI & taskbar)."""
    if not monitors:
        return (600, max(0, top_margin), "")
    primary = next((m for m in monitors if m.is_primary), monitors[0])
    scale = max(0.75, min(3.0, float(primary.dpi_scale or 1.0)))
    margin_px = int(round(top_margin * scale))
    cx = primary.left + (primary.width - int(width)) // 2
    cy = primary.top + margin_px
    x, y, name = clamp_dock_to_work_area(cx, cy, width, height, [primary])
    return (x, y, name)


def clamp_dock_to_work_area(
    x: int,
    y: int,
    width: int,
    height: int,
    monitors: Sequence[MonitorWorkArea],
) -> Tuple[int, int, str]:
    """Clamp `(x, y)` inside the best visible monitor work area.

    Handles multiple monitors, negative coordinates, DPI scaling, and smaller screens.
    """
    if not monitors:
        return (int(x), int(y), "")
    w = max(1, int(width))
    h = max(1, int(height))

    best = max(
        monitors,
        key=lambda m: (m.intersection_area(x, y, w, h), 1 if m.is_primary else 0),
    )
    if best.intersection_area(x, y, w, h) == 0:
        # Distance fallback to nearest monitor center (handles disconnected monitor recovery)
        px = x + w / 2.0
        py = y + h / 2.0
        best = min(
            monitors,
            key=lambda m: (px - (m.left + m.width / 2.0)) ** 2 + (py - (m.top + m.height / 2.0)) ** 2,
        )

    max_x = best.right - w
    max_y = best.bottom - h
    cx = best.left if w >= best.width else max(best.left, min(max_x, int(x)))
    cy = best.top if h >= best.height else max(best.top, min(max_y, int(y)))
    return (int(cx), int(cy), str(best.name or ""))


def normalize_after_monitor_change(
    prefs: DockPreferences,
    width: int,
    height: int,
    monitors: Sequence[MonitorWorkArea],
) -> Tuple[int, int, str]:
    """Restore saved position if valid on current monitors; else recover safely to top-center."""
    if not monitors:
        return (prefs.x if prefs.x is not None else 600, prefs.y if prefs.y is not None else 18, "")
    if prefs.x is None or prefs.y is None:
        return compute_default_top_center(width, height, monitors)
    if prefs.monitor_name:
        target = next((m for m in monitors if m.name == prefs.monitor_name), None)
        if target is None:
            return compute_default_top_center(width, height, monitors)
        if target.intersection_area(prefs.x, prefs.y, width, height) == 0:
            return compute_default_top_center(width, height, [target])
        return clamp_dock_to_work_area(prefs.x, prefs.y, width, height, [target])
    return clamp_dock_to_work_area(prefs.x, prefs.y, width, height, monitors)


def map_runtime_events_to_dock_state(
    *,
    connected: bool,
    emergency_stopped: bool = False,
    voice_state: str = "IDLE",
    mic_capturing: bool = False,
    observation_paused: bool = False,
    reacquiring: bool = False,
    waiting_for_user: bool = False,
    active_task_status: str = "",
    system_state: str = "",
    last_terminal_status: str = "",
) -> Tuple[DockState, str]:
    """Deterministically map existing SAM backend events into one of 16 `DockState` values."""
    if not connected:
        return (DockState.DISCONNECTED, DOCK_STATE_LABELS[DockState.DISCONNECTED])
    if emergency_stopped or str(system_state or "").upper() in ("EMERGENCY_STOP", "EMERGENCY_STOPPED", "EMERGENCY_STOP_LATCHED"):
        return (DockState.EMERGENCY_STOPPED, DOCK_STATE_LABELS[DockState.EMERGENCY_STOPPED])
    if reacquiring:
        return (DockState.REACQUIRING, DOCK_STATE_LABELS[DockState.REACQUIRING])
    if waiting_for_user:
        return (DockState.WAITING_FOR_USER, DOCK_STATE_LABELS[DockState.WAITING_FOR_USER])
    if observation_paused:
        return (DockState.OBSERVATION_PAUSED, DOCK_STATE_LABELS[DockState.OBSERVATION_PAUSED])

    vs = str(voice_state or "").upper().strip()
    if vs in ("SPEAKING", "TTS_SPEAKING"):
        return (DockState.SPEAKING, DOCK_STATE_LABELS[DockState.SPEAKING])
    if vs in ("TRANSCRIBING", "STT_PROCESSING"):
        return (DockState.TRANSCRIBING, DOCK_STATE_LABELS[DockState.TRANSCRIBING])
    if vs in ("LISTENING", "LISTENING_FOLLOWUP", "CAPTURING") and mic_capturing:
        return (DockState.LISTENING, DOCK_STATE_LABELS[DockState.LISTENING])

    ts = str(active_task_status or "").upper().strip()
    ss = str(system_state or "").upper().strip()
    if ts in ("VERIFYING",) or ss in ("VERIFYING",):
        return (DockState.VERIFYING, DOCK_STATE_LABELS[DockState.VERIFYING])
    if ts in ("PLANNING",) or ss in ("PLANNING",):
        return (DockState.PLANNING, DOCK_STATE_LABELS[DockState.PLANNING])
    if ts in ("THINKING", "CLASSIFYING", "TRIAGING") or ss in ("THINKING", "CLASSIFYING"):
        return (DockState.THINKING, DOCK_STATE_LABELS[DockState.THINKING])
    if ts in ("RUNNING", "EXECUTING", "IN_PROGRESS", "OBSERVING") or ss in ("EXECUTING", "WORKING", "BUSY"):
        return (DockState.EXECUTING, DOCK_STATE_LABELS[DockState.EXECUTING])

    lt = str(last_terminal_status or "").upper().strip()
    if lt in ("COMPLETED", "DONE", "SUCCESS"):
        return (DockState.COMPLETED, DOCK_STATE_LABELS[DockState.COMPLETED])
    if lt in ("FAILED", "ERROR"):
        return (DockState.FAILED, DOCK_STATE_LABELS[DockState.FAILED])
    if lt in ("CANCELLED", "CANCELED"):
        return (DockState.CANCELLED, DOCK_STATE_LABELS[DockState.CANCELLED])

    if mic_capturing and vs in ("LISTENING", "ACTIVE"):
        return (DockState.LISTENING, DOCK_STATE_LABELS[DockState.LISTENING])

    return (DockState.IDLE, DOCK_STATE_LABELS[DockState.IDLE])


class ClientMessageDeduplicator:
    """Thread-safe bounded LRU preventing duplicate command submissions."""

    def __init__(self, max_entries: int = 256) -> None:
        self._max = max(16, int(max_entries))
        self._lock = threading.Lock()
        self._seen: "OrderedDict[str, str]" = OrderedDict()

    def lookup(self, key: str) -> Optional[str]:
        k = str(key or "").strip()
        if not k:
            return None
        with self._lock:
            val = self._seen.get(k)
            if val is not None:
                self._seen.move_to_end(k)
            return val

    def record(self, key: str, request_id: str) -> None:
        k = str(key or "").strip()
        if not k:
            return
        with self._lock:
            self._seen[k] = str(request_id or "")
            self._seen.move_to_end(k)
            while len(self._seen) > self._max:
                self._seen.popitem(last=False)


__all__ = [
    "AnnotationKind",
    "AnnotationRegionBoundary",
    "ClientMessageDeduplicator",
    "CoordinateSpace",
    "DOCK_STATE_COLORS",
    "DOCK_STATE_LABELS",
    "DockPreferences",
    "DockPendingRequestItem",
    "DockState",
    "DockStatusSnapshot",
    "MonitorWorkArea",
    "PendingRequestCategory",
    "annotations_from_visualization_event",
    "build_safe_pending_request_item",
    "clamp_dock_to_work_area",
    "compute_default_top_center",
    "is_annotation_fresh",
    "map_runtime_events_to_dock_state",
    "map_viewport_box_to_screen",
    "merge_pending_request_snapshots",
    "normalize_after_monitor_change",
    "physical_box_to_qt_logical",
    "sanitize_dock_status_text",
]
