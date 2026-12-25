"""Independent CaptureBackend abstraction with MSS & scoped Win32 Window capture.

Guarantees:
- Thread-owned MSS capture handles (`threading.local()` + tracked cleanup on `close()`).
- Window-scoped authorization NEVER falls back to unrestricted monitor screenshots.
- Minimized windows, protected/all-black frames, secure desktop locks, and unsupported
  environments return explicit unavailable `FrameAcquisitionResult` failures.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import sys
import threading
import time
from abc import ABC, abstractmethod
from typing import List, Optional, Tuple

import numpy as np
from PIL import Image

from contracts.perception import (
    CaptureFailureReason,
    CaptureGeometry,
    CaptureScope,
    CaptureScopeKind,
    FrameAcquisitionResult,
)
from perception.privacy import (
    WindowSurfaceInfo,
    is_win32_screen_locked_or_secure_desktop,
)


def _is_black_or_uniform_frame(img: Image.Image) -> bool:
    """Detect all-black / protected blank capture frames without blocking."""
    try:
        thumb = img.convert("L").resize((48, 30), Image.Resampling.NEAREST)
        arr = np.asarray(thumb, dtype=np.uint8)
        # Black/empty surface: max pixel <= 4 and mean <= 1.5
        return bool(arr.max() <= 4 and float(arr.mean()) <= 1.5)
    except Exception:
        return False


def _get_win32_dpi_scale(hwnd: int = 0) -> float:
    if sys.platform != "win32":
        return 1.0
    try:
        u32 = ctypes.windll.user32
        if hwnd and hasattr(u32, "GetDpiForWindow"):
            dpi = u32.GetDpiForWindow(ctypes.c_void_p(hwnd))
            if dpi and dpi > 0:
                return float(dpi) / 96.0
        if hasattr(u32, "GetDpiForSystem"):
            dpi = u32.GetDpiForSystem()
            if dpi and dpi > 0:
                return float(dpi) / 96.0
    except Exception:
        pass
    return 1.0


def inspect_win32_window(hwnd: int) -> Optional[WindowSurfaceInfo]:
    """Read-only inspection of one Win32 HWND (pid, exe, title, rect, minimized state)."""
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        import win32api
        import win32con
        import win32gui
        import win32process

        if not win32gui.IsWindow(hwnd):
            return None
        is_vis = bool(win32gui.IsWindowVisible(hwnd))
        is_min = bool(win32gui.IsIconic(hwnd))
        title = ""
        try:
            title = (win32gui.GetWindowText(hwnd) or "").strip()
        except Exception:
            pass
        pid = 0
        app_name = ""
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid:
                handle = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                try:
                    exe = win32process.GetModuleFileNameEx(handle, 0)
                    app_name = os.path.basename(exe or "").strip()
                finally:
                    win32api.CloseHandle(handle)
        except Exception:
            pass
        rect = None
        try:
            l, t, r, b = win32gui.GetWindowRect(hwnd)
            rect = (int(l), int(t), int(r), int(b))
        except Exception:
            pass
        return WindowSurfaceInfo(
            hwnd=int(hwnd),
            pid=int(pid),
            app_name=app_name,
            window_title=title,
            rect=rect,
            is_visible=is_vis,
            is_minimized=is_min,
            is_screen_locked=False,
        )
    except Exception:
        return None


def inspect_foreground_surface() -> Optional[WindowSurfaceInfo]:
    """Immediately inspect the active Win32 foreground window (independent of 1s polls)."""
    if sys.platform != "win32":
        return None
    if is_win32_screen_locked_or_secure_desktop():
        return WindowSurfaceInfo(
            hwnd=0, pid=0, app_name="lockapp.exe", window_title="Windows Lock Screen", is_screen_locked=True
        )
    try:
        import win32gui
        hwnd = int(win32gui.GetForegroundWindow() or 0)
        if not hwnd:
            return WindowSurfaceInfo(hwnd=0, pid=0, app_name="", window_title="", is_visible=False)
        return inspect_win32_window(hwnd)
    except Exception:
        return None


def enumerate_visible_windows(limit: int = 32) -> List[WindowSurfaceInfo]:
    """Enumerate visible top-level windows in Z-order for overlap privacy checks."""
    if sys.platform != "win32":
        return []
    out: List[WindowSurfaceInfo] = []
    try:
        import win32gui

        def _cb(hwnd: int, _ctx: object) -> bool:
            if len(out) >= limit:
                return False
            if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                return True
            info = inspect_win32_window(hwnd)
            if info and info.rect:
                w = info.rect[2] - info.rect[0]
                h = info.rect[3] - info.rect[1]
                if w > 12 and h > 12 and (info.app_name or info.window_title):
                    out.append(info)
            return True

        win32gui.EnumWindows(_cb, None)
    except Exception:
        pass
    return out


class CaptureBackend(ABC):
    """Abstract local screen/window capture backend."""

    backend_name: str = "abstract"

    @abstractmethod
    def is_available(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    def open_scope(self, scope: CaptureScope) -> Tuple[bool, CaptureFailureReason, str]:
        raise NotImplementedError

    @abstractmethod
    def query_geometry(self, scope: CaptureScope) -> Optional[CaptureGeometry]:
        raise NotImplementedError

    @abstractmethod
    def grab(self, scope: CaptureScope) -> FrameAcquisitionResult:
        raise NotImplementedError

    @abstractmethod
    def close(self) -> None:
        raise NotImplementedError


def _grab_win32_printwindow(hwnd: int) -> Tuple[Optional[Image.Image], CaptureFailureReason, str]:
    """Capture an isolated window via Win32 PrintWindow(PW_RENDERFULLCONTENT).

    Does NOT fall back to desktop monitor grabbing so occluded/background or protected
    windows cannot leak surrounding pixels.
    """
    if sys.platform != "win32":
        return None, CaptureFailureReason.BACKEND_UNSUPPORTED, "PrintWindow requires Win32"
    try:
        import win32gui
        import win32ui

        if not win32gui.IsWindow(hwnd):
            return None, CaptureFailureReason.SCOPE_UNAVAILABLE, "Target window no longer exists"
        if win32gui.IsIconic(hwnd):
            return None, CaptureFailureReason.MINIMIZED_WINDOW, "Target window is minimized"

        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        width = right - left
        height = bottom - top
        if width <= 8 or height <= 8:
            return None, CaptureFailureReason.SCOPE_UNAVAILABLE, f"Invalid window bounds ({width}x{height})"

        hwnd_dc = win32gui.GetWindowDC(hwnd)
        if not hwnd_dc:
            return None, CaptureFailureReason.BACKEND_ERROR, "GetWindowDC failed"

        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        try:
            bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
            save_dc.SelectObject(bitmap)
            # PW_RENDERFULLCONTENT = 2 (renders DWM / Chrome / Electron content reliably)
            res = ctypes.windll.user32.PrintWindow(ctypes.c_void_p(hwnd), save_dc.GetSafeHdc(), 2)
            if not res:
                # Fallback flag 0 within PrintWindow ONLY (still isolated to hwnd DC)
                res = ctypes.windll.user32.PrintWindow(ctypes.c_void_p(hwnd), save_dc.GetSafeHdc(), 0)
            if not res:
                return None, CaptureFailureReason.PROTECTED_CONTENT, "PrintWindow returned 0 (protected or unsupported surface)"

            bmpinfo = bitmap.GetInfo()
            bmpstr = bitmap.GetBitmapBits(True)
            img = Image.frombuffer(
                "RGB",
                (bmpinfo["bmWidth"], bmpinfo["bmHeight"]),
                bmpstr,
                "raw",
                "BGRX",
                0,
                1,
            )
        finally:
            try:
                win32gui.DeleteObject(bitmap.GetHandle())
            except Exception:
                pass
            try:
                save_dc.DeleteDC()
            except Exception:
                pass
            try:
                mfc_dc.DeleteDC()
            except Exception:
                pass
            try:
                win32gui.ReleaseDC(hwnd, hwnd_dc)
            except Exception:
                pass

        if _is_black_or_uniform_frame(img):
            return None, CaptureFailureReason.BLACK_FRAME, "PrintWindow returned black/uniform frame (DRM or empty surface)"
        return img, CaptureFailureReason.NONE, ""
    except Exception as exc:
        return None, CaptureFailureReason.BACKEND_ERROR, str(exc)[:180]


class MssCaptureBackend(CaptureBackend):
    """Lightweight MSS monitor/region capturer paired with isolated Win32 PrintWindow for window scope."""

    backend_name: str = "mss"

    def __init__(self) -> None:
        self._tls = threading.local()
        self._handles_lock = threading.Lock()
        self._tracked_handles: List[Tuple[int, object]] = []
        self._closed = False

    def _get_thread_mss(self):
        with self._handles_lock:
            if self._closed:
                return None
        sct = getattr(self._tls, "sct", None)
        if sct is None:
            import mss
            sct = mss.mss()
            self._tls.sct = sct
            with self._handles_lock:
                self._tracked_handles.append((threading.get_ident(), sct))
        return sct

    def is_available(self) -> bool:
        try:
            import mss  # noqa: F401
            return not self._closed
        except Exception:
            return False

    def open_scope(self, scope: CaptureScope) -> Tuple[bool, CaptureFailureReason, str]:
        if self._closed:
            return False, CaptureFailureReason.DISABLED, "Backend closed"
        if is_win32_screen_locked_or_secure_desktop():
            return False, CaptureFailureReason.SECURE_DESKTOP, "Workstation locked or secure desktop active"
        if scope.kind == CaptureScopeKind.WINDOW:
            info = inspect_win32_window(scope.target_hwnd) if scope.target_hwnd else None
            if info is None:
                return False, CaptureFailureReason.SCOPE_UNAVAILABLE, "Window handle unavailable"
            if info.is_minimized:
                return False, CaptureFailureReason.MINIMIZED_WINDOW, "Window is minimized"
            return True, CaptureFailureReason.NONE, ""
        if scope.kind == CaptureScopeKind.MONITOR:
            geom = self.query_geometry(scope)
            if geom is None:
                return False, CaptureFailureReason.SCOPE_UNAVAILABLE, "Requested monitor unavailable"
            return True, CaptureFailureReason.NONE, ""
        if scope.kind == CaptureScopeKind.REGION:
            rb = scope.region_bounds
            if not rb or rb[2] <= 4 or rb[3] <= 4:
                return False, CaptureFailureReason.SCOPE_UNAVAILABLE, "Invalid region bounds"
            return True, CaptureFailureReason.NONE, ""
        return False, CaptureFailureReason.BACKEND_UNSUPPORTED, f"Unsupported scope {scope.kind}"

    def query_geometry(self, scope: CaptureScope) -> Optional[CaptureGeometry]:
        if self._closed:
            return None
        if scope.kind == CaptureScopeKind.WINDOW:
            info = inspect_win32_window(scope.target_hwnd)
            if info is None or info.rect is None:
                return None
            l, t, r, b = info.rect
            w = max(0, r - l)
            h = max(0, b - t)
            if w <= 0 or h <= 0:
                return None
            return CaptureGeometry(
                width=w,
                height=h,
                original_width=w,
                original_height=h,
                origin_x=l,
                origin_y=t,
                dpi_scale=_get_win32_dpi_scale(scope.target_hwnd),
            )
        if scope.kind == CaptureScopeKind.REGION and scope.region_bounds:
            x, y, w, h = scope.region_bounds
            return CaptureGeometry(
                width=w,
                height=h,
                original_width=w,
                original_height=h,
                origin_x=x,
                origin_y=y,
                dpi_scale=_get_win32_dpi_scale(0),
            )
        try:
            sct = self._get_thread_mss()
            if sct is None:
                return None
            idx = int(scope.monitor_index or 1)
            if idx < 1 or idx >= len(sct.monitors):
                return None
            mon = sct.monitors[idx]
            return CaptureGeometry(
                width=int(mon["width"]),
                height=int(mon["height"]),
                original_width=int(mon["width"]),
                original_height=int(mon["height"]),
                origin_x=int(mon["left"]),
                origin_y=int(mon["top"]),
                dpi_scale=_get_win32_dpi_scale(0),
                monitor_index=idx,
            )
        except Exception:
            return None

    def grab(self, scope: CaptureScope) -> FrameAcquisitionResult:
        t_start = time.monotonic()
        if self._closed:
            return FrameAcquisitionResult(
                available=False,
                failure_reason=CaptureFailureReason.DISABLED,
                error_detail="CaptureBackend closed",
                backend_name=self.backend_name,
                capture_start_monotonic=t_start,
                capture_finish_monotonic=time.monotonic(),
            )
        if is_win32_screen_locked_or_secure_desktop():
            return FrameAcquisitionResult(
                available=False,
                failure_reason=CaptureFailureReason.SECURE_DESKTOP,
                error_detail="Workstation locked or secure desktop active",
                backend_name=self.backend_name,
                capture_start_monotonic=t_start,
                capture_finish_monotonic=time.monotonic(),
            )

        if scope.kind == CaptureScopeKind.WINDOW:
            info = inspect_win32_window(scope.target_hwnd)
            if info is None or info.rect is None:
                return FrameAcquisitionResult(
                    available=False,
                    failure_reason=CaptureFailureReason.SCOPE_UNAVAILABLE,
                    error_detail="Target window missing",
                    backend_name="win32_printwindow",
                    capture_start_monotonic=t_start,
                    capture_finish_monotonic=time.monotonic(),
                )
            if info.is_minimized:
                return FrameAcquisitionResult(
                    available=False,
                    failure_reason=CaptureFailureReason.MINIMIZED_WINDOW,
                    error_detail="Target window minimized",
                    backend_name="win32_printwindow",
                    window_hwnd=info.hwnd,
                    window_pid=info.pid,
                    app_name=info.app_name,
                    window_title_raw=info.window_title,
                    capture_start_monotonic=t_start,
                    capture_finish_monotonic=time.monotonic(),
                )
            img, reason, detail = _grab_win32_printwindow(scope.target_hwnd)
            t_finish = time.monotonic()
            if img is None:
                return FrameAcquisitionResult(
                    available=False,
                    failure_reason=reason,
                    error_detail=detail,
                    backend_name="win32_printwindow",
                    window_hwnd=info.hwnd,
                    window_pid=info.pid,
                    app_name=info.app_name,
                    window_title_raw=info.window_title,
                    capture_start_monotonic=t_start,
                    capture_finish_monotonic=t_finish,
                )
            l, t, r, b = info.rect
            geom = CaptureGeometry(
                width=img.width,
                height=img.height,
                original_width=max(1, r - l),
                original_height=max(1, b - t),
                origin_x=l,
                origin_y=t,
                dpi_scale=_get_win32_dpi_scale(info.hwnd),
            )
            return FrameAcquisitionResult(
                available=True,
                failure_reason=CaptureFailureReason.NONE,
                backend_name="win32_printwindow",
                geometry=geom,
                capture_start_monotonic=t_start,
                capture_finish_monotonic=t_finish,
                window_hwnd=info.hwnd,
                window_pid=info.pid,
                app_name=info.app_name,
                window_title_raw=info.window_title,
                rgb_bytes=img.convert("RGB").tobytes(),
                image_width=img.width,
                image_height=img.height,
            )

        # Monitor or explicit Region via MSS (never grabs monitor when WINDOW requested)
        try:
            sct = self._get_thread_mss()
            if sct is None:
                raise RuntimeError("MSS handle unavailable")
            fg = inspect_foreground_surface()
            if scope.kind == CaptureScopeKind.REGION and scope.region_bounds:
                rx, ry, rw, rh = scope.region_bounds
                grab_box = {"left": int(rx), "top": int(ry), "width": int(rw), "height": int(rh)}
                mon_idx = scope.monitor_index
            else:
                mon_idx = int(scope.monitor_index or 1)
                if mon_idx < 1 or mon_idx >= len(sct.monitors):
                    return FrameAcquisitionResult(
                        available=False,
                        failure_reason=CaptureFailureReason.SCOPE_UNAVAILABLE,
                        error_detail=f"Monitor index {mon_idx} out of range (count={len(sct.monitors) - 1})",
                        backend_name=self.backend_name,
                        capture_start_monotonic=t_start,
                        capture_finish_monotonic=time.monotonic(),
                    )
                grab_box = sct.monitors[mon_idx]

            raw = sct.grab(grab_box)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            t_finish = time.monotonic()
            if _is_black_or_uniform_frame(img):
                return FrameAcquisitionResult(
                    available=False,
                    failure_reason=CaptureFailureReason.BLACK_FRAME,
                    error_detail="Captured monitor/region frame was blank/black",
                    backend_name=self.backend_name,
                    window_hwnd=fg.hwnd if fg else 0,
                    window_pid=fg.pid if fg else 0,
                    app_name=fg.app_name if fg else "",
                    window_title_raw=fg.window_title if fg else "",
                    capture_start_monotonic=t_start,
                    capture_finish_monotonic=t_finish,
                )
            geom = CaptureGeometry(
                width=img.width,
                height=img.height,
                original_width=img.width,
                original_height=img.height,
                origin_x=int(grab_box["left"]),
                origin_y=int(grab_box["top"]),
                dpi_scale=_get_win32_dpi_scale(fg.hwnd if fg else 0),
                monitor_index=mon_idx,
            )
            return FrameAcquisitionResult(
                available=True,
                failure_reason=CaptureFailureReason.NONE,
                backend_name=self.backend_name,
                geometry=geom,
                capture_start_monotonic=t_start,
                capture_finish_monotonic=t_finish,
                window_hwnd=fg.hwnd if fg else 0,
                window_pid=fg.pid if fg else 0,
                app_name=fg.app_name if fg else "",
                window_title_raw=fg.window_title if fg else "",
                rgb_bytes=img.tobytes(),
                image_width=img.width,
                image_height=img.height,
            )
        except Exception as exc:
            return FrameAcquisitionResult(
                available=False,
                failure_reason=CaptureFailureReason.BACKEND_ERROR,
                error_detail=str(exc)[:180],
                backend_name=self.backend_name,
                capture_start_monotonic=t_start,
                capture_finish_monotonic=time.monotonic(),
            )

    def close(self) -> None:
        cur_tid = threading.get_ident()
        with self._handles_lock:
            self._closed = True
            handles = list(self._tracked_handles)
            self._tracked_handles.clear()
        for tid, sct in handles:
            if tid == cur_tid:
                try:
                    sct.close()
                except Exception:
                    pass
        try:
            self._tls.sct = None
        except Exception:
            pass


class ScreenCaptureServiceCompatibilityBackend(CaptureBackend):
    """Compatibility wrapper over existing ScreenCaptureService (PIL.ImageGrab) for explicit fallback."""

    backend_name: str = "screen_capture_service"

    def __init__(self) -> None:
        self._closed = False

    def is_available(self) -> bool:
        return not self._closed

    def open_scope(self, scope: CaptureScope) -> Tuple[bool, CaptureFailureReason, str]:
        if self._closed:
            return False, CaptureFailureReason.DISABLED, "Backend closed"
        if scope.kind == CaptureScopeKind.WINDOW:
            return False, CaptureFailureReason.BACKEND_UNSUPPORTED, "Legacy ImageGrab backend does not enforce window isolation"
        return True, CaptureFailureReason.NONE, ""

    def query_geometry(self, scope: CaptureScope) -> Optional[CaptureGeometry]:
        if self._closed or scope.kind != CaptureScopeKind.REGION or not scope.region_bounds:
            return None
        x, y, w, h = scope.region_bounds
        return CaptureGeometry(width=w, height=h, original_width=w, original_height=h, origin_x=x, origin_y=y)

    def grab(self, scope: CaptureScope) -> FrameAcquisitionResult:
        t_start = time.monotonic()
        if scope.kind == CaptureScopeKind.WINDOW:
            return FrameAcquisitionResult(
                available=False,
                failure_reason=CaptureFailureReason.BACKEND_UNSUPPORTED,
                error_detail="Window isolation unsupported on ImageGrab compatibility backend",
                backend_name=self.backend_name,
                capture_start_monotonic=t_start,
                capture_finish_monotonic=time.monotonic(),
            )
        try:
            from services.screen_capture_service import ScreenCaptureService
            fg = inspect_foreground_surface()
            if scope.kind == CaptureScopeKind.REGION and scope.region_bounds:
                x, y, w, h = scope.region_bounds
                payload = ScreenCaptureService.capture_region((x, y, x + w, y + h))
            else:
                payload = ScreenCaptureService.capture_primary_monitor()
            img: Image.Image = payload["image"]
            t_finish = time.monotonic()
            return FrameAcquisitionResult(
                available=True,
                failure_reason=CaptureFailureReason.NONE,
                backend_name=self.backend_name,
                geometry=CaptureGeometry(width=img.width, height=img.height, original_width=img.width, original_height=img.height),
                capture_start_monotonic=t_start,
                capture_finish_monotonic=t_finish,
                window_hwnd=fg.hwnd if fg else 0,
                window_pid=fg.pid if fg else 0,
                app_name=fg.app_name if fg else "",
                window_title_raw=fg.window_title if fg else "",
                rgb_bytes=img.convert("RGB").tobytes(),
                image_width=img.width,
                image_height=img.height,
            )
        except Exception as exc:
            return FrameAcquisitionResult(
                available=False,
                failure_reason=CaptureFailureReason.BACKEND_ERROR,
                error_detail=str(exc)[:180],
                backend_name=self.backend_name,
                capture_start_monotonic=t_start,
                capture_finish_monotonic=time.monotonic(),
            )

    def close(self) -> None:
        self._closed = True


def create_capture_backend(name: str = "mss") -> CaptureBackend:
    """Factory returning the configured local capture backend."""
    norm = (name or "mss").strip().lower()
    if norm in ("screen_capture_service", "imagegrab", "legacy"):
        return ScreenCaptureServiceCompatibilityBackend()
    return MssCaptureBackend()
