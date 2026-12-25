"""Independent Transparent Click-Through Windows SAM Virtual Cursor Overlay (WP3–WP5).

Implements a passive Win32 layered overlay (`WS_EX_LAYERED | WS_EX_TRANSPARENT |
WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW`) rendered via per-pixel
premultiplied RGBA GDI bitmaps (`PIL.Image` + `UpdateLayeredWindow`).

Guarantees:
- Never injects DOM nodes into inspected pages.
- Never calls SetCursorPos() or moves the user's physical OS cursor.
- Never steals keyboard/foreground focus (WS_EX_NOACTIVATE + SW_SHOWNOACTIVATE).
- Never intercepts pointer events (WS_EX_TRANSPARENT + WM_NCHITTEST -> HTTRANSPARENT).
- Runs animation & rendering exclusively on a dedicated Win32 thread; coalesces stale
  frames immediately if execution advances and cleans up GDI/HWND handles on clear/shutdown.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import math
import os
import queue
import sys
import threading
import time
from typing import Any, Dict, Optional, Tuple

from contracts.visualization import (
    ExecutionVisualizationEvent,
    IVisualizationBackend,
    VisualizationActionState,
    VisualizationPreferences,
)
from logs.logger import logger

try:
    from PIL import Image, ImageDraw, ImageFont
    HAS_PIL = True
except Exception:
    HAS_PIL = False
    Image = None  # type: ignore
    ImageDraw = None  # type: ignore
    ImageFont = None  # type: ignore

# Win32 constants
_WS_POPUP = 0x80000000
_WS_EX_LAYERED = 0x00080000
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOPMOST = 0x00000008
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_NOACTIVATE = 0x08000000
_SW_SHOWNOACTIVATE = 4
_SW_HIDE = 0
_WM_NCHITTEST = 0x0084
_HTTRANSPARENT = -1
_ULW_ALPHA = 0x00000002
_AC_SRC_OVER = 0x00
_AC_SRC_ALPHA = 0x01
_BI_RGB = 0
_DIB_RGB_COLORS = 0
_WDA_NONE = 0x00000000
_WDA_EXCLUDEFROMCAPTURE = 0x00000011

if sys.platform == "win32":
    LRESULT = ctypes.c_ssize_t
    _WNDPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t)

    class _POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    class _SIZE(ctypes.Structure):
        _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]

    class _BLENDFUNCTION(ctypes.Structure):
        _fields_ = [
            ("BlendOp", ctypes.c_ubyte),
            ("BlendFlags", ctypes.c_ubyte),
            ("SourceConstantAlpha", ctypes.c_ubyte),
            ("AlphaFormat", ctypes.c_ubyte),
        ]

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", ctypes.c_uint32),
            ("biWidth", ctypes.c_int32),
            ("biHeight", ctypes.c_int32),
            ("biPlanes", ctypes.c_uint16),
            ("biBitCount", ctypes.c_uint16),
            ("biCompression", ctypes.c_uint32),
            ("biSizeImage", ctypes.c_uint32),
            ("biXPelsPerMeter", ctypes.c_int32),
            ("biYPelsPerMeter", ctypes.c_int32),
            ("biClrUsed", ctypes.c_uint32),
            ("biClrImportant", ctypes.c_uint32),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", ctypes.c_uint32 * 3)]

    class _WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", ctypes.c_uint),
            ("style", ctypes.c_uint),
            ("lpfnWndProc", _WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", ctypes.c_void_p),
            ("hIcon", ctypes.c_void_p),
            ("hCursor", ctypes.c_void_p),
            ("hbrBackground", ctypes.c_void_p),
            ("lpszMenuName", ctypes.c_wchar_p),
            ("lpszClassName", ctypes.c_wchar_p),
            ("hIconSm", ctypes.c_void_p),
        ]

    class _MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", ctypes.c_void_p),
            ("message", ctypes.c_uint),
            ("wParam", ctypes.c_size_t),
            ("lParam", ctypes.c_ssize_t),
            ("time", ctypes.c_uint32),
            ("pt", _POINT),
        ]


def _get_host_window_rect(hwnd: int) -> Optional[Tuple[int, int, int, int]]:
    """Returns `(left, top, right, bottom)` for a live non-minimized Win32 HWND."""
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        u32 = ctypes.windll.user32
        if not u32.IsWindow(ctypes.c_void_p(hwnd)):
            return None
        if u32.IsIconic(ctypes.c_void_p(hwnd)) or not u32.IsWindowVisible(ctypes.c_void_p(hwnd)):
            return None
        rect = wt.RECT()
        if not u32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rect)):
            return None
        if rect.right <= rect.left or rect.bottom <= rect.top:
            return None
        return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    except Exception:
        return None


def _draw_sam_cursor_bitmap(
    *,
    width: int,
    height: int,
    prefs: VisualizationPreferences,
    event: ExecutionVisualizationEvent,
    cursor_x: Optional[float],
    cursor_y: Optional[float],
    box_rect: Optional[Tuple[int, int, int, int]],
    ripple_progress: Optional[float],
) -> Optional[Any]:
    """Draws one transparent RGBA frame containing outline, click ripple, SAM blue cursor & pill."""
    if not HAS_PIL or width <= 4 or height <= 4:
        return None

    img = Image.new("RGBA", (int(width), int(height)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img, "RGBA")

    state = event.state
    is_failed = (state == VisualizationActionState.FAILED or event.status == "failed")
    is_attn = (state == VisualizationActionState.ATTENTION_REQUIRED or event.status == "blocked")

    # Palette selection (always distinct SAM Blue for normal execution; Crimson for failure; Amber for attention)
    if is_failed:
        primary_rgb = (220, 38, 38)      # Red-600
        fill_rgba = (220, 38, 38, 36)
        pill_bg = (127, 29, 29, 232)
    elif is_attn:
        primary_rgb = (217, 119, 6)      # Amber-600
        fill_rgba = (245, 158, 11, 42)
        pill_bg = (120, 53, 15, 235)
    else:
        primary_rgb = (37, 99, 235)      # SAM Blue-600
        fill_rgba = (59, 130, 246, 36)
        pill_bg = (15, 23, 42, 232)

    # 1. Active element highlight outline
    if prefs.highlights_enabled and box_rect is not None:
        bx, by, bw, bh = box_rect
        x0 = max(2, min(width - 6, int(bx)))
        y0 = max(2, min(height - 6, int(by)))
        x1 = max(x0 + 4, min(width - 2, int(bx + bw)))
        y1 = max(y0 + 4, min(height - 2, int(by + bh)))
        draw.rounded_rectangle([x0 - 2, y0 - 2, x1 + 2, y1 + 2], radius=6, fill=fill_rgba, outline=(*primary_rgb, 235), width=2)

    # 2. Coordinate-backed click ripple & blue SAM virtual cursor
    has_pt = prefs.cursor_enabled and cursor_x is not None and cursor_y is not None
    if has_pt:
        px = max(6.0, min(float(width - 14), float(cursor_x)))
        py = max(6.0, min(float(height - 14), float(cursor_y)))

        if ripple_progress is not None and 0.0 <= ripple_progress <= 1.0:
            rr = 8.0 + 20.0 * ripple_progress
            r_alpha = int(max(25, 220 * (1.0 - ripple_progress * 0.85)))
            draw.ellipse([px - rr, py - rr, px + rr, py + rr], outline=(*primary_rgb, r_alpha), width=3)

        # Crisp blue cursor arrow polygon with white outline + dark drop shadow
        arrow_pts = [
            (px, py),
            (px, py + 23),
            (px + 6, py + 17),
            (px + 10, py + 26),
            (px + 13, py + 24),
            (px + 9, py + 15),
            (px + 17, py + 15),
        ]
        shadow_pts = [(ax + 2, ay + 2) for (ax, ay) in arrow_pts]
        draw.polygon(shadow_pts, fill=(0, 0, 0, 95))
        draw.polygon(arrow_pts, fill=(*primary_rgb, 255), outline=(255, 255, 255, 255))

        # Blue "SAM" chip + optional concise action description
        badge_txt = "SAM"
        if prefs.labels_enabled and event.action_label:
            desc = f"{event.action_label} · {event.target_label}" if event.target_label else event.action_label
            badge_txt = f"SAM  {desc}"
        font = ImageFont.load_default()
        tb = draw.textbbox((0, 0), badge_txt, font=font)
        tw = (tb[2] - tb[0]) + 16
        th = (tb[3] - tb[1]) + 10
        bx0 = min(max(6, int(px + 16)), max(6, width - tw - 8))
        by0 = min(max(6, int(py + 18)), max(6, height - th - 8))
        # Blue SAM tag dot inside dark pill
        draw.rounded_rectangle([bx0, by0, bx0 + tw, by0 + th], radius=6, fill=pill_bg, outline=(*primary_rgb, 240), width=2)
        draw.text((bx0 + 8, by0 + 5), badge_txt, fill=(241, 245, 249, 255), font=font)
    elif prefs.cursor_enabled or prefs.labels_enabled or is_attn or is_failed:
        # Non-coordinate / status-only capsule at top-right of browser window (never invent click coords)
        status_txt = "SAM"
        if prefs.labels_enabled and event.action_label:
            status_txt = f"SAM · {event.action_label}"
            if event.target_label:
                status_txt = f"{status_txt}: {event.target_label}"
        font = ImageFont.load_default()
        tb = draw.textbbox((0, 0), status_txt, font=font)
        tw = (tb[2] - tb[0]) + 22
        th = (tb[3] - tb[1]) + 12
        sx0 = max(12, width - tw - 22)
        sy0 = 46
        draw.rounded_rectangle([sx0, sy0, sx0 + tw, sy0 + th], radius=8, fill=pill_bg, outline=(*primary_rgb, 245), width=2)
        draw.ellipse([sx0 + 7, sy0 + th // 2 - 4, sx0 + 15, sy0 + th // 2 + 4], fill=(*primary_rgb, 255))
        draw.text((sx0 + 19, sy0 + 6), status_txt, fill=(248, 250, 252, 255), font=font)

    return img


class WindowsCursorOverlayBackend(IVisualizationBackend):
    """Layered Win32 GDI overlay + deterministic offscreen bitmap backend for SAM Virtual Cursor."""

    def __init__(self, *, allow_win32_window: Optional[bool] = None) -> None:
        if allow_win32_window is None:
            in_tests = os.getenv("TESTING") == "1" and os.getenv("SAM_ALLOW_WIN32_OVERLAY") != "1"
            self._allow_win32 = (sys.platform == "win32") and not in_tests
        else:
            self._allow_win32 = bool(allow_win32_window) and (sys.platform == "win32")

        self._lock = threading.Lock()
        self._prefs = VisualizationPreferences()
        self._cmd_queue: "queue.Queue[tuple[str, Any]]" = queue.Queue(maxsize=16)
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._hwnd: int = 0
        self._class_name = f"SAMVirtualCursorOverlay_{id(self)}"
        self._wndproc_ref = None
        self._cur_x: Optional[float] = None
        self._cur_y: Optional[float] = None
        self._last_task_id: str = ""
        self._last_tab_id: str = ""
        self._last_bitmap: Optional[Any] = None
        self._frames_rendered: int = 0
        self._ripples_rendered: int = 0
        self._window_visible: bool = False
        self._capture_excluded: bool = False
        self._capture_affinity_attempted: bool = False
        self._capture_suppressed: bool = False

    def _ensure_started(self) -> None:
        if self._stop_event.is_set():
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run_loop, name="SAMCursorOverlayThread", daemon=True)
        self._thread.start()

    def _enqueue(self, kind: str, payload: Any) -> None:
        self._ensure_started()
        if self._cmd_queue.full():
            try:
                self._cmd_queue.get_nowait()
            except queue.Empty:
                pass
        try:
            self._cmd_queue.put_nowait((kind, payload))
        except queue.Full:
            pass

    def emit(self, event: ExecutionVisualizationEvent, prefs: VisualizationPreferences) -> None:
        with self._lock:
            self._prefs = prefs
        if prefs.performance_mode or (not prefs.show_virtual_cursor and not prefs.highlight_active_elements and not prefs.show_action_descriptions):
            self.clear(reason="disabled")
            return
        self._enqueue("render", (event, prefs))

    def clear(self, task_id: Optional[str] = None, reason: str = "") -> None:
        self._enqueue("clear", (task_id, reason))

    def update_preferences(self, prefs: VisualizationPreferences) -> None:
        with self._lock:
            self._prefs = prefs
        if prefs.performance_mode or (not prefs.show_virtual_cursor and not prefs.highlight_active_elements):
            self.clear(reason="prefs_off")

    def shutdown(self) -> None:
        self._stop_event.set()
        try:
            self._cmd_queue.put_nowait(("shutdown", None))
        except Exception:
            pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def get_last_rendered_image(self) -> Optional[Any]:
        with self._lock:
            return self._last_bitmap.copy() if self._last_bitmap is not None else None

    def set_capture_suppression(self, suppressed: bool) -> None:
        """Fallback overlay suppression during screen grabs if WDA_EXCLUDEFROMCAPTURE is unavailable."""
        sup_b = bool(suppressed)
        with self._lock:
            self._capture_suppressed = sup_b
        if sup_b:
            self._enqueue("clear", (None, "capture_suppression"))

    def get_metrics(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "frames_rendered": self._frames_rendered,
                "ripples_rendered": self._ripples_rendered,
                "window_visible": self._window_visible,
                "cursor_pos": (self._cur_x, self._cur_y),
                "allow_win32": self._allow_win32,
                "hwnd": int(self._hwnd or 0),
                "capture_excluded": self._capture_excluded,
                "capture_affinity_attempted": self._capture_affinity_attempted,
                "capture_suppressed": self._capture_suppressed,
            }

    def _create_win32_window(self) -> int:
        if not self._allow_win32 or sys.platform != "win32":
            return 0
        try:
            u32 = ctypes.windll.user32
            k32 = ctypes.windll.kernel32
            k32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
            k32.GetModuleHandleW.restype = ctypes.c_void_p
            u32.DefWindowProcW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
            u32.DefWindowProcW.restype = ctypes.c_ssize_t
            u32.RegisterClassExW.argtypes = [ctypes.c_void_p]
            u32.RegisterClassExW.restype = wt.ATOM
            u32.CreateWindowExW.argtypes = [
                wt.DWORD,
                ctypes.c_wchar_p,
                ctypes.c_wchar_p,
                wt.DWORD,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
            ]
            u32.CreateWindowExW.restype = ctypes.c_void_p
            h_inst = k32.GetModuleHandleW(None)

            def _wnd_proc(hwnd, msg, wp, lp):
                if msg == _WM_NCHITTEST:
                    return _HTTRANSPARENT
                return u32.DefWindowProcW(hwnd, msg, wp, lp)

            self._wndproc_ref = _WNDPROC(_wnd_proc)
            wc = _WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = h_inst
            wc.lpszClassName = self._class_name
            u32.RegisterClassExW(ctypes.byref(wc))

            ex_style = _WS_EX_LAYERED | _WS_EX_TRANSPARENT | _WS_EX_TOPMOST | _WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE
            hwnd = u32.CreateWindowExW(
                ex_style,
                self._class_name,
                "SAM Virtual Cursor",
                _WS_POPUP,
                0,
                0,
                100,
                100,
                None,
                None,
                h_inst,
                None,
            )
            hwnd_val = int(hwnd or 0)
            if hwnd_val:
                try:
                    u32.SetWindowDisplayAffinity.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
                    u32.SetWindowDisplayAffinity.restype = wt.BOOL
                    ok_aff = bool(
                        u32.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd_val), _WDA_EXCLUDEFROMCAPTURE)
                    )
                    with self._lock:
                        self._capture_affinity_attempted = True
                        self._capture_excluded = ok_aff
                    if not ok_aff:
                        logger.warning(
                            "[VIRTUAL_CURSOR] SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE) returned False; fallback suppression available."
                        )
                except Exception as aff_exc:
                    with self._lock:
                        self._capture_affinity_attempted = True
                        self._capture_excluded = False
                    logger.debug(f"[VIRTUAL_CURSOR] SetWindowDisplayAffinity skipped: {aff_exc}")
            return hwnd_val
        except Exception as exc:
            logger.debug(f"[VIRTUAL_CURSOR] Win32 overlay init skipped: {exc}")
            return 0

    def _blit_win32(self, img: Any, win_x: int, win_y: int) -> None:
        if not self._hwnd or sys.platform != "win32" or img is None:
            return
        with self._lock:
            if self._capture_suppressed:
                return
        u32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        w, h = img.size
        if w <= 0 or h <= 0:
            return
        premult_bytes = img.convert("RGBa").tobytes("raw", "BGRa")
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # Top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = _BI_RGB

        screen_dc = u32.GetDC(None)
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        bits_ptr = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(screen_dc, ctypes.byref(bmi), _DIB_RGB_COLORS, ctypes.byref(bits_ptr), None, 0)
        if not hbmp or not bits_ptr.value:
            if hbmp:
                gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(mem_dc)
            u32.ReleaseDC(None, screen_dc)
            return
        old_bmp = gdi32.SelectObject(mem_dc, hbmp)
        try:
            ctypes.memmove(bits_ptr.value, premult_bytes, len(premult_bytes))
            pt_dst = _POINT(int(win_x), int(win_y))
            sz_win = _SIZE(w, h)
            pt_src = _POINT(0, 0)
            blend = _BLENDFUNCTION(_AC_SRC_OVER, 0, 255, _AC_SRC_ALPHA)
            u32.UpdateLayeredWindow(
                ctypes.c_void_p(self._hwnd),
                ctypes.c_void_p(screen_dc),
                ctypes.byref(pt_dst),
                ctypes.byref(sz_win),
                ctypes.c_void_p(mem_dc),
                ctypes.byref(pt_src),
                0,
                ctypes.byref(blend),
                _ULW_ALPHA,
            )
            if not self._window_visible:
                u32.ShowWindow(ctypes.c_void_p(self._hwnd), _SW_SHOWNOACTIVATE)
                self._window_visible = True
        finally:
            gdi32.SelectObject(mem_dc, old_bmp)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(mem_dc)
            u32.ReleaseDC(None, screen_dc)

    def _hide_win32(self) -> None:
        if self._hwnd and sys.platform == "win32":
            try:
                ctypes.windll.user32.ShowWindow(ctypes.c_void_p(self._hwnd), _SW_HIDE)
            except Exception:
                pass
        with self._lock:
            self._window_visible = False

    def _destroy_win32(self) -> None:
        if self._hwnd and sys.platform == "win32":
            try:
                ctypes.windll.user32.DestroyWindow(ctypes.c_void_p(self._hwnd))
            except Exception:
                pass
            self._hwnd = 0
        with self._lock:
            self._window_visible = False

    def _pump_win32_messages(self) -> None:
        if not self._hwnd or sys.platform != "win32":
            return
        u32 = ctypes.windll.user32
        msg = _MSG()
        while u32.PeekMessageW(ctypes.byref(msg), ctypes.c_void_p(self._hwnd), 0, 0, 1):
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))

    def _render_event_sequence(self, event: ExecutionVisualizationEvent, prefs: VisualizationPreferences) -> None:
        if event.tab_id and self._last_tab_id and event.tab_id != self._last_tab_id:
            self._cur_x = None
            self._cur_y = None
        self._last_task_id = event.task_id
        self._last_tab_id = event.tab_id

        host_rect = _get_host_window_rect(event.target_hwnd) if event.target_hwnd else None
        if event.target_hwnd and self._allow_win32 and host_rect is None:
            # Target Chrome window is minimized/closed/hidden -> never linger floating overlay
            self._hide_win32()
            return

        if host_rect is not None:
            wl, wt, wr, wb = host_rect
            canvas_w = max(240, wr - wl)
            canvas_h = max(180, wb - wt)
            win_ox, win_oy = wl, wt
        elif event.bounds is not None:
            canvas_w = max(240, int(event.bounds.window_width or event.bounds.viewport_width or 1280))
            canvas_h = max(180, int(event.bounds.window_height or event.bounds.viewport_height or 800))
            win_ox = int(event.bounds.window_x or 0)
            win_oy = int(event.bounds.window_y or 0)
        else:
            canvas_w, canvas_h, win_ox, win_oy = 1280, 800, 0, 0

        local_box: Optional[Tuple[int, int, int, int]] = None
        tgt_cx: Optional[float] = None
        tgt_cy: Optional[float] = None

        if event.is_coordinate_backed and event.bounds is not None:
            sx, sy, sw, sh, scx, scy = event.bounds.to_screen_rect(host_win_rect=host_rect)
            lx = sx - win_ox
            ly = sy - win_oy
            local_cx = float(scx - win_ox)
            local_cy = float(scy - win_oy)
            if 0 <= local_cx <= canvas_w and 0 <= local_cy <= canvas_h:
                local_box = (lx, ly, sw, sh)
                tgt_cx = local_cx
                tgt_cy = local_cy

        # Smooth non-blocking movement & click ripple exclusively on overlay thread; preempted if new event queued
        steps = 6 if (tgt_cx is not None and self._cur_x is not None) else 1
        start_x = self._cur_x if self._cur_x is not None else (tgt_cx if tgt_cx is not None else canvas_w - 140.0)
        start_y = self._cur_y if self._cur_y is not None else (tgt_cy if tgt_cy is not None else 60.0)

        is_click_ripple = bool(
            tgt_cx is not None
            and event.state in (VisualizationActionState.CLICKING, VisualizationActionState.SELECTING)
            and event.status in ("executing", "succeeded")
        )

        for i in range(1, steps + 1):
            if self._stop_event.is_set() or (i > 1 and not self._cmd_queue.empty()):
                return
            t = i / float(steps)
            ease = 1.0 - math.pow(1.0 - t, 3)
            px = (start_x + (tgt_cx - start_x) * ease) if tgt_cx is not None else None
            py = (start_y + (tgt_cy - start_y) * ease) if tgt_cy is not None else None
            rip = (t if is_click_ripple else None)
            frame = _draw_sam_cursor_bitmap(
                width=canvas_w,
                height=canvas_h,
                prefs=prefs,
                event=event,
                cursor_x=px,
                cursor_y=py,
                box_rect=local_box,
                ripple_progress=rip,
            )
            if frame is not None:
                with self._lock:
                    self._last_bitmap = frame
                    self._frames_rendered += 1
                    if rip is not None and i == steps:
                        self._ripples_rendered += 1
                if self._hwnd:
                    self._blit_win32(frame, win_ox, win_oy)
                    self._pump_win32_messages()
            if i < steps:
                time.sleep(0.012)

        if tgt_cx is not None and tgt_cy is not None:
            self._cur_x = tgt_cx
            self._cur_y = tgt_cy

    def wait_idle(self, timeout: float = 1.5) -> None:
        """Waits briefly for pending background render commands to drain (for deterministic tests)."""
        deadline = time.time() + max(0.05, float(timeout))
        while time.time() < deadline:
            if self._cmd_queue.empty() and self.get_last_rendered_image() is not None:
                time.sleep(0.03)
                if self._cmd_queue.empty():
                    return
            time.sleep(0.02)

    def _run_loop(self) -> None:
        if self._allow_win32:
            self._hwnd = self._create_win32_window()
        try:
            while not self._stop_event.is_set():
                self._pump_win32_messages()
                try:
                    kind, payload = self._cmd_queue.get(timeout=0.08)
                except queue.Empty:
                    continue
                if kind == "shutdown":
                    break
                if kind == "clear":
                    task_id, _ = payload
                    if not task_id or not self._last_task_id or task_id == self._last_task_id:
                        self._cur_x = None
                        self._cur_y = None
                        self._hide_win32()
                        with self._lock:
                            self._last_bitmap = None
                elif kind == "render":
                    evt, prefs = payload
                    # Coalesce if a newer command already arrived
                    while True:
                        try:
                            n_kind, n_payload = self._cmd_queue.get_nowait()
                            if n_kind == "shutdown":
                                return
                            if n_kind == "clear":
                                self._hide_win32()
                                evt = None
                                break
                            evt, prefs = n_payload
                        except queue.Empty:
                            break
                    if evt is not None:
                        self._render_event_sequence(evt, prefs)
        finally:
            self._destroy_win32()


__all__ = ["WindowsCursorOverlayBackend"]
