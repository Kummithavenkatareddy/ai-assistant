"""Capability-neutral contracts for passive Execution Action Visualization & SAM Virtual Cursor.

Strictly runtime-neutral (`contracts/` purity): stdlib and typing only.
"""

from __future__ import annotations

import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional, Tuple


class VisualizationActionState(str, Enum):
    """Canonical UI-safe visual states across automation capabilities."""

    IDLE = "IDLE"
    THINKING = "THINKING"
    NAVIGATING = "NAVIGATING"
    CLICKING = "CLICKING"
    TYPING = "TYPING"
    SELECTING = "SELECTING"
    SCROLLING = "SCROLLING"
    READING = "READING"
    WAITING = "WAITING"
    VERIFYING = "VERIFYING"
    ATTENTION_REQUIRED = "ATTENTION_REQUIRED"
    FAILED = "FAILED"


DEFAULT_ACTION_LABELS: Dict[VisualizationActionState, str] = {
    VisualizationActionState.IDLE: "",
    VisualizationActionState.THINKING: "Thinking",
    VisualizationActionState.NAVIGATING: "Navigating",
    VisualizationActionState.CLICKING: "Clicking",
    VisualizationActionState.TYPING: "Typing",
    VisualizationActionState.SELECTING: "Selecting",
    VisualizationActionState.SCROLLING: "Scrolling",
    VisualizationActionState.READING: "Reading",
    VisualizationActionState.WAITING: "Waiting",
    VisualizationActionState.VERIFYING: "Verifying",
    VisualizationActionState.ATTENTION_REQUIRED: "Human Input Required",
    VisualizationActionState.FAILED: "Action Failed",
}


@dataclass(frozen=True)
class VisualizationPreferences:
    """User-controlled preferences for Execution Visualization & Virtual Cursor."""

    show_virtual_cursor: bool = True
    highlight_active_elements: bool = True
    show_action_descriptions: bool = True
    performance_mode: bool = False

    @property
    def cursor_enabled(self) -> bool:
        return (not self.performance_mode) and bool(self.show_virtual_cursor)

    @property
    def highlights_enabled(self) -> bool:
        return (not self.performance_mode) and bool(self.highlight_active_elements)

    @property
    def labels_enabled(self) -> bool:
        return (not self.performance_mode) and bool(self.show_action_descriptions)

    def to_dict(self) -> Dict[str, bool]:
        return {
            "show_virtual_cursor": bool(self.show_virtual_cursor),
            "highlight_active_elements": bool(self.highlight_active_elements),
            "show_action_descriptions": bool(self.show_action_descriptions),
            "performance_mode": bool(self.performance_mode),
        }

    @classmethod
    def from_dict(cls, raw: Optional[Dict[str, Any]]) -> "VisualizationPreferences":
        if not isinstance(raw, dict):
            return cls()
        return cls(
            show_virtual_cursor=bool(raw.get("show_virtual_cursor", True)),
            highlight_active_elements=bool(raw.get("highlight_active_elements", True)),
            show_action_descriptions=bool(raw.get("show_action_descriptions", True)),
            performance_mode=bool(raw.get("performance_mode", False)),
        )


@dataclass(frozen=True)
class VisualizationTargetBounds:
    """Resolved target geometry across viewport, nested frames, zoom, and host window bounds."""

    x: float
    y: float
    width: float
    height: float
    click_x: float
    click_y: float
    viewport_width: float = 1280.0
    viewport_height: float = 800.0
    frame_offset_x: float = 0.0
    frame_offset_y: float = 0.0
    window_x: float = 0.0
    window_y: float = 0.0
    window_width: float = 0.0
    window_height: float = 0.0
    device_scale_factor: float = 1.0
    zoom_factor: float = 1.0
    coordinate_space: str = "viewport"

    def to_screen_rect(
        self,
        *,
        host_win_rect: Optional[Tuple[int, int, int, int]] = None,
    ) -> Tuple[int, int, int, int, int, int]:
        """
        Translates viewport/screen target bounds into physical desktop screen pixel
        coordinates `(left, top, width, height, click_sx, click_sy)`.

        Accounts for display DPI scaling (`device_scale_factor`), visual zoom,
        Chrome top chrome bar height when `host_win_rect=(L, T, R, B)` is known,
        and frame offsets already accumulated in viewport coordinates.
        """
        scale = max(0.5, float(self.device_scale_factor or 1.0)) * max(0.25, float(self.zoom_factor or 1.0))
        if self.coordinate_space == "screen":
            sx = int(round(self.x))
            sy = int(round(self.y))
            sw = max(4, int(round(self.width)))
            sh = max(4, int(round(self.height)))
            cx = int(round(self.click_x))
            cy = int(round(self.click_y))
            return sx, sy, sw, sh, cx, cy

        vp_w_px = max(1.0, float(self.viewport_width or 1280.0) * scale)
        vp_h_px = max(1.0, float(self.viewport_height or 800.0) * scale)
        if host_win_rect is not None and len(host_win_rect) == 4:
            wl, wt, wr, wb = (int(v) for v in host_win_rect)
            win_w_px = max(1, wr - wl)
            win_h_px = max(1, wb - wt)
            side_pad = max(0, int(round((win_w_px - vp_w_px) / 2.0)))
            # Chrome bottom border is roughly equal to side frame (~1..8px); remainder is Chrome top tabs+omnibox
            top_chrome = max(0, int(round(win_h_px - vp_h_px - side_pad)))
            origin_x = wl + side_pad
            origin_y = wt + top_chrome
        else:
            win_w_px = max(0.0, float(self.window_width or 0.0) * float(self.device_scale_factor or 1.0))
            win_h_px = max(0.0, float(self.window_height or 0.0) * float(self.device_scale_factor or 1.0))
            side_pad = max(0.0, (win_w_px - vp_w_px) / 2.0) if win_w_px else 0.0
            top_chrome = max(0.0, win_h_px - vp_h_px - side_pad) if win_h_px else 0.0
            origin_x = int(round(float(self.window_x or 0.0) * float(self.device_scale_factor or 1.0) + side_pad))
            origin_y = int(round(float(self.window_y or 0.0) * float(self.device_scale_factor or 1.0) + top_chrome))

        sx = int(round(origin_x + float(self.x) * scale))
        sy = int(round(origin_y + float(self.y) * scale))
        sw = max(6, int(round(float(self.width) * scale)))
        sh = max(6, int(round(float(self.height) * scale)))
        cx = int(round(origin_x + float(self.click_x) * scale))
        cy = int(round(origin_y + float(self.click_y) * scale))
        return sx, sy, sw, sh, cx, cy

    def to_dict(self) -> Dict[str, Any]:
        return {
            "x": round(float(self.x), 2),
            "y": round(float(self.y), 2),
            "width": round(float(self.width), 2),
            "height": round(float(self.height), 2),
            "click_x": round(float(self.click_x), 2),
            "click_y": round(float(self.click_y), 2),
            "viewport_width": round(float(self.viewport_width), 2),
            "viewport_height": round(float(self.viewport_height), 2),
            "frame_offset_x": round(float(self.frame_offset_x), 2),
            "frame_offset_y": round(float(self.frame_offset_y), 2),
            "window_x": round(float(self.window_x), 2),
            "window_y": round(float(self.window_y), 2),
            "window_width": round(float(self.window_width), 2),
            "window_height": round(float(self.window_height), 2),
            "device_scale_factor": round(float(self.device_scale_factor), 3),
            "zoom_factor": round(float(self.zoom_factor), 3),
            "coordinate_space": self.coordinate_space,
        }


@dataclass(frozen=True)
class ExecutionVisualizationEvent:
    """Passive, sanitized event emitted during automation execution."""

    capability: str = "browser"
    task_id: str = ""
    session_id: str = ""
    tab_id: str = ""
    target_hwnd: int = 0
    state: VisualizationActionState = VisualizationActionState.IDLE
    action_label: str = ""
    target_label: str = ""
    status: str = "executing"  # executing | succeeded | failed | blocked | cancelled
    bounds: Optional[VisualizationTargetBounds] = None
    is_coordinate_backed: bool = False
    is_sensitive: bool = False
    observation_id: str = ""
    sequence_no: int = 0
    event_id: str = field(default_factory=lambda: f"vis_{uuid.uuid4().hex[:10]}")
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "capability": self.capability,
            "task_id": self.task_id,
            "session_id": self.session_id,
            "tab_id": self.tab_id,
            "target_hwnd": int(self.target_hwnd or 0),
            "state": self.state.value,
            "action_label": self.action_label,
            "target_label": self.target_label,
            "status": self.status,
            "bounds": self.bounds.to_dict() if self.bounds is not None else None,
            "is_coordinate_backed": bool(self.is_coordinate_backed),
            "is_sensitive": bool(self.is_sensitive),
            "observation_id": self.observation_id,
            "sequence_no": int(self.sequence_no),
            "timestamp": float(self.timestamp),
        }


class IVisualizationBackend(ABC):
    """Abstract interface implemented by platform/capability visualizers (Win32 overlay, CDP highlight)."""

    @abstractmethod
    def emit(self, event: ExecutionVisualizationEvent, prefs: VisualizationPreferences) -> None:
        """Render or coalesce a visual state update without blocking caller threads."""

    @abstractmethod
    def clear(self, task_id: Optional[str] = None, reason: str = "") -> None:
        """Remove active cursor, outlines, and labels immediately."""

    @abstractmethod
    def update_preferences(self, prefs: VisualizationPreferences) -> None:
        """Apply updated user visualization settings immediately."""

    @abstractmethod
    def shutdown(self) -> None:
        """Release all window handles, timers, and background threads."""


__all__ = [
    "VisualizationActionState",
    "DEFAULT_ACTION_LABELS",
    "VisualizationPreferences",
    "VisualizationTargetBounds",
    "ExecutionVisualizationEvent",
    "IVisualizationBackend",
]
