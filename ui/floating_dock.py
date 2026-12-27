"""SAM Phase V3-A Movable Floating Desktop Dock (Native Windows PySide6 Client).

Design principles:
- Skydive-inspired dark rounded floating pill (`SAM | <Status>`) matching owner mockups.
- Thin authenticated client of the SINGLE existing SAM backend (`AppRuntime`, `/ws`, REST API).
  NEVER starts a second `AppRuntime`, Whisper, Kokoro, or microphone stream.
- Passive non-activating window (`WS_EX_NOACTIVATE`) so it never steals foreground focus;
  only deliberately acquires focus when the owner expands the text-input panel.
- Capture-excluded on Windows via `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE=0x11)`.
- Multi-monitor, negative-coordinate, DPI-aware drag clamping & persistent position prefs
  (preferences ONLY — zero task state stored inside dock).
- Preserves global double-Escape emergency stop unconditionally.
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import math
import sys
import threading
import time
import uuid
import webbrowser
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx
from PySide6 import QtCore, QtGui, QtWidgets

from contracts.dock import (
    DOCK_STATE_COLORS,
    DOCK_STATE_LABELS,
    DockPreferences,
    DockState,
    DockStatusSnapshot,
    MonitorWorkArea,
    clamp_dock_to_work_area,
    compute_default_top_center,
    map_runtime_events_to_dock_state,
    normalize_after_monitor_change,
    sanitize_dock_status_text,
)

# Win32 constants
_GWL_EXSTYLE = -20
_WS_EX_NOACTIVATE = 0x08000000
_WS_EX_TOOLWINDOW = 0x00000080
_WDA_NONE = 0x00000000
_WDA_EXCLUDEFROMCAPTURE = 0x00000011


def apply_win32_capture_exclusion(hwnd: int, enable: bool = True) -> bool:
    """Apply `WDA_EXCLUDEFROMCAPTURE` so SAM never sees its own dock in screenshots."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        u32 = ctypes.windll.user32
        flag = _WDA_EXCLUDEFROMCAPTURE if enable else _WDA_NONE
        return bool(u32.SetWindowDisplayAffinity(ctypes.c_void_p(int(hwnd)), ctypes.c_uint(flag)))
    except Exception:
        return False


def query_win32_capture_exclusion(hwnd: int) -> Tuple[bool, int]:
    """Query live `GetWindowDisplayAffinity` value for a Win32 HWND."""
    if sys.platform != "win32" or not hwnd:
        return (False, 0)
    try:
        u32 = ctypes.windll.user32
        val = ctypes.c_uint(0)
        ok = bool(u32.GetWindowDisplayAffinity(ctypes.c_void_p(int(hwnd)), ctypes.byref(val)))
        return (ok and val.value == _WDA_EXCLUDEFROMCAPTURE, int(val.value))
    except Exception:
        return (False, 0)


def set_win32_no_activate(hwnd: int, no_activate: bool) -> bool:
    """Toggle `WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW` cleanly on Windows."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        u32 = ctypes.windll.user32
        get_long = getattr(u32, "GetWindowLongPtrW", u32.GetWindowLongW)
        set_long = getattr(u32, "SetWindowLongPtrW", u32.SetWindowLongW)
        cur = int(get_long(ctypes.c_void_p(int(hwnd)), _GWL_EXSTYLE))
        if no_activate:
            nxt = cur | _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW
        else:
            nxt = (cur & ~_WS_EX_NOACTIVATE) | _WS_EX_TOOLWINDOW
        set_long(ctypes.c_void_p(int(hwnd)), _GWL_EXSTYLE, nxt)
        return True
    except Exception:
        return False


def list_qt_monitors(app: Optional[QtWidgets.QApplication] = None) -> List[MonitorWorkArea]:
    """Enumerate all connected monitor work areas (including negative coordinates & DPI)."""
    qapp = app or QtWidgets.QApplication.instance()
    if qapp is None:
        return []
    primary = qapp.primaryScreen()
    out: List[MonitorWorkArea] = []
    for scr in qapp.screens():
        ag = scr.availableGeometry()
        out.append(
            MonitorWorkArea(
                name=str(scr.name() or ""),
                left=int(ag.left()),
                top=int(ag.top()),
                right=int(ag.left() + ag.width()),
                bottom=int(ag.top() + ag.height()),
                dpi_scale=float(scr.devicePixelRatio() or 1.0),
                is_primary=(scr is primary),
            )
        )
    return out


class _WaveformWidget(QtWidgets.QWidget):
    """5-bar audio amplitude visualizer driven strictly by actual backend RMS."""

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedSize(36, 24)
        self._rms: float = 0.0
        self._active: bool = False
        self._phase: float = 0.0
        self._color = QtGui.QColor("#38BDF8")

    def set_level(self, rms: float, *, active: bool, color_hex: str = "#38BDF8") -> None:
        self._rms = max(0.0, min(1.0, float(rms or 0.0)))
        self._active = bool(active)
        self._color = QtGui.QColor(color_hex)
        if self._active:
            self._phase += 0.45
        self.update()

    def paintEvent(self, _evt: QtGui.QPaintEvent) -> None:  # noqa: N802
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        bar_w = 3
        gap = 4
        total_w = 5 * bar_w + 4 * gap
        x0 = (self.width() - total_w) // 2
        cy = self.height() / 2.0
        col = QtGui.QColor(self._color)
        if not self._active:
            col.setAlpha(90)
        p.setBrush(col)
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        weights = (0.55, 0.85, 1.0, 0.80, 0.50)
        for i, w in enumerate(weights):
            if self._active and self._rms > 0.001:
                # Strictly real PCM amplitude (ZERO fake sine-wave animation in a quiet room!)
                amp = max(0.08, min(1.0, self._rms * 4.5))
                bh = max(4.0, amp * w * 20.0)
            else:
                bh = 4.0
            rx = x0 + i * (bar_w + gap)
            ry = cy - bh / 2.0
            p.drawRoundedRect(QtCore.QRectF(rx, ry, bar_w, bh), 1.5, 1.5)
        p.end()


class _OrbWidget(QtWidgets.QWidget):
    """Animated circular SAM orb / status glyph matching owner mockups."""

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedSize(30, 30)
        self._state = DockState.IDLE
        self._pulse = 0.0

    def set_state(self, state: DockState) -> None:
        self._state = state
        self._pulse += 0.25
        self.update()

    def paintEvent(self, _evt: QtGui.QPaintEvent) -> None:  # noqa: N802
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        hex_col = DOCK_STATE_COLORS.get(self._state, "#2563EB")
        col = QtGui.QColor(hex_col)

        if self._state == DockState.IDLE:
            # Iconic blue S orb from Interactive Design Preview mockup
            p.setBrush(QtGui.QColor("#2563EB"))
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.drawEllipse(1, 1, 28, 28)
            p.setPen(QtGui.QColor("#FFFFFF"))
            f = QtGui.QFont("Segoe UI", 12, QtGui.QFont.Weight.Bold)
            p.setFont(f)
            p.drawText(self.rect(), QtCore.Qt.AlignmentFlag.AlignCenter, "S")
        else:
            # Subtle halo + crisp icon matching state-strip mockup
            halo = QtGui.QColor(col)
            halo.setAlpha(45 + int(20 * math.sin(self._pulse)))
            p.setBrush(halo)
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.drawEllipse(0, 0, 30, 30)

            pen = QtGui.QPen(col, 2.0)
            p.setPen(pen)
            p.setBrush(QtCore.Qt.BrushStyle.NoBrush)

            if self._state in (DockState.LISTENING, DockState.SPEAKING, DockState.TRANSCRIBING):
                p.drawRoundedRect(QtCore.QRectF(12, 7, 6, 10), 3, 3)
                p.drawArc(QtCore.QRectF(9, 10, 12, 10), 0, -180 * 16)
                p.drawLine(15, 20, 15, 23)
            elif self._state in (DockState.EXECUTING, DockState.VERIFYING):
                pts = [QtCore.QPointF(9, 9), QtCore.QPointF(21, 14), QtCore.QPointF(15, 16), QtCore.QPointF(13, 22)]
                p.drawPolygon(QtGui.QPolygonF(pts))
            elif self._state == DockState.WAITING_FOR_USER or self._state == DockState.OBSERVATION_PAUSED:
                p.setBrush(col)
                p.setPen(QtCore.Qt.PenStyle.NoPen)
                p.drawEllipse(5, 5, 20, 20)
                p.setBrush(QtGui.QColor("#111317"))
                p.drawRoundedRect(QtCore.QRectF(11.5, 10.5, 2.6, 9), 1, 1)
                p.drawRoundedRect(QtCore.QRectF(16.0, 10.5, 2.6, 9), 1, 1)
            elif self._state == DockState.COMPLETED:
                p.drawEllipse(6, 6, 18, 18)
                p.drawLine(QtCore.QPointF(11, 15), QtCore.QPointF(14, 18))
                p.drawLine(QtCore.QPointF(14, 18), QtCore.QPointF(19.5, 12))
            elif self._state in (DockState.EMERGENCY_STOPPED, DockState.FAILED):
                p.drawRoundedRect(QtCore.QRectF(9, 9, 12, 12), 2.5, 2.5)
            else:
                # THINKING / PLANNING / REACQUIRING / CANCELLED / DISCONNECTED
                p.drawEllipse(8, 8, 14, 14)
                p.setBrush(col)
                p.drawEllipse(13, 13, 4, 4)
        p.end()


def _make_mono_icon(kind: str, color_hex: str = "#CBD5E1") -> QtGui.QIcon:
    """Draw crisp monochrome vector icons (matching Skydive reference mockups)."""
    pm = QtGui.QPixmap(20, 20)
    pm.fill(QtCore.Qt.GlobalColor.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    pen = QtGui.QPen(QtGui.QColor(color_hex), 1.6, QtCore.Qt.PenStyle.SolidLine, QtCore.Qt.PenCapStyle.RoundCap, QtCore.Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
    if kind == "mic":
        p.drawRoundedRect(QtCore.QRectF(7.5, 3, 5, 8.5), 2.5, 2.5)
        p.drawArc(QtCore.QRectF(5, 6, 10, 8.5), 0, -180 * 16)
        p.drawLine(10, 14.5, 10, 17)
        p.drawLine(7.5, 17, 12.5, 17)
    elif kind == "mic_muted":
        p.drawRoundedRect(QtCore.QRectF(7.5, 3, 5, 8.5), 2.5, 2.5)
        p.drawLine(4, 16, 16, 4)
    elif kind == "kbd":
        p.drawRoundedRect(QtCore.QRectF(2.5, 5.5, 15, 9), 2, 2)
        for rx in (5.5, 8.5, 11.5, 14.5):
            p.drawPoint(QtCore.QPointF(rx, 8.5))
        p.drawLine(6.5, 12, 13.5, 12)
    elif kind == "stop":
        p.drawRoundedRect(QtCore.QRectF(6, 6, 8, 8), 1.5, 1.5)
    elif kind == "dash":
        p.drawLine(6, 14, 14, 6)
        p.drawLine(9, 6, 14, 6)
        p.drawLine(14, 6, 14, 11)
    elif kind == "shield":
        poly = QtGui.QPolygonF([
            QtCore.QPointF(10, 2.8), QtCore.QPointF(16, 5.2), QtCore.QPointF(16, 10.2),
            QtCore.QPointF(10, 17.2), QtCore.QPointF(4, 10.2), QtCore.QPointF(4, 5.2),
        ])
        p.drawPolygon(poly)
        p.drawLine(QtCore.QPointF(7.6, 10.0), QtCore.QPointF(9.4, 11.8))
        p.drawLine(QtCore.QPointF(9.4, 11.8), QtCore.QPointF(12.7, 8.2))
    elif kind == "doc":
        p.drawRoundedRect(QtCore.QRectF(4.5, 3, 11, 14), 1.8, 1.8)
        p.drawLine(7.2, 7.5, 12.8, 7.5)
        p.drawLine(7.2, 10.8, 12.8, 10.8)
        p.drawLine(7.2, 13.8, 10.6, 13.8)
    elif kind == "user":
        p.drawEllipse(QtCore.QPointF(10, 7), 3.0, 3.0)
        p.drawArc(QtCore.QRectF(4.5, 11.5, 11, 8), 0, 180 * 16)
    elif kind == "chevron_up":
        p.drawLine(6, 12, 10, 8)
        p.drawLine(10, 8, 14, 12)
    elif kind == "chevron_down":
        p.drawLine(6, 8, 10, 12)
        p.drawLine(10, 12, 14, 8)
    p.end()
    return QtGui.QIcon(pm)


class _PendingRequestCard(QtWidgets.QFrame):
    """Dark rounded card for one unresolved pending request (matches reference mockup)."""

    action_clicked = QtCore.Signal(dict, str)  # item_dict, decision_label

    def __init__(self, item: Dict[str, Any], *, emergency_stopped: bool = False, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self._item = dict(item)
        self._buttons: List[QtWidgets.QPushButton] = []
        self.setObjectName("PermCard")
        self.setStyleSheet("""
            QFrame#PermCard {
                background-color: #16181D;
                border: 1px solid #2A2F3A;
                border-radius: 14px;
            }
            QLabel#PermType { color: #CBD5E1; font-family: 'Segoe UI'; font-size: 11px; font-weight: 500; }
            QLabel#PermTitle { color: #F8FAFC; font-family: 'Segoe UI'; font-size: 14px; font-weight: 700; }
            QLabel#PermDesc { color: #CBD5E1; font-family: 'Segoe UI'; font-size: 12px; }
            QLabel#PermScope { color: #8B95A7; font-family: 'Segoe UI'; font-size: 11px; }
            QPushButton#SecondaryPill {
                background-color: #1F232B; color: #F1F5F9; border: 1px solid #394150;
                border-radius: 17px; min-height: 34px; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; padding: 0 14px;
            }
            QPushButton#SecondaryPill:hover { background-color: #2B313C; }
            QPushButton#SecondaryPill:disabled { color: #64748B; border-color: #2A2F3A; }
            QPushButton#PrimaryPill {
                background-color: #F4F5F7; color: #0F172A; border: none;
                border-radius: 17px; min-height: 34px; font-family: 'Segoe UI'; font-size: 12px; font-weight: 700; padding: 0 14px;
            }
            QPushButton#PrimaryPill:hover { background-color: #FFFFFF; }
            QPushButton#PrimaryPill:disabled { background-color: #334155; color: #94A3B8; }
        """)
        rtype = str(item.get("request_type") or "permission_request").lower()
        type_meta = {
            "permission_request": ("shield", "Permission request"),
            "action_approval": ("doc", "Action approval"),
            "human_intervention": ("user", "Human intervention"),
            "clarification": ("doc", "Clarification"),
        }
        icon_kind, type_label = type_meta.get(rtype, ("shield", "Permission request"))

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(16, 13, 16, 13)
        lay.setSpacing(6)

        hdr = QtWidgets.QHBoxLayout()
        hdr.setSpacing(6)
        ic_lbl = QtWidgets.QLabel(self)
        ic_lbl.setPixmap(_make_mono_icon(icon_kind, "#EAB308").pixmap(15, 15))
        t_lbl = QtWidgets.QLabel(type_label, self)
        t_lbl.setObjectName("PermType")
        hdr.addWidget(ic_lbl)
        hdr.addWidget(t_lbl)
        hdr.addStretch(1)
        lay.addLayout(hdr)

        title = QtWidgets.QLabel(str(item.get("task_label") or "Pending task"), self)
        title.setObjectName("PermTitle")
        title.setWordWrap(True)
        lay.addWidget(title)

        desc_txt = str(item.get("description") or "")
        if desc_txt:
            desc = QtWidgets.QLabel(desc_txt, self)
            desc.setObjectName("PermDesc")
            desc.setWordWrap(True)
            lay.addWidget(desc)

        scope_parts = [str(item.get("permission_scope") or "").strip()]
        if item.get("observation_suspended") and "suspended" not in scope_parts[0].lower():
            scope_parts.append("Observation suspended")
        scope_str = " · ".join(p for p in scope_parts if p)
        if scope_str:
            sc_lbl = QtWidgets.QLabel(scope_str, self)
            sc_lbl.setObjectName("PermScope")
            sc_lbl.setWordWrap(True)
            lay.addWidget(sc_lbl)

        unavail = bool(emergency_stopped or item.get("unavailable_reason"))
        opts = [str(o) for o in (item.get("resolution_options") or ()) if "approve all" not in str(o).lower()]
        if not opts:
            opts = ["Deny", "Allow once"] if rtype == "permission_request" else ["Deny", "Approve once"]

        btn_row = QtWidgets.QHBoxLayout()
        btn_row.setSpacing(10)
        for idx, opt in enumerate(opts[:2]):
            b = QtWidgets.QPushButton(opt.replace("&", "&&"), self)
            is_primary = (idx == len(opts[:2]) - 1 and opt.lower() not in ("deny", "cancel", "cancel task"))
            b.setObjectName("PrimaryPill" if is_primary else "SecondaryPill")
            if unavail and is_primary:
                b.setEnabled(False)
            b.clicked.connect(lambda _=False, o=opt: self._emit_choice(o))
            btn_row.addWidget(b, 1)
            self._buttons.append(b)
        lay.addLayout(btn_row)

    def _emit_choice(self, decision: str) -> None:
        # Lock buttons immediately to prevent duplicate clicks (no optimistic removal!)
        for b in self._buttons:
            b.setEnabled(False)
        self.action_clicked.emit(self._item, decision)


class _RoundedPillFrame(QtWidgets.QFrame):
    """Anti-aliased dark rounded pill frame matching reference mockups on all DPIs."""

    def __init__(self, radius: float = 26.0, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self._radius = radius

    def paintEvent(self, _evt: QtGui.QPaintEvent) -> None:  # noqa: N802
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        rect = QtCore.QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        p.setBrush(QtGui.QColor(17, 19, 23, 246))
        p.setPen(QtGui.QPen(QtGui.QColor(46, 52, 64), 1.2))
        p.drawRoundedRect(rect, self._radius, self._radius)
        p.end()


class _GripWidget(QtWidgets.QWidget):
    """Dedicated 6-dot drag handle (`⋮⋮`) initiating smooth movement without task submission."""

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedSize(16, 28)
        self.setCursor(QtCore.Qt.CursorShape.OpenHandCursor)

    def paintEvent(self, _evt: QtGui.QPaintEvent) -> None:  # noqa: N802
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.setBrush(QtGui.QColor("#6B7280"))
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        for row in (7, 13, 19):
            for col in (4, 10):
                p.drawEllipse(col, row, 2.8, 2.8)
        p.end()


class _CommandTextEdit(QtWidgets.QPlainTextEdit):
    """Multiline text input: Enter submits, Shift+Enter newline, Escape closes panel."""

    submit_requested = QtCore.Signal()
    escape_requested = QtCore.Signal()

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:  # noqa: N802
        if event.key() in (QtCore.Qt.Key.Key_Return, QtCore.Qt.Key.Key_Enter):
            if event.modifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier:
                super().keyPressEvent(event)
                return
            self.submit_requested.emit()
            return
        if event.key() == QtCore.Qt.Key.Key_Escape:
            self.escape_requested.emit()
            return
        super().keyPressEvent(event)


class DockBackendClient(QtCore.QObject):
    """Thin authenticated WebSocket + HTTP sync client for SAM's SINGLE backend runtime."""

    snapshot_received = QtCore.Signal(dict)
    command_received = QtCore.Signal(str)  # client_message_id (early transport ACK)
    command_acked = QtCore.Signal(str, str)  # client_message_id, request_id
    connection_changed = QtCore.Signal(bool)
    connection_diagnostic = QtCore.Signal(str, str)  # phase, sanitized detail
    prefs_loaded = QtCore.Signal(dict)
    visualization_update = QtCore.Signal(dict)
    visualization_clear = QtCore.Signal(dict)
    local_audio_level = QtCore.Signal(float, float)  # rms, peak directly from DockMicCapture
    tts_audio_start = QtCore.Signal(dict)
    tts_audio_end = QtCore.Signal(dict)
    tts_audio_cancel = QtCore.Signal(dict)
    tts_binary_chunk = QtCore.Signal(bytes)
    wake_diagnostic = QtCore.Signal(dict)

    def __init__(
        self,
        *,
        base_url: str = "http://127.0.0.1:8000",
        token: str = "",
        parent: Optional[QtCore.QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.base_url = str(base_url or "http://127.0.0.1:8000").rstrip("/")
        self.token = str(token or "")
        self._stop = threading.Event()
        self._ws_send_q: "asyncio.Queue[Dict[str, Any]]" = None  # type: ignore
        self._ws_bin_q: "asyncio.Queue[bytes]" = None  # type: ignore
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._connected = False

    def _headers(self) -> Dict[str, str]:
        h: Dict[str, str] = {"Content-Type": "application/json"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_loop, name="SAMDockWSClient", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._loop is not None and self._loop.is_running():
            try:
                self._loop.call_soon_threadsafe(lambda: None)
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _ws_url(self) -> str:
        u = self.base_url.replace("http://", "ws://").replace("https://", "wss://")
        sep = "&" if "?" in u else "?"
        base = f"{u}/ws{sep}client_role=dock"
        return f"{base}&token={self.token}" if self.token else base

    def _run_loop(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._ws_send_q = asyncio.Queue()
        self._ws_bin_q = asyncio.Queue(maxsize=32)  # bounded real-time audio egress queue
        try:
            self._loop.run_until_complete(self._ws_worker())
        finally:
            self._loop.close()

    async def _ws_worker(self) -> None:
        import websockets
        backoff = 0.5
        while not self._stop.is_set():
            try:
                # Fetch initial dock preferences over REST on connect (log exact failure reasons!)
                try:
                    async with httpx.AsyncClient(timeout=4.0) as hc:
                        pr = await hc.get(f"{self.base_url}/api/dock/preferences", headers=self._headers())
                        if pr.status_code == 200:
                            self.prefs_loaded.emit(pr.json())
                        elif pr.status_code in (401, 403):
                            self.connection_diagnostic.emit("auth_rejected", f"HTTP {pr.status_code} on preferences")
                        sr = await hc.get(f"{self.base_url}/api/dock/state", headers=self._headers())
                        if sr.status_code == 200:
                            self.snapshot_received.emit(sr.json())
                        elif sr.status_code in (401, 403):
                            self.connection_diagnostic.emit("auth_rejected", f"HTTP {sr.status_code} on dock state")
                except httpx.ConnectError as ce:
                    self.connection_diagnostic.emit("backend_unreachable", f"ConnectError: {ce}")
                except Exception as rest_exc:
                    self.connection_diagnostic.emit("rest_probe_error", f"{type(rest_exc).__name__}: {rest_exc}")

                async with websockets.connect(self._ws_url(), open_timeout=10.0, ping_interval=15.0) as ws:
                    self._connected = True
                    self.connection_changed.emit(True)
                    self.connection_diagnostic.emit("connected", "Authenticated WebSocket connected")
                    backoff = 0.5
                    await ws.send(json.dumps({"type": "CLIENT_READY"}))

                    async def _sender():
                        while not self._stop.is_set():
                            try:
                                msg = await asyncio.wait_for(self._ws_send_q.get(), timeout=0.4)
                                await ws.send(json.dumps(msg))
                            except asyncio.TimeoutError:
                                continue

                    async def _bin_sender():
                        while not self._stop.is_set():
                            try:
                                pkt = await asyncio.wait_for(self._ws_bin_q.get(), timeout=0.4)
                                await ws.send(pkt)
                            except asyncio.TimeoutError:
                                continue

                    send_task = asyncio.create_task(_sender())
                    bin_task = asyncio.create_task(_bin_sender())
                    try:
                        async for raw in ws:
                            if self._stop.is_set():
                                break
                            if isinstance(raw, (bytes, bytearray)):
                                if len(raw) >= 4 and raw[:4] == b"SAM2":
                                    self.tts_binary_chunk.emit(bytes(raw))
                                continue
                            try:
                                data = json.loads(raw)
                            except Exception:
                                continue
                            mtype = str(data.get("type") or "")
                            if mtype == "TTS_AUDIO_START":
                                self.tts_audio_start.emit(data)
                                continue
                            if mtype == "TTS_AUDIO_END":
                                self.tts_audio_end.emit(data)
                                continue
                            if mtype == "TTS_AUDIO_CANCEL":
                                self.tts_audio_cancel.emit(data)
                                continue
                            if mtype == "WAKE_FRAME_DIAGNOSTIC" or str(data.get("event") or "") == "WAKE_FRAME_DIAGNOSTIC":
                                payload_w = data.get("data") if isinstance(data.get("data"), dict) else data
                                self.wake_diagnostic.emit(dict(payload_w))
                                continue
                            if mtype == "VISUALIZATION_UPDATE":
                                self.visualization_update.emit(dict(data.get("data") or data))
                                continue
                            if mtype == "VISUALIZATION_CLEAR":
                                self.visualization_clear.emit(dict(data.get("data") or data))
                                continue
                            if mtype == "COMMAND_RECEIVED":
                                self.command_received.emit(str(data.get("client_message_id") or ""))
                                continue
                            if mtype == "COMMAND_ACCEPTED":
                                self.command_acked.emit(
                                    str(data.get("client_message_id") or ""),
                                    str(data.get("request_id") or ""),
                                )
                            # Poll authoritative sanitized dock snapshot on state transitions
                            if mtype in (
                                "INITIAL_SNAPSHOT", "STATE_CHANGE", "MIC_STATUS",
                                "TASK_CANCELLED", "BROWSER_INTERACTION_RESOLVED",
                                "APPROVAL_RESOLVED", "COMMAND_ACCEPTED", "SAFETY_STATE",
                                "VOICE_READINESS_CHANGED",
                            ):
                                await self._emit_rest_state()
                    finally:
                        send_task.cancel()
                        bin_task.cancel()
            except Exception as ws_exc:
                err_name = type(ws_exc).__name__
                err_msg = str(ws_exc)[:140]
                if "401" in err_msg or "403" in err_msg or "4001" in err_msg:
                    phase = "auth_rejected"
                elif "Timeout" in err_name or "timed out" in err_msg.lower():
                    phase = "ws_timeout"
                elif "Refused" in err_msg or "Connect" in err_name or "OSError" in err_name:
                    phase = "backend_unreachable"
                else:
                    phase = "ws_error"
                print(f"[SAM DOCK] WebSocket {phase}: {err_name}: {err_msg} (retry in {backoff:.1f}s)", file=sys.stderr, flush=True)
                self.connection_diagnostic.emit(phase, f"{err_name}: {err_msg}")
                if self._connected:
                    self._connected = False
                    self.connection_changed.emit(False)
                if self._stop.is_set():
                    break
                await asyncio.sleep(backoff)
                backoff = min(5.0, backoff * 1.6)

    async def _emit_rest_state(self) -> None:
        try:
            async with httpx.AsyncClient(timeout=2.5) as hc:
                r = await hc.get(f"{self.base_url}/api/dock/state", headers=self._headers())
                if r.status_code == 200:
                    self.snapshot_received.emit(r.json())
        except Exception:
            pass

    def send_ws_bytes(self, pkt: bytes) -> bool:
        """Bounded non-blocking binary SAM1 sender (drops oldest frame if queue saturated)."""
        if self._loop is None or not self._loop.is_running() or self._ws_bin_q is None:
            return False
        def _put():
            if self._ws_bin_q.full():
                try:
                    self._ws_bin_q.get_nowait()
                except Exception:
                    pass
            try:
                self._ws_bin_q.put_nowait(pkt)
            except Exception:
                pass
        try:
            self._loop.call_soon_threadsafe(_put)
            return True
        except Exception:
            return False

    def send_ws(self, msg: Dict[str, Any]) -> bool:
        if self._loop is None or not self._loop.is_running() or self._ws_send_q is None:
            return False
        try:
            self._loop.call_soon_threadsafe(self._ws_send_q.put_nowait, dict(msg))
            return True
        except Exception:
            return False

    def post_json(self, path: str, body: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        try:
            r = httpx.post(f"{self.base_url}{path}", json=body, headers=self._headers(), timeout=4.0)
            return r.json() if r.status_code < 400 else None
        except Exception:
            return None

    def save_preferences(self, prefs: DockPreferences) -> None:
        threading.Thread(
            target=lambda: self.post_json("/api/dock/preferences", prefs.to_dict()),
            daemon=True,
        ).start()


class FloatingDockWindow(QtWidgets.QWidget):
    """Compact Skydive-inspired movable native Windows floating dock."""

    def __init__(
        self,
        *,
        client: Optional[DockBackendClient] = None,
        prefs: Optional[DockPreferences] = None,
        on_quit_sam: Optional[Callable[[], None]] = None,
        annotation_overlay: Optional[Any] = None,
        on_open_dashboard: Optional[Callable[[], None]] = None,
        parent: Optional[QtWidgets.QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._prefs = prefs or DockPreferences()
        self._on_quit_sam = on_quit_sam
        self._annotation_overlay = annotation_overlay
        self._on_open_dashboard = on_open_dashboard
        self._snapshot = DockStatusSnapshot(
            state=DockState.IDLE if client is None else DockState.DISCONNECTED,
            label=DOCK_STATE_LABELS[DockState.IDLE if client is None else DockState.DISCONNECTED],
            connected=(client is None),
        )
        self._dragging = False
        self._drag_offset = QtCore.QPoint(0, 0)
        self._unsent_draft = ""
        self._in_flight_cmd_id = ""
        self._capture_excluded = False
        # Dock-owned physical audio I/O (sole mic capture & sole speaker playback owner in CLIENT_INGRESS)
        self._audio_session_id = f"dock_audio_{uuid.uuid4().hex[:10]}"
        self._dock_mic_active = False
        self._local_mic_rms = 0.0
        self._dock_mic = None
        self._dock_speaker = None
        self._init_dock_audio()
        self._save_timer = QtCore.QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(350)
        self._save_timer.timeout.connect(self._flush_position_pref)

        self.setWindowFlags(
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
            | QtCore.Qt.WindowType.Tool
            | QtCore.Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowTitle("SAM Floating Dock")

        self._build_ui()
        self._apply_snapshot(self._snapshot)

        self._anim_timer = QtCore.QTimer(self)
        self._anim_timer.setInterval(120)
        self._anim_timer.timeout.connect(self._tick_visuals)
        self._anim_timer.start()

        if self._client is not None:
            self._client.snapshot_received.connect(self.update_from_dict)
            self._client.connection_changed.connect(self._on_connection_changed)
            self._client.connection_diagnostic.connect(self._on_connection_diagnostic)
            self._client.command_received.connect(self._on_command_received)
            self._client.command_acked.connect(self._on_command_acked)
            self._client.prefs_loaded.connect(self._on_prefs_loaded)
            self._client.visualization_update.connect(self._on_visualization_update)
            self._client.visualization_clear.connect(self._on_visualization_clear)
            self._client.local_audio_level.connect(self._on_local_audio_level)
            if self._dock_speaker is not None:
                self._client.tts_audio_start.connect(self._dock_speaker.on_tts_start)
                self._client.tts_binary_chunk.connect(self._dock_speaker.on_binary_sam2)
                self._client.tts_audio_end.connect(self._dock_speaker.on_tts_end)
                self._client.tts_audio_cancel.connect(self._dock_speaker.on_tts_cancel)

    def _init_dock_audio(self) -> None:
        if self._client is None:
            return
        try:
            from ui.dock_audio import DockMicCapture, DockSpeakerPlayback
            def _on_frame(pkt: bytes, _rms: float, _seq: int) -> None:
                if self._client is not None:
                    self._client.send_ws_bytes(pkt)
            def _on_level(rms: float, peak: float) -> None:
                if self._client is not None:
                    self._client.local_audio_level.emit(float(rms), float(peak))
            self._dock_mic = DockMicCapture(on_frame=_on_frame, on_level=_on_level, parent=self)
            self._dock_dev_mgr = self._dock_mic._dev_mgr
            self._dock_dev_mgr.input_device_changed.connect(self._on_audio_devices_changed)

            def _pb_event(ev_type: str, meta: Dict[str, Any]) -> None:
                if self._client is not None:
                    self._client.send_ws({
                        "type": ev_type,
                        "request_id": meta.get("request_id"),
                        "session_id": meta.get("session_id") or self._audio_session_id,
                        "response_generation": meta.get("response_generation"),
                    })
            self._dock_speaker = DockSpeakerPlayback(
                device_manager=self._dock_dev_mgr,
                on_started=lambda m: _pb_event("PLAYBACK_STARTED", m),
                on_completed=lambda m: _pb_event("PLAYBACK_COMPLETED", m),
                on_interrupted=lambda m: _pb_event("PLAYBACK_INTERRUPTED", m),
                on_failed=lambda m, _e: _pb_event("PLAYBACK_INTERRUPTED", m),
                parent=self,
            )
            self._dock_speaker.start()
        except Exception:
            self._dock_mic = None
            self._dock_speaker = None
            self._dock_dev_mgr = None

    def _on_audio_devices_changed(self) -> None:
        """Dynamic Bluetooth/USB/default endpoint switch — NEVER activates recording while muted!"""
        if self._dock_mic is not None and self._dock_mic_active:
            self._dock_mic.switch_device_if_active()

    def stop_dock_audio(self) -> None:
        """Stop and release dock-owned physical mic & speaker immediately."""
        self._dock_mic_active = False
        self._local_mic_rms = 0.0
        if self._dock_mic is not None:
            try:
                self._dock_mic.stop()
            except Exception:
                pass
        if self._dock_speaker is not None:
            try:
                self._dock_speaker.stop()
            except Exception:
                pass

    def _on_local_audio_level(self, rms: float, _peak: float) -> None:
        self._local_mic_rms = max(0.0, min(1.0, float(rms or 0.0)))
        if self._dock_mic_active:
            self.waveform.set_level(self._local_mic_rms, active=True, color_hex=DOCK_STATE_COLORS[DockState.LISTENING])

    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(8)

        # ── Main Pill Container ──
        self.pill = _RoundedPillFrame(26.0, self)
        self.pill.setObjectName("DockPill")
        self.pill.setFixedHeight(52)
        self.pill.setStyleSheet("""
            QLabel#Brand { color: #F8FAFC; font-family: 'Segoe UI'; font-size: 13px; font-weight: 700; letter-spacing: 0.4px; }
            QLabel#Sep { color: #3F4756; font-family: 'Segoe UI'; font-size: 14px; }
            QLabel#Status { color: #60A5FA; font-family: 'Segoe UI'; font-size: 13px; font-weight: 600; }
            QPushButton#IconBtn {
                background: transparent; color: #94A3B8; border: none;
                border-radius: 14px; min-width: 28px; min-height: 28px; font-size: 13px;
            }
            QPushButton#IconBtn:hover { background: rgba(255,255,255,0.09); color: #F8FAFC; }
        """)
        pl = QtWidgets.QHBoxLayout(self.pill)
        pl.setContentsMargins(12, 8, 12, 8)
        pl.setSpacing(8)

        self.grip = _GripWidget(self.pill)
        self.grip.installEventFilter(self)
        self.orb = _OrbWidget(self.pill)
        self.brand_lbl = QtWidgets.QLabel("SAM", self.pill)
        self.brand_lbl.setObjectName("Brand")
        self.sep_lbl = QtWidgets.QLabel("|", self.pill)
        self.sep_lbl.setObjectName("Sep")
        self.status_lbl = QtWidgets.QLabel("Ready", self.pill)
        self.status_lbl.setObjectName("Status")
        self.waveform = _WaveformWidget(self.pill)

        self.mic_btn = QtWidgets.QPushButton("", self.pill)
        self.mic_btn.setObjectName("IconBtn")
        self.mic_btn.setIcon(_make_mono_icon("mic", "#60A5FA"))
        self.mic_btn.setIconSize(QtCore.QSize(18, 18))
        self.mic_btn.setToolTip("Click to enable Hands-Free (Hey SAM)")
        self.mic_btn.clicked.connect(self._on_mic_clicked)

        self.kbd_btn = QtWidgets.QPushButton("", self.pill)
        self.kbd_btn.setObjectName("IconBtn")
        self.kbd_btn.setIcon(_make_mono_icon("kbd", "#CBD5E1"))
        self.kbd_btn.setIconSize(QtCore.QSize(18, 18))
        self.kbd_btn.setToolTip("Expand text input")
        self.kbd_btn.clicked.connect(self.toggle_text_panel)

        self.stop_btn = QtWidgets.QPushButton("", self.pill)
        self.stop_btn.setObjectName("IconBtn")
        self.stop_btn.setIcon(_make_mono_icon("stop", "#94A3B8"))
        self.stop_btn.setIconSize(QtCore.QSize(18, 18))
        self.stop_btn.setToolTip("Stop current task (Shift+Click: Emergency Stop)")
        self.stop_btn.clicked.connect(self._on_stop_clicked)

        self.dash_btn = QtWidgets.QPushButton("", self.pill)
        self.dash_btn.setObjectName("IconBtn")
        self.dash_btn.setIcon(_make_mono_icon("dash", "#94A3B8"))
        self.dash_btn.setIconSize(QtCore.QSize(18, 18))
        self.dash_btn.setToolTip("Open React dashboard")
        self.dash_btn.clicked.connect(self.open_dashboard)

        # ── Phase V3-A.1 Permission Centre Shield Trigger + Badge + Chevron ──
        self.perm_sep = QtWidgets.QLabel("|", self.pill)
        self.perm_sep.setObjectName("Sep")
        self.perm_btn = QtWidgets.QPushButton("", self.pill)
        self.perm_btn.setObjectName("IconBtn")
        self.perm_btn.setIcon(_make_mono_icon("shield", "#94A3B8"))
        self.perm_btn.setIconSize(QtCore.QSize(18, 18))
        self.perm_btn.setToolTip("No pending requests")
        self.perm_btn.clicked.connect(self.toggle_permission_centre)

        self.perm_badge = QtWidgets.QLabel("0", self.pill)
        self.perm_badge.setFixedSize(20, 20)
        self.perm_badge.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.perm_badge.setStyleSheet(
            "background-color: #B45309; color: #FFFFFF; border-radius: 10px; "
            "font-family: 'Segoe UI'; font-size: 11px; font-weight: 700;"
        )
        self.perm_badge.setVisible(False)

        self.perm_chev = QtWidgets.QPushButton("", self.pill)
        self.perm_chev.setObjectName("IconBtn")
        self.perm_chev.setFixedSize(22, 22)
        self.perm_chev.setIcon(_make_mono_icon("chevron_down", "#94A3B8"))
        self.perm_chev.setIconSize(QtCore.QSize(14, 14))
        self.perm_chev.clicked.connect(self.toggle_permission_centre)

        pl.addWidget(self.grip)
        pl.addWidget(self.orb)
        pl.addWidget(self.brand_lbl)
        pl.addWidget(self.sep_lbl)
        pl.addWidget(self.status_lbl)
        pl.addWidget(self.waveform)
        pl.addWidget(self.mic_btn)
        pl.addWidget(self.kbd_btn)
        pl.addWidget(self.stop_btn)
        pl.addWidget(self.dash_btn)
        pl.addWidget(self.perm_sep)
        pl.addWidget(self.perm_btn)
        pl.addWidget(self.perm_badge)
        pl.addWidget(self.perm_chev)
        root.addWidget(self.pill, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)

        # ── Expandable Text Input Panel ──
        self.input_panel = QtWidgets.QFrame(self)
        self.input_panel.setObjectName("InputPanel")
        self.input_panel.setStyleSheet("""
            QFrame#InputPanel {
                background-color: rgba(17, 19, 23, 248);
                border: 1px solid #2A2F3A;
                border-radius: 16px;
            }
            QPlainTextEdit {
                background-color: #1A1E26; color: #F8FAFC;
                border: 1px solid #334155; border-radius: 10px;
                padding: 8px; font-family: 'Segoe UI'; font-size: 12px;
            }
            QPushButton#SendBtn {
                background-color: #2563EB; color: #FFFFFF; border: none;
                border-radius: 8px; padding: 6px 14px; font-weight: 600;
            }
            QPushButton#SendBtn:disabled { background-color: #334155; color: #94A3B8; }
            QPushButton#CloseBtn {
                background: transparent; color: #94A3B8; border: 1px solid #334155;
                border-radius: 8px; padding: 6px 10px;
            }
        """)
        il = QtWidgets.QVBoxLayout(self.input_panel)
        il.setContentsMargins(10, 10, 10, 10)
        il.setSpacing(6)
        self.text_edit = _CommandTextEdit(self.input_panel)
        self.text_edit.setPlaceholderText("Ask SAM... (Enter sends, Shift+Enter newline)")
        self.text_edit.setFixedHeight(64)
        self.text_edit.submit_requested.connect(self.submit_text_command)
        self.text_edit.escape_requested.connect(lambda: self.set_text_panel_open(False))
        btn_row = QtWidgets.QHBoxLayout()
        self.close_input_btn = QtWidgets.QPushButton("Close", self.input_panel)
        self.close_input_btn.setObjectName("CloseBtn")
        self.close_input_btn.clicked.connect(lambda: self.set_text_panel_open(False))
        self.send_btn = QtWidgets.QPushButton("Send", self.input_panel)
        self.send_btn.setObjectName("SendBtn")
        self.send_btn.clicked.connect(self.submit_text_command)
        btn_row.addStretch(1)
        btn_row.addWidget(self.close_input_btn)
        btn_row.addWidget(self.send_btn)
        il.addWidget(self.text_edit)
        il.addLayout(btn_row)
        self.input_panel.setFixedWidth(370)
        self.input_panel.setVisible(False)
        root.addWidget(self.input_panel, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)

        # ── Contextual Status / Human Handoff Card ──
        self.status_card = QtWidgets.QFrame(self)
        self.status_card.setObjectName("StatusCard")
        self.status_card.setStyleSheet("""
            QFrame#StatusCard {
                background-color: rgba(17, 19, 23, 240);
                border: 1px solid #2A2F3A;
                border-radius: 14px;
            }
            QLabel#CardTitle { color: #E2E8F0; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; }
            QLabel#CardDetail { color: #94A3B8; font-family: 'Segoe UI'; font-size: 11px; }
            QPushButton#CardBtn {
                background: #1E293B; color: #F8FAFC; border: 1px solid #334155;
                border-radius: 7px; padding: 4px 10px; font-size: 11px;
            }
        """)
        cl = QtWidgets.QVBoxLayout(self.status_card)
        cl.setContentsMargins(12, 8, 12, 8)
        cl.setSpacing(5)
        self.card_title = QtWidgets.QLabel("", self.status_card)
        self.card_title.setObjectName("CardTitle")
        self.card_detail = QtWidgets.QLabel("", self.status_card)
        self.card_detail.setObjectName("CardDetail")
        self.card_detail.setWordWrap(True)
        self.handoff_bar = QtWidgets.QHBoxLayout()
        self.bring_btn = QtWidgets.QPushButton("Bring Window", self.status_card)
        self.bring_btn.setObjectName("CardBtn")
        self.bring_btn.clicked.connect(lambda: self._client and self._client.post_json("/api/browser/focus", {}))
        self.resume_btn = QtWidgets.QPushButton("Completed && Resume", self.status_card)
        self.resume_btn.setObjectName("CardBtn")
        self.resume_btn.clicked.connect(self._on_resume_clicked)
        self.cancel_ho_btn = QtWidgets.QPushButton("Cancel", self.status_card)
        self.cancel_ho_btn.setObjectName("CardBtn")
        self.cancel_ho_btn.clicked.connect(self._on_stop_clicked)
        self.handoff_bar.addWidget(self.bring_btn)
        self.handoff_bar.addWidget(self.resume_btn)
        self.handoff_bar.addWidget(self.cancel_ho_btn)
        cl.addWidget(self.card_title)
        cl.addWidget(self.card_detail)
        cl.addLayout(self.handoff_bar)
        self.status_card.setFixedWidth(360)
        self.status_card.setVisible(False)
        root.addWidget(self.status_card, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)

        # ── Phase V3-A.1 Expandable Permission Centre Panel ──
        self._pending_items: List[Dict[str, Any]] = []
        self._announced_request_ids: set[str] = set()
        self._resolved_request_ids: set[str] = set()

        self.perm_panel = QtWidgets.QFrame(self)
        self.perm_panel.setObjectName("PermPanel")
        self.perm_panel.setFixedWidth(440)
        self.perm_panel.setStyleSheet("""
            QFrame#PermPanel {
                background-color: rgba(11, 13, 17, 250);
                border: 1px solid #262B35;
                border-radius: 18px;
            }
            QLabel#PanelTitle { color: #F8FAFC; font-family: 'Segoe UI'; font-size: 14px; font-weight: 700; }
            QLabel#PanelCount { color: #94A3B8; font-family: 'Segoe UI'; font-size: 12px; }
            QLabel#EmptyLbl { color: #64748B; font-family: 'Segoe UI'; font-size: 12px; padding: 18px; }
            QLabel#EstopBanner {
                background-color: rgba(127, 29, 29, 200); color: #FECACA;
                border: 1px solid #DC2626; border-radius: 10px;
                padding: 8px 10px; font-family: 'Segoe UI'; font-size: 11px; font-weight: 600;
            }
            QScrollArea { background: transparent; border: none; }
        """)
        p_lay = QtWidgets.QVBoxLayout(self.perm_panel)
        p_lay.setContentsMargins(14, 12, 14, 14)
        p_lay.setSpacing(10)

        p_hdr = QtWidgets.QHBoxLayout()
        self.perm_title_lbl = QtWidgets.QLabel("Pending requests", self.perm_panel)
        self.perm_title_lbl.setObjectName("PanelTitle")
        self.perm_waiting_lbl = QtWidgets.QLabel("0 waiting", self.perm_panel)
        self.perm_waiting_lbl.setObjectName("PanelCount")
        self.perm_close_btn = QtWidgets.QPushButton("✕", self.perm_panel)
        self.perm_close_btn.setObjectName("IconBtn")
        self.perm_close_btn.setFixedSize(24, 24)
        self.perm_close_btn.clicked.connect(lambda: self.set_permission_centre_open(False))
        p_hdr.addWidget(self.perm_title_lbl)
        p_hdr.addStretch(1)
        p_hdr.addWidget(self.perm_waiting_lbl)
        p_hdr.addWidget(self.perm_close_btn)
        p_lay.addLayout(p_hdr)

        self.perm_estop_banner = QtWidgets.QLabel(
            "Emergency stop active — approvals unavailable until trusted reset.",
            self.perm_panel,
        )
        self.perm_estop_banner.setObjectName("EstopBanner")
        self.perm_estop_banner.setWordWrap(True)
        self.perm_estop_banner.setVisible(False)
        p_lay.addWidget(self.perm_estop_banner)

        self.perm_err_lbl = QtWidgets.QLabel("", self.perm_panel)
        self.perm_err_lbl.setStyleSheet("color: #FCA5A5; font-family: 'Segoe UI'; font-size: 11px;")
        self.perm_err_lbl.setWordWrap(True)
        self.perm_err_lbl.setVisible(False)
        p_lay.addWidget(self.perm_err_lbl)

        self.perm_scroll = QtWidgets.QScrollArea(self.perm_panel)
        self.perm_scroll.setWidgetResizable(True)
        self.perm_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.perm_scroll.setMaximumHeight(540)
        self.perm_cards_host = QtWidgets.QWidget()
        self.perm_cards_host.setStyleSheet("background: transparent;")
        self.perm_cards_layout = QtWidgets.QVBoxLayout(self.perm_cards_host)
        self.perm_cards_layout.setContentsMargins(0, 0, 0, 0)
        self.perm_cards_layout.setSpacing(10)
        self.perm_empty_lbl = QtWidgets.QLabel("No pending requests", self.perm_cards_host)
        self.perm_empty_lbl.setObjectName("EmptyLbl")
        self.perm_empty_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.perm_cards_layout.addWidget(self.perm_empty_lbl)
        self.perm_scroll.setWidget(self.perm_cards_host)
        p_lay.addWidget(self.perm_scroll)

        self.perm_panel.setVisible(False)
        root.addWidget(self.perm_panel, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)

        self.adjustSize()

    # ── Positioning, Dragging & Multi-Monitor Clamping ──
    def showEvent(self, event: QtGui.QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        hwnd = int(self.winId())
        self._capture_excluded = apply_win32_capture_exclusion(hwnd, True)
        set_win32_no_activate(hwnd, not self.input_panel.isVisible())
        self.restore_position()

    def is_capture_excluded(self) -> bool:
        ok, _ = query_win32_capture_exclusion(int(self.winId()))
        return bool(ok or self._capture_excluded)

    def restore_position(self) -> Tuple[int, int, str]:
        mons = list_qt_monitors()
        x, y, mname = normalize_after_monitor_change(self._prefs, self.width(), self.height(), mons)
        self.move(x, y)
        self._prefs.x, self._prefs.y, self._prefs.monitor_name = x, y, mname
        return (x, y, mname)

    def reset_position(self) -> Tuple[int, int, str]:
        mons = list_qt_monitors()
        x, y, mname = compute_default_top_center(self.width(), self.height(), mons)
        self.move(x, y)
        self._prefs.x, self._prefs.y, self._prefs.monitor_name = x, y, mname
        self._save_timer.start()
        return (x, y, mname)

    def _flush_position_pref(self) -> None:
        if self._client is not None:
            self._client.save_preferences(self._prefs)

    def eventFilter(self, obj: QtCore.QObject, event: QtCore.QEvent) -> bool:  # noqa: N802
        if obj is self.grip:
            if event.type() == QtCore.QEvent.Type.MouseButtonPress:
                me = event  # type: ignore[assignment]
                if me.button() == QtCore.Qt.MouseButton.LeftButton:
                    self._dragging = True
                    self._drag_offset = me.globalPosition().toPoint() - self.frameGeometry().topLeft()
                    self.grip.setCursor(QtCore.Qt.CursorShape.ClosedHandCursor)
                    return True
            elif event.type() == QtCore.QEvent.Type.MouseMove and self._dragging:
                me = event  # type: ignore[assignment]
                raw_pos = me.globalPosition().toPoint() - self._drag_offset
                cx, cy, mname = clamp_dock_to_work_area(raw_pos.x(), raw_pos.y(), self.width(), self.height(), list_qt_monitors())
                self.move(cx, cy)
                self._prefs.x, self._prefs.y, self._prefs.monitor_name = cx, cy, mname
                return True
            elif event.type() == QtCore.QEvent.Type.MouseButtonRelease and self._dragging:
                self._dragging = False
                self.grip.setCursor(QtCore.Qt.CursorShape.OpenHandCursor)
                self._save_timer.start()
                return True
        return super().eventFilter(obj, event)

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:  # noqa: N802
        menu = QtWidgets.QMenu(self)
        menu.addAction("Reset Position (Top Center)", self.reset_position)
        menu.addAction("Toggle Status Card", self._toggle_status_card)
        menu.addAction("Enable Hands-Free Wake Standby (Hey SAM)", self.enable_wake_standby)
        menu.addAction("Activate Manual Command Listening", self.activate_manual_listen)
        menu.addAction("Mute Microphone", self.mute_microphone)
        a_cur = menu.addAction("Show virtual cursor", lambda: self._toggle_pref("show_virtual_cursor"))
        a_cur.setCheckable(True); a_cur.setChecked(bool(self._prefs.show_virtual_cursor))
        a_hl = menu.addAction("Show target highlights", lambda: self._toggle_pref("show_target_highlights"))
        a_hl.setCheckable(True); a_hl.setChecked(bool(self._prefs.show_target_highlights))
        a_cf = menu.addAction("Show contextual feedback", lambda: self._toggle_pref("show_contextual_feedback"))
        a_cf.setCheckable(True); a_cf.setChecked(bool(self._prefs.show_contextual_feedback))
        menu.addAction("Open Dashboard", self.open_dashboard)
        menu.addSeparator()
        menu.addAction("Emergency Stop", self._trigger_emergency_stop)
        menu.addAction("Hide Dock (Keep Backend Running)", self.hide)
        if self._on_quit_sam is not None:
            menu.addAction("Quit SAM", self._on_quit_sam)
        menu.exec(event.globalPos())

    def _toggle_pref(self, field_name: str) -> None:
        cur = bool(getattr(self._prefs, field_name, True))
        setattr(self._prefs, field_name, not cur)
        self._sync_overlay_prefs()
        self._save_timer.start()

    def _sync_overlay_prefs(self) -> None:
        if self._annotation_overlay is not None and hasattr(self._annotation_overlay, "set_preferences"):
            try:
                self._annotation_overlay.set_preferences(
                    show_target_highlights=bool(self._prefs.show_target_highlights),
                    show_contextual_feedback=bool(self._prefs.show_contextual_feedback),
                )
            except Exception:
                pass

    def _on_visualization_update(self, payload: Dict[str, Any]) -> None:
        if self._annotation_overlay is None:
            return
        if self._snapshot.emergency_stopped or self._snapshot.observation_paused or not self._snapshot.connected:
            self._annotation_overlay.clear_all("blocked_state")
            return
        from contracts.dock import annotations_from_visualization_event
        self._sync_overlay_prefs()
        items = annotations_from_visualization_event(payload)
        if not items:
            return
        self._annotation_overlay.set_annotations(
            items,
            active_task_id=str(self._snapshot.active_task_id or payload.get("task_id") or ""),
        )

    def _on_visualization_clear(self, payload: Dict[str, Any]) -> None:
        if self._annotation_overlay is not None:
            self._annotation_overlay.clear_all(str((payload or {}).get("reason") or "cleared"))

    # ── Expandable Text Input & Deliberate Focus Handling ──
    def toggle_text_panel(self) -> None:
        self.set_text_panel_open(not self.input_panel.isVisible())

    def set_text_panel_open(self, open_flag: bool) -> None:
        hwnd = int(self.winId())
        if open_flag:
            self.input_panel.setVisible(True)
            if self._unsent_draft and not self.text_edit.toPlainText():
                self.text_edit.setPlainText(self._unsent_draft)
            set_win32_no_activate(hwnd, False)
            self.setWindowFlag(QtCore.Qt.WindowType.WindowDoesNotAcceptFocus, False)
            self.show()
            self.activateWindow()
            self.text_edit.setFocus()
        else:
            # Preserve unsent draft on accidental close
            cur = self.text_edit.toPlainText()
            if cur.strip():
                self._unsent_draft = cur
            self.input_panel.setVisible(False)
            set_win32_no_activate(hwnd, True)
            self.setWindowFlag(QtCore.Qt.WindowType.WindowDoesNotAcceptFocus, True)
            self.show()
        self.adjustSize()

    def submit_text_command(self) -> bool:
        """Instantaneous non-blocking submission: collapse panel in <10ms, preserve draft until ACK."""
        text = self.text_edit.toPlainText().strip()
        if not text:
            return False
        if self._in_flight_cmd_id:
            return False
        cid = f"dock_{uuid.uuid4().hex[:10]}"
        self._in_flight_cmd_id = cid
        # Preserve recoverable draft until backend explicitly acknowledges receipt/admission
        self._unsent_draft = text
        self.text_edit.clear()
        self.send_btn.setEnabled(False)
        # Collapse IMMEDIATELY without waiting for MainAgent/PlannerAgent inference!
        self.set_text_panel_open(False)
        self.status_lbl.setText("Sending...")
        self.status_lbl.setStyleSheet("color: #60A5FA; font-family: 'Segoe UI'; font-size: 13px; font-weight: 600;")
        self.status_lbl.adjustSize()
        self.status_lbl.setMinimumWidth(self.status_lbl.sizeHint().width())
        self.pill.adjustSize()
        self.adjustSize()

        if self._client is not None:
            sent = self._client.send_ws({
                "type": "SUBMIT_COMMAND",
                "text": text,
                "client_message_id": cid,
                "metadata": {"source": "FLOATING_DOCK", "client_message_id": cid},
            })
            if not sent:
                def _http_fallback():
                    res = self._client.post_json("/api/commands", {"text": text, "client_message_id": cid})
                    if res:
                        QtCore.QMetaObject.invokeMethod(
                            self, "_finish_http_ack", QtCore.Qt.ConnectionType.QueuedConnection,
                            QtCore.Q_ARG(str, cid), QtCore.Q_ARG(str, str(res.get("request_id") or "")),
                        )
                    else:
                        QtCore.QMetaObject.invokeMethod(
                            self, "_on_command_failed", QtCore.Qt.ConnectionType.QueuedConnection,
                            QtCore.Q_ARG(str, cid), QtCore.Q_ARG(str, text),
                        )
                threading.Thread(target=_http_fallback, daemon=True).start()
        return True

    @QtCore.Slot(str, str)
    def _finish_http_ack(self, cid: str, req_id: str) -> None:
        self._on_command_acked(cid, req_id)

    @QtCore.Slot(str, str)
    def _on_command_failed(self, cid: str, draft_text: str) -> None:
        if cid == self._in_flight_cmd_id:
            self._in_flight_cmd_id = ""
            self._unsent_draft = draft_text
            self.send_btn.setEnabled(True)
            self.status_lbl.setText("Send failed — click keyboard to retry")
            self.status_lbl.setStyleSheet("color: #F87171; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600;")
            self.status_lbl.adjustSize()
            self.status_lbl.setMinimumWidth(self.status_lbl.sizeHint().width())
            self.pill.adjustSize()
            self.adjustSize()

    def _on_command_received(self, cid: str) -> None:
        if cid and cid == self._in_flight_cmd_id:
            self._unsent_draft = ""
            self.send_btn.setEnabled(True)
            self.status_lbl.setText("Thinking")
            self.status_lbl.adjustSize()
            self.status_lbl.setMinimumWidth(self.status_lbl.sizeHint().width())
            self.pill.adjustSize()
            self.adjustSize()

    def _on_command_acked(self, cid: str, _req_id: str) -> None:
        if cid and cid == self._in_flight_cmd_id:
            self._in_flight_cmd_id = ""
            self._unsent_draft = ""
            self.send_btn.setEnabled(True)
            self.set_text_panel_open(False)

    def enable_wake_standby(self) -> None:
        """Explicitly enable WAKE_STANDBY without depending on manual listen first."""
        if self._client is None or self._dock_mic is None:
            return
        if not self._dock_mic_active:
            self._dock_mic_active = True
            self._client.send_ws({
                "type": "AUDIO_SESSION_START",
                "session_id": self._audio_session_id,
                "role": "DOCK_AUDIO_OWNER",
                "mode": "WAKE_STANDBY",
            })
            started = self._dock_mic.start(self._audio_session_id)
            if not started:
                self._dock_mic_active = False
                return
        self._client.send_ws({
            "type": "CLIENT_MIC_STATUS",
            "status": "WAKE_STANDBY",
            "session_id": self._audio_session_id,
            "device_name": self._dock_mic.device_name or "Dock Microphone",
        })
        self.mic_btn.setIcon(_make_mono_icon("mic", "#38BDF8"))
        self.mic_btn.setToolTip("Waiting for Hey SAM (click to mute)")

    def activate_manual_listen(self) -> None:
        """Explicitly start manual command listening (no Hey SAM required)."""
        if self._client is None or self._dock_mic is None:
            return
        if not self._dock_mic_active:
            self._dock_mic_active = True
            self._client.send_ws({
                "type": "AUDIO_SESSION_START",
                "session_id": self._audio_session_id,
                "role": "DOCK_AUDIO_OWNER",
            })
            started = self._dock_mic.start(self._audio_session_id)
            if not started:
                self._dock_mic_active = False
                return
        self._client.send_ws({
            "type": "CLIENT_MIC_STATUS",
            "status": "LISTENING",
            "session_id": self._audio_session_id,
            "device_name": self._dock_mic.device_name or "Dock Microphone",
        })
        self._client.send_ws({"type": "MANUAL_LISTEN_START", "session_id": self._audio_session_id})
        self.mic_btn.setIcon(_make_mono_icon("mic", "#60A5FA"))

    def mute_microphone(self) -> None:
        """Stop & release QAudioSource cleanly while keeping speaker playback active."""
        if self._client is None:
            return
        self._dock_mic_active = False
        self._local_mic_rms = 0.0
        if self._dock_mic is not None:
            self._dock_mic.stop()
        self.waveform.set_level(0.0, active=False, color_hex="#64748B")
        self._client.send_ws({
            "type": "CLIENT_MIC_STATUS",
            "status": "MUTED",
            "session_id": self._audio_session_id,
        })
        self._client.send_ws({"type": "AUDIO_SESSION_STOP", "session_id": self._audio_session_id})
        self.mic_btn.setIcon(_make_mono_icon("mic_muted", "#64748B"))
        self.mic_btn.setToolTip("Muted — click to enable Hands-Free (Hey SAM)")

    def toggle_wake_standby(self) -> None:
        """Toggle WAKE_STANDBY (continuous fresh PCM to OpenWakeWord without MANUAL_LISTEN_START)."""
        if self._client is None or self._dock_mic is None:
            return
        if not self._dock_mic_active:
            self.enable_wake_standby()
        else:
            self.mute_microphone()

    # ── Controls ──
    def _on_mic_clicked(self) -> None:
        if self._client is None:
            return
        # Primary mic action toggles MIC_OFF <-> WAKE_STANDBY (Hands-Free Hey SAM).
        # Manual command listening remains available as a secondary menu action.
        if self._dock_mic is not None:
            if not self._dock_mic_active:
                self.enable_wake_standby()
            else:
                self.mute_microphone()
            return
        self._client.send_ws({"type": "TOGGLE_MIC"})

    def _on_stop_clicked(self) -> None:
        if QtWidgets.QApplication.keyboardModifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier:
            self._trigger_emergency_stop()
            return
        if self._client is None:
            return
        if self._snapshot.active_task_id:
            self._client.send_ws({"type": "CANCEL_TASK", "task_id": self._snapshot.active_task_id})
        else:
            self._trigger_emergency_stop()

    def _trigger_emergency_stop(self) -> None:
        if self._client is not None:
            self._client.post_json("/api/safety/emergency-stop", {"source": "floating_dock", "reason": "Dock stop button"})

    def _on_resume_clicked(self) -> None:
        if self._client is None or not self._snapshot.pending_interaction_id:
            return
        self._client.send_ws({
            "type": "RESOLVE_BROWSER_INTERACTION",
            "interaction_id": self._snapshot.pending_interaction_id,
            "task_id": self._snapshot.active_task_id,
            "user_response": "Done",
        })

    def open_dashboard(self) -> None:
        if self._on_open_dashboard is not None:
            self._on_open_dashboard()
            return
        webbrowser.open(self._prefs.dashboard_url or "http://127.0.0.1:5173")

    def _toggle_status_card(self) -> None:
        self._prefs.show_status_card = not self._prefs.show_status_card
        self._apply_snapshot(self._snapshot)
        self._save_timer.start()

    # ── State Updates ──
    def _on_connection_diagnostic(self, phase: str, detail: str) -> None:
        """Surface specific connection-failure reasons instead of a generic Disconnected label."""
        if phase == "connected":
            return
        labels = {
            "auth_rejected": "Auth rejected",
            "backend_unreachable": "Backend unreachable",
            "ws_timeout": "Connecting (busy)...",
            "rest_probe_error": "Reconnecting...",
            "ws_error": "Reconnecting...",
        }
        lbl = labels.get(phase, "Disconnected")
        if not getattr(self._snapshot, "connected", False):
            self.status_lbl.setText(lbl)
            self.status_lbl.setToolTip(sanitize_dock_status_text(detail, max_len=160))
            self.status_lbl.adjustSize()
            self.status_lbl.setMinimumWidth(self.status_lbl.sizeHint().width())
            self.pill.adjustSize()

    def _on_connection_changed(self, connected: bool) -> None:
        if not connected:
            if self._dock_mic is not None and self._dock_mic_active:
                self._dock_mic_active = False
                self._local_mic_rms = 0.0
                self._dock_mic.stop()
                self.waveform.set_level(0.0, active=False, color_hex="#64748B")
            if self._dock_speaker is not None:
                self._dock_speaker.cancel_all()
            if self._annotation_overlay is not None:
                self._annotation_overlay.clear_all("backend_disconnected")
            self._apply_snapshot(
                DockStatusSnapshot(
                    state=DockState.DISCONNECTED,
                    label=DOCK_STATE_LABELS[DockState.DISCONNECTED],
                    connected=False,
                )
            )

    def _on_prefs_loaded(self, raw: Dict[str, Any]) -> None:
        self._prefs = DockPreferences.from_dict(raw)
        self._sync_overlay_prefs()
        if self._prefs.restore_dock_position:
            self.restore_position()
        else:
            self.reset_position()

    def update_from_dict(self, raw: Dict[str, Any]) -> None:
        st_name = str(raw.get("state") or "IDLE").upper()
        try:
            dstate = DockState(st_name)
        except ValueError:
            dstate = DockState.IDLE
        snap = DockStatusSnapshot(
            state=dstate,
            label=sanitize_dock_status_text(raw.get("label") or DOCK_STATE_LABELS[dstate], max_len=36),
            detail=sanitize_dock_status_text(raw.get("detail") or ""),
            active_task_id=str(raw.get("active_task_id") or ""),
            active_task_goal=sanitize_dock_status_text(raw.get("active_task_goal") or ""),
            pending_interaction_id=str(raw.get("pending_interaction_id") or ""),
            pending_interaction_type=str(raw.get("pending_interaction_type") or ""),
            pending_count=int(raw.get("pending_count", len(raw.get("pending_requests") or ())) or 0),
            pending_requests=tuple(raw.get("pending_requests") or ()),
            mic_status=str(raw.get("mic_status") or "OFF"),
            mic_capturing=bool(raw.get("mic_capturing", False)),
            mic_rms=float(raw.get("mic_rms", 0.0) or 0.0),
            voice_state=str(raw.get("voice_state") or "IDLE"),
            observation_paused=bool(raw.get("observation_paused", False)),
            emergency_stopped=bool(raw.get("emergency_stopped", False)),
            connected=bool(raw.get("connected", True)),
        )
        self._last_readiness: Dict[str, Any] = {}
        self._apply_snapshot(snap)
        if isinstance(raw.get("readiness"), dict):
            self._last_readiness = dict(raw["readiness"])
            if snap.connected and self._last_readiness.get("voice_initializing") and not self._last_readiness.get("voice_ready"):
                if snap.state == DockState.IDLE:
                    self.status_lbl.setText("Ready (voice loading...)")
                    self.status_lbl.adjustSize()
                self.mic_btn.setEnabled(False)
                self.mic_btn.setToolTip("Voice pipeline is initializing (Whisper NPU). Text commands work now.")
            elif snap.connected and self._last_readiness.get("voice_ready"):
                if self._dock_mic_active:
                    self.mic_btn.setToolTip("Waiting for Hey SAM (click to mute)")
                else:
                    self.mic_btn.setToolTip("Click to enable Hands-Free (Hey SAM)")
        if "pending_requests" in raw:
            self.set_pending_requests(list(raw.get("pending_requests") or ()), emergency_stopped=snap.emergency_stopped)

    def toggle_permission_centre(self) -> None:
        self.set_permission_centre_open(not self.perm_panel.isVisible())

    def set_permission_centre_open(self, open_flag: bool) -> None:
        self.perm_panel.setVisible(bool(open_flag))
        self.perm_chev.setIcon(_make_mono_icon("chevron_up" if open_flag else "chevron_down", "#CBD5E1" if open_flag else "#94A3B8"))
        # Closing panel NEVER dismisses or resolves any pending request!
        if self.layout() is not None:
            self.layout().activate()
        self.adjustSize()
        # Clamp expanded panel strictly inside current monitor work area
        cx, cy, _ = clamp_dock_to_work_area(self.x(), self.y(), self.width(), self.height(), list_qt_monitors())
        self.move(cx, cy)

    def set_pending_requests(self, items: List[Dict[str, Any]], *, emergency_stopped: bool = False) -> None:
        from contracts.dock import merge_pending_request_snapshots
        merged = merge_pending_request_snapshots(
            self._pending_items, items, resolved_ids=list(self._resolved_request_ids),
        )
        self._pending_items = merged
        count = len(merged)

        # Deduplicated arrival notice (never spam, never auto-expand panel!)
        for it in merged:
            rid = str(it.get("request_id") or "")
            if rid and rid not in self._announced_request_ids:
                self._announced_request_ids.add(rid)

        # Shield icon + amber numeric badge
        if count > 0:
            self.perm_btn.setIcon(_make_mono_icon("shield", "#F59E0B"))
            self.perm_btn.setToolTip(f"{count} pending request{'s' if count != 1 else ''}")
            self.perm_badge.setText(str(min(99, count)))
            self.perm_badge.setVisible(True)
        else:
            self.perm_btn.setIcon(_make_mono_icon("shield", "#94A3B8"))
            self.perm_btn.setToolTip("No pending requests")
            self.perm_badge.setVisible(False)

        self.perm_waiting_lbl.setText(f"{count} waiting")
        self.perm_estop_banner.setVisible(bool(emergency_stopped))

        # Rebuild card widgets cleanly
        while self.perm_cards_layout.count() > 0:
            child = self.perm_cards_layout.takeAt(0)
            w = child.widget()
            if w is not None and w is not self.perm_empty_lbl:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        if count == 0:
            self.perm_empty_lbl.setVisible(True)
            self.perm_cards_layout.addWidget(self.perm_empty_lbl)
        else:
            self.perm_empty_lbl.setVisible(False)
            for it in merged:
                card = _PendingRequestCard(it, emergency_stopped=emergency_stopped, parent=self.perm_cards_host)
                card.action_clicked.connect(self._on_pending_card_action)
                self.perm_cards_layout.addWidget(card)

        self.perm_cards_host.adjustSize()
        self.perm_scroll.setMinimumHeight(min(540, max(72, self.perm_cards_host.sizeHint().height() + 8)))
        self.pill.adjustSize()
        if self.layout() is not None:
            self.layout().activate()
        self.adjustSize()

    def _on_pending_card_action(self, item: Dict[str, Any], decision: str) -> None:
        self.perm_err_lbl.setVisible(False)
        rid = str(item.get("request_id") or "")
        if self._client is None:
            return
        res = self._client.post_json("/api/dock/pending-requests/resolve", {
            "request_id": rid,
            "source_store": str(item.get("source_store") or ""),
            "decision": decision,
            "task_id": str(item.get("task_id") or ""),
            "session_id": str(item.get("session_id") or ""),
            "state_revision": int(item.get("state_revision") or 1),
        })
        if res and res.get("success"):
            self._resolved_request_ids.add(rid)
            remaining = [it for it in self._pending_items if str(it.get("request_id") or "") != rid]
            self.set_pending_requests(remaining, emergency_stopped=self._snapshot.emergency_stopped)
        else:
            err = str((res or {}).get("message") or (res or {}).get("error_code") or "Resolution failed; request remains pending.")
            self.perm_err_lbl.setText(sanitize_dock_status_text(err, max_len=120))
            self.perm_err_lbl.setVisible(True)
            # Re-render cards so buttons reflect authoritative backend state
            self.set_pending_requests(self._pending_items, emergency_stopped=self._snapshot.emergency_stopped)

    def _apply_snapshot(self, snap: DockStatusSnapshot) -> None:
        self._snapshot = snap
        if self._annotation_overlay is not None and (
            snap.emergency_stopped
            or snap.observation_paused
            or snap.state in (
                DockState.WAITING_FOR_USER,
                DockState.OBSERVATION_PAUSED,
                DockState.COMPLETED,
                DockState.FAILED,
                DockState.CANCELLED,
                DockState.EMERGENCY_STOPPED,
                DockState.DISCONNECTED,
            )
        ):
            self._annotation_overlay.clear_all(f"state_{snap.state.value.lower()}")
        col = DOCK_STATE_COLORS.get(snap.state, "#60A5FA")
        self.orb.set_state(snap.state)
        self.status_lbl.setText(snap.label)
        self.status_lbl.setStyleSheet(f"color: {col}; font-family: 'Segoe UI'; font-size: 13px; font-weight: 600;")
        self.status_lbl.adjustSize()
        self.status_lbl.setMinimumWidth(self.status_lbl.sizeHint().width())

        # Never show fake listening waveform when mic disabled/denied/unavailable!
        show_wave = bool((snap.mic_capturing and snap.state == DockState.LISTENING) or snap.state == DockState.SPEAKING)
        self.waveform.set_level(snap.mic_rms if snap.mic_capturing else 0.0, active=show_wave, color_hex=col)

        mic_avail = snap.mic_status.upper() not in ("DENIED", "UNAVAILABLE", "ERROR")
        self.mic_btn.setEnabled(mic_avail and snap.connected)
        is_muted = (not snap.mic_capturing and snap.mic_status.upper() in ("MUTED", "DENIED", "UNAVAILABLE", "ERROR"))
        self.mic_btn.setIcon(_make_mono_icon("mic_muted" if is_muted else "mic", "#64748B" if is_muted else "#60A5FA"))

        # Contextual status card visibility
        show_card = bool(
            self._prefs.show_status_card
            and (snap.detail or snap.state in (DockState.WAITING_FOR_USER, DockState.COMPLETED, DockState.FAILED, DockState.EMERGENCY_STOPPED))
        )
        self.status_card.setVisible(show_card)
        if show_card:
            self.card_title.setText(snap.label)
            self.card_detail.setText(snap.detail or ("Action required in browser." if snap.state == DockState.WAITING_FOR_USER else ""))
            is_ho = (snap.state == DockState.WAITING_FOR_USER)
            for b in (self.bring_btn, self.resume_btn, self.cancel_ho_btn):
                b.setVisible(is_ho)
        self.pill.adjustSize()
        if self.layout() is not None:
            self.layout().activate()
        self.adjustSize()

    def _tick_visuals(self) -> None:
        try:
            if self._snapshot.state in (DockState.LISTENING, DockState.SPEAKING, DockState.THINKING, DockState.EXECUTING, DockState.PLANNING):
                self.orb.set_state(self._snapshot.state)
            if self._snapshot.mic_capturing and self._snapshot.state == DockState.LISTENING:
                self.waveform.set_level(self._snapshot.mic_rms, active=True, color_hex=DOCK_STATE_COLORS[DockState.LISTENING])
        except KeyboardInterrupt:
            QtWidgets.QApplication.quit()


def main() -> int:
    ap = argparse.ArgumentParser(description="SAM Phase V3-A Floating Desktop Dock")
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--token", default="")
    ap.add_argument("--dashboard-url", default="http://127.0.0.1:5173")
    args = ap.parse_args()

    app = QtWidgets.QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    client = DockBackendClient(base_url=args.url, token=args.token)
    prefs = DockPreferences(dashboard_url=args.dashboard_url)
    win = FloatingDockWindow(client=client, prefs=prefs, on_quit_sam=app.quit)
    win.show()
    client.start()
    try:
        return app.exec()
    finally:
        client.stop()


if __name__ == "__main__":
    raise SystemExit(main())
