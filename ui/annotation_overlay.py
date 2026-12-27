"""SAM Phase V3-B Passive Contextual Screen Annotation Overlay (PySide6 Win32).

Strict Architectural & Safety Guarantees:
- PASSIVE VISUALIZATION ONLY: zero execution authority, zero clicks, zero OS cursor motion.
- Click-through (`WindowTransparentForInput` + Win32 `WS_EX_TRANSPARENT`).
- Non-activating (`WindowDoesNotAcceptFocus` + Win32 `WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW`).
- Capture-excluded (`SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE=0x11)`).
- Every annotation is provenance- & freshness-checked via `contracts.dock.is_annotation_fresh`.
- Immediately hides/clears on user takeover, cancel, E-Stop, auth start, consent revocation,
  window change, expiry, or backend disconnect.
"""

from __future__ import annotations

import ctypes
import math
import sys
import time
from typing import Dict, List, Optional, Tuple

from PySide6 import QtCore, QtGui, QtWidgets

from contracts.dock import (
    AnnotationKind,
    AnnotationRegionBoundary,
    is_annotation_fresh,
    sanitize_dock_status_text,
)
from ui.floating_dock import (
    apply_win32_capture_exclusion,
    query_win32_capture_exclusion,
)

_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_NOACTIVATE = 0x08000000
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_LAYERED = 0x00080000


def apply_win32_click_through(hwnd: int) -> bool:
    """Enforce passive click-through non-activating Win32 extended styles."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        u32 = ctypes.windll.user32
        get_long = getattr(u32, "GetWindowLongPtrW", u32.GetWindowLongW)
        set_long = getattr(u32, "SetWindowLongPtrW", u32.SetWindowLongW)
        cur = int(get_long(ctypes.c_void_p(int(hwnd)), _GWL_EXSTYLE))
        nxt = cur | _WS_EX_TRANSPARENT | _WS_EX_LAYERED | _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW
        set_long(ctypes.c_void_p(int(hwnd)), _GWL_EXSTYLE, nxt)
        return True
    except Exception:
        return False


class PassiveAnnotationOverlay(QtWidgets.QWidget):
    """Lightweight click-through, capture-excluded overlay rendering Phase V3-B primitives."""

    def __init__(self, *, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self._items: List[AnnotationRegionBoundary] = []
        self._capture_excluded = False
        self._click_through_applied = False
        self._last_clear_reason = ""
        self._show_highlights = True
        self._show_context = True

        self.setWindowFlags(
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
            | QtCore.Qt.WindowType.Tool
            | QtCore.Qt.WindowType.WindowDoesNotAcceptFocus
            | QtCore.Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setWindowTitle("SAM Passive Annotation Overlay")

        # Span primary monitor by default (resized dynamically to annotation union or monitor rect)
        self._expiry_timer = QtCore.QTimer(self)
        self._expiry_timer.setInterval(250)
        self._expiry_timer.timeout.connect(self._prune_expired)

    def showEvent(self, event: QtGui.QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        hwnd = int(self.winId())
        self._capture_excluded = apply_win32_capture_exclusion(hwnd, True)
        self._click_through_applied = apply_win32_click_through(hwnd)

    def is_capture_excluded(self) -> bool:
        ok, _ = query_win32_capture_exclusion(int(self.winId()))
        return bool(ok or self._capture_excluded)

    def set_preferences(self, *, show_target_highlights: bool = True, show_contextual_feedback: bool = True) -> None:
        self._show_highlights = bool(show_target_highlights)
        self._show_context = bool(show_contextual_feedback)
        self.update()

    def set_annotations(
        self,
        items: List[AnnotationRegionBoundary],
        *,
        active_task_id: str = "",
        active_session_id: str = "",
        active_hwnd: int = 0,
        active_safety_gen: Optional[int] = None,
        active_observation_id: str = "",
    ) -> int:
        """Accept ONLY fresh, provenance-valid annotations; hide automatically if none remain."""
        now = time.monotonic()
        accepted: List[AnnotationRegionBoundary] = []
        for it in items:
            fresh, _why = is_annotation_fresh(
                it,
                now_monotonic=now,
                active_task_id=active_task_id,
                active_session_id=active_session_id,
                active_hwnd=active_hwnd,
                active_safety_gen=active_safety_gen,
                active_observation_id=active_observation_id,
            )
            if not fresh:
                continue
            if it.kind == AnnotationKind.CONTEXT_CARD and not self._show_context:
                continue
            if it.kind in (AnnotationKind.TARGET_OUTLINE, AnnotationKind.REGION_HIGHLIGHT, AnnotationKind.CLICK_INDICATOR) and not self._show_highlights:
                continue
            accepted.append(it)

        self._items = accepted
        if not accepted:
            self._expiry_timer.stop()
            self.hide()
            return 0

        # Bound overlay geometry to union of active annotations (+ margin for shadows/arrows)
        pad = 24
        min_x = min(it.x for it in accepted) - pad
        min_y = min(it.y for it in accepted) - pad
        max_x = max(it.x + it.width for it in accepted) + pad
        max_y = max(it.y + it.height for it in accepted) + pad
        for it in accepted:
            if it.arrow_from_xy:
                min_x = min(min_x, it.arrow_from_xy[0] - pad)
                min_y = min(min_y, it.arrow_from_xy[1] - pad)
                max_x = max(max_x, it.arrow_from_xy[0] + pad)
                max_y = max(max_y, it.arrow_from_xy[1] + pad)
            if it.arrow_to_xy:
                min_x = min(min_x, it.arrow_to_xy[0] - pad)
                min_y = min(min_y, it.arrow_to_xy[1] - pad)
                max_x = max(max_x, it.arrow_to_xy[0] + pad)
                max_y = max(max_y, it.arrow_to_xy[1] + pad)
        self.setGeometry(min_x, min_y, max(32, max_x - min_x), max(32, max_y - min_y))
        if not self.isVisible():
            self.show()
        self._expiry_timer.start()
        self.update()
        return len(accepted)

    def clear_all(self, reason: str = "cleared") -> None:
        """Immediately hide all passive annotations on takeover, cancel, E-Stop, auth, or disconnect."""
        self._last_clear_reason = str(reason or "cleared")
        self._items = []
        self._expiry_timer.stop()
        self.hide()
        self.update()

    def active_count(self) -> int:
        return len(self._items)

    def _prune_expired(self) -> None:
        now = time.monotonic()
        kept = [it for it in self._items if (it.expires_monotonic <= 0.0 or now < it.expires_monotonic)]
        if len(kept) != len(self._items):
            self._items = kept
            if not kept:
                self.clear_all("expired")
            else:
                self.update()

    def paintEvent(self, _evt: QtGui.QPaintEvent) -> None:  # noqa: N802
        if not self._items:
            return
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        ox = self.x()
        oy = self.y()

        for it in self._items:
            col = QtGui.QColor(it.accent_hex or "#38BDF8")
            rx = float(it.x - ox)
            ry = float(it.y - oy)
            rw = float(it.width)
            rh = float(it.height)
            rect = QtCore.QRectF(rx, ry, rw, rh)

            if it.kind == AnnotationKind.REGION_HIGHLIGHT:
                fill = QtGui.QColor(col)
                fill.setAlpha(42)
                p.setBrush(fill)
                p.setPen(QtGui.QPen(col, 1.5))
                p.drawRoundedRect(rect, 10.0, 10.0)

            elif it.kind == AnnotationKind.TARGET_OUTLINE:
                fill = QtGui.QColor(col)
                fill.setAlpha(24)
                p.setBrush(fill)
                p.setPen(QtGui.QPen(col, 2.4))
                p.drawRoundedRect(rect, 10.0, 10.0)

            elif it.kind == AnnotationKind.CLICK_INDICATOR:
                cx = rx + rw / 2.0
                cy = ry + rh / 2.0
                rad = max(10.0, min(rw, rh) / 2.0)
                outer = QtGui.QColor(col)
                outer.setAlpha(85)
                p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
                p.setPen(QtGui.QPen(outer, 2.5))
                p.drawEllipse(QtCore.QPointF(cx, cy), rad, rad)
                inner = QtGui.QColor(col)
                inner.setAlpha(220)
                p.setBrush(inner)
                p.setPen(QtCore.Qt.PenStyle.NoPen)
                p.drawEllipse(QtCore.QPointF(cx, cy), 4.5, 4.5)

            elif it.kind == AnnotationKind.CONNECTOR_ARROW and it.arrow_from_xy and it.arrow_to_xy:
                x1, y1 = float(it.arrow_from_xy[0] - ox), float(it.arrow_from_xy[1] - oy)
                x2, y2 = float(it.arrow_to_xy[0] - ox), float(it.arrow_to_xy[1] - oy)
                p.setPen(QtGui.QPen(col, 2.0, QtCore.Qt.PenStyle.SolidLine, QtCore.Qt.PenCapStyle.RoundCap))
                p.drawLine(QtCore.QPointF(x1, y1), QtCore.QPointF(x2, y2))
                ang = math.atan2(y2 - y1, x2 - x1)
                alen = 9.0
                ax1 = x2 - alen * math.cos(ang - 0.45)
                ay1 = y2 - alen * math.sin(ang - 0.45)
                ax2 = x2 - alen * math.cos(ang + 0.45)
                ay2 = y2 - alen * math.sin(ang + 0.45)
                p.setBrush(col)
                p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x2, y2), QtCore.QPointF(ax1, ay1), QtCore.QPointF(ax2, ay2)]))

            elif it.kind == AnnotationKind.CONTEXT_CARD:
                safe_lbl = sanitize_dock_status_text(it.label, max_len=64)
                p.setBrush(QtGui.QColor(17, 19, 23, 242))
                p.setPen(QtGui.QPen(QtGui.QColor(46, 52, 64), 1.2))
                p.drawRoundedRect(rect, 12.0, 12.0)
                # Leading state dot
                p.setBrush(col)
                p.setPen(QtCore.Qt.PenStyle.NoPen)
                p.drawEllipse(QtCore.QPointF(rx + 14.0, ry + rh / 2.0), 4.0, 4.0)
                p.setPen(QtGui.QColor("#F8FAFC"))
                p.setFont(QtGui.QFont("Segoe UI", 10, QtGui.QFont.Weight.DemiBold))
                p.drawText(rect.adjusted(26.0, 0.0, -10.0, 0.0), QtCore.Qt.AlignmentFlag.AlignVCenter, safe_lbl)

        p.end()
