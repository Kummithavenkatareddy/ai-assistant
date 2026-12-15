"""
Chrome window manager.
Provides robust window enumeration, state inspection, and deterministic foreground focusing.
Filters out Electron/Chromium apps (e.g. Antigravity IDE) by verifying chrome.exe process identity.
"""

from __future__ import annotations

import time
import ctypes
from dataclasses import dataclass
from typing import Any, List, Optional, Tuple
from logs.logger import logger

try:
    import win32gui
    import win32con
    import win32process
    import win32api
    HAS_WIN32 = True
except ImportError:
    HAS_WIN32 = False
    win32gui = None
    win32con = None
    win32process = None
    win32api = None

try:
    import psutil
    HAS_PSUTIL = True
except ImportError:
    HAS_PSUTIL = False


@dataclass
class ChromeWindowInfo:
    hwnd: int
    title: str
    pid: int
    is_visible: bool
    is_iconic: bool
    is_focused: bool
    rect: Tuple[int, int, int, int] = (0, 0, 0, 0)


def ensure_interactive_desktop() -> bool:
    """
    Attaches current thread to interactive input desktop (winsta0/default).
    Crucial for Windows services, IDE daemons, and background agent threads.
    """
    try:
        user32 = ctypes.windll.user32
        hdesk = user32.OpenInputDesktop(0, False, 0x01FF)  # DESKTOP_ALL
        if hdesk:
            return bool(user32.SetThreadDesktop(hdesk))
    except Exception as exc:
        logger.debug(f"[ChromeWindowManager] ensure_interactive_desktop exception: {exc}")
    return False


class ChromeWindowManager:
    """Manages Chrome window enumeration, selection, and foreground focus."""

    FOCUS_SUCCESS = "FOCUS_SUCCESS"
    FOCUS_FAILED = "FOCUS_FAILED"
    CHROME_NOT_FOUND = "CHROME_NOT_FOUND"

    def __init__(self) -> None:
        pass

    def enumerate_chrome_windows(self) -> List[ChromeWindowInfo]:
        """
        Enumerates all visible/minimized windows with class 'Chrome_WidgetWin_1'
        belonging specifically to chrome.exe (not Antigravity IDE or Electron).
        """
        ensure_interactive_desktop()

        raw_hwnds: List[int] = []

        def _enum_cb(hwnd: int, extra: list) -> bool:
            try:
                extra.append(hwnd)
            except Exception:
                pass
            return True

        if HAS_WIN32:
            try:
                win32gui.EnumWindows(_enum_cb, raw_hwnds)
            except Exception:
                pass
        else:
            try:
                WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
                ctypes.windll.user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
            except Exception:
                pass

        results: List[ChromeWindowInfo] = []
        current_fg = self.get_foreground_hwnd()

        for hwnd in raw_hwnds:
            try:
                cls_name = ""
                title = ""
                if HAS_WIN32:
                    cls_name = win32gui.GetClassName(hwnd)
                    title = win32gui.GetWindowText(hwnd)
                    _, pid = win32process.GetWindowThreadProcessId(hwnd)
                    is_vis = bool(win32gui.IsWindowVisible(hwnd))
                    is_iconic = bool(win32gui.IsIconic(hwnd))
                    rect = win32gui.GetWindowRect(hwnd)
                else:
                    u32 = ctypes.windll.user32
                    buff_cls = ctypes.create_unicode_buffer(256)
                    u32.GetClassNameW(hwnd, buff_cls, 256)
                    cls_name = buff_cls.value

                    length = u32.GetWindowTextLengthW(hwnd)
                    buff_title = ctypes.create_unicode_buffer(length + 1)
                    u32.GetWindowTextW(hwnd, buff_title, length + 1)
                    title = buff_title.value

                    pid_val = ctypes.c_ulong()
                    u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
                    pid = pid_val.value

                    is_vis = bool(u32.IsWindowVisible(hwnd))
                    is_iconic = bool(u32.IsIconic(hwnd))
                    rect = (0, 0, 0, 0)

                if cls_name != "Chrome_WidgetWin_1":
                    continue

                # Verify process is chrome.exe, NOT Antigravity IDE / VS Code / Slack
                if not self._is_pid_chrome(pid):
                    continue

                # Chrome main windows have titles or are visible/minimized
                if not is_vis and not is_iconic:
                    continue

                is_focused = (hwnd == current_fg)
                results.append(
                    ChromeWindowInfo(
                        hwnd=hwnd,
                        title=title,
                        pid=pid,
                        is_visible=is_vis,
                        is_iconic=is_iconic,
                        is_focused=is_focused,
                        rect=rect
                    )
                )
            except Exception:
                continue

        return results

    def _is_pid_chrome(self, pid: int) -> bool:
        """Verifies if the given PID is a chrome.exe process."""
        if not pid:
            return False
        if HAS_PSUTIL:
            try:
                proc = psutil.Process(pid)
                return proc.name().lower() == "chrome.exe"
            except Exception:
                return False
        return True

    def get_foreground_hwnd(self) -> int:
        """Returns the current foreground window handle."""
        if HAS_WIN32:
            try:
                return win32gui.GetForegroundWindow()
            except Exception:
                return 0
        try:
            return ctypes.windll.user32.GetForegroundWindow()
        except Exception:
            return 0

    def is_chrome_focused(self, hwnd: Optional[int] = None) -> bool:
        """Checks if a specific Chrome window (or any Chrome window) currently owns the foreground."""
        fg = self.get_foreground_hwnd()
        if not fg:
            return False
        if hwnd is not None:
            return fg == hwnd
        # Check if foreground is any Chrome window
        for w in self.enumerate_chrome_windows():
            if w.hwnd == fg:
                return True
        return False

    def get_best_chrome_window(self) -> Optional[ChromeWindowInfo]:
        """
        Picks the most relevant Chrome window:
        1. Currently focused Chrome window
        2. Non-iconic Chrome window with a normal title
        3. Any Chrome window
        """
        windows = self.enumerate_chrome_windows()
        if not windows:
            return None

        for w in windows:
            if w.is_focused:
                return w

        # Normal browser window (not minimized, not profile chooser)
        for w in windows:
            if not w.is_iconic and w.title and "Who's using Chrome?" not in w.title:
                return w

        return windows[0]

    def _resolve_owned_pids(self, root_pid: int) -> set[int]:
        """Collects root_pid and all its descendant PIDs (owned Chrome browser + renderers)."""
        pids: set[int] = {int(root_pid)}
        if HAS_PSUTIL:
            try:
                proc = psutil.Process(int(root_pid))
                for child in proc.children(recursive=True):
                    pids.add(int(child.pid))
            except Exception:
                pass
        return pids

    def focus_owned_chrome(
        self,
        *,
        owned_pid: Optional[int] = None,
        title_hint: Optional[str] = None,
        timeout: float = 2.0,
    ) -> dict[str, Any]:
        """
        Safely brings ONLY an owned Chrome window forward, restoring if minimized,
        and verifies actual Windows foreground HWND identity. Never touches unrelated Chrome windows.
        """
        windows = self.enumerate_chrome_windows()
        target: Optional[ChromeWindowInfo] = None
        allowed_pids: Optional[set[int]] = self._resolve_owned_pids(owned_pid) if (owned_pid and owned_pid > 0) else None

        if allowed_pids is not None:
            owned_wins = [w for w in windows if w.pid in allowed_pids]
            if not owned_wins and title_hint:
                hint_low = title_hint.strip().lower()
                owned_wins = [w for w in windows if hint_low and hint_low in (w.title or "").lower()]
            if owned_wins:
                for w in owned_wins:
                    if not w.is_iconic and w.title and "Who's using Chrome?" not in w.title:
                        target = w
                        break
                if target is None:
                    target = owned_wins[0]
        elif title_hint:
            hint_low = title_hint.strip().lower()
            for w in windows:
                if hint_low and hint_low in (w.title or "").lower():
                    target = w
                    break

        if target is None:
            return {
                "verified": False,
                "status": self.CHROME_NOT_FOUND,
                "target_hwnd": 0,
                "actual_foreground_hwnd": self.get_foreground_hwnd(),
                "target_pid": owned_pid or 0,
                "title": "",
                "reason": "Owned Chrome window not found (personal Chrome windows left untouched).",
            }

        was_iconic = bool(target.is_iconic)
        res_code = self.focus_chrome(hwnd=target.hwnd, timeout=timeout)
        actual_fg = self.get_foreground_hwnd()
        fg_pid = 0
        if actual_fg and HAS_WIN32 and win32process:
            try:
                _, fg_pid = win32process.GetWindowThreadProcessId(actual_fg)
            except Exception:
                fg_pid = 0
        verified = bool(
            actual_fg == target.hwnd
            or (allowed_pids is not None and fg_pid in allowed_pids)
        )
        return {
            "verified": verified,
            "status": self.FOCUS_SUCCESS if verified else res_code,
            "target_hwnd": int(target.hwnd),
            "actual_foreground_hwnd": int(actual_fg or 0),
            "target_pid": int(target.pid),
            "was_minimized": was_iconic,
            "title": target.title,
            "reason": (
                f"Focused owned Chrome HWND={target.hwnd} (minimized_restored={was_iconic})"
                if verified
                else f"Foreground focus denied or preempted (target_hwnd={target.hwnd}, actual_hwnd={actual_fg})"
            ),
        }

    def focus_chrome(self, hwnd: Optional[int] = None, timeout: float = 2.0) -> str:
        """
        Brings the Chrome window to the foreground deterministically:
        1. Resolves target window
        2. Restores if iconic/minimized
        3. Unlocks Windows foreground lock (AllowSetForegroundWindow + ALT keypress + AttachThreadInput)
        4. Verifies foreground ownership
        """
        ensure_interactive_desktop()

        target_hwnd = hwnd
        if target_hwnd is None:
            best = self.get_best_chrome_window()
            if not best:
                logger.warning("[ChromeWindowManager] No Chrome window found to focus.")
                return self.CHROME_NOT_FOUND
            target_hwnd = best.hwnd

        logger.info(f"[ChromeWindowManager] Focusing Chrome HWND={target_hwnd}...")

        u32 = ctypes.windll.user32

        # 1. Restore if minimized/iconic
        try:
            if HAS_WIN32:
                if win32gui.IsIconic(target_hwnd):
                    win32gui.ShowWindow(target_hwnd, win32con.SW_RESTORE)
                else:
                    win32gui.ShowWindow(target_hwnd, win32con.SW_SHOW)
            else:
                if u32.IsIconic(target_hwnd):
                    u32.ShowWindow(target_hwnd, 9)  # SW_RESTORE
                else:
                    u32.ShowWindow(target_hwnd, 5)  # SW_SHOW
        except Exception as exc:
            logger.debug(f"[ChromeWindowManager] ShowWindow warning: {exc}")

        # 2. AllowSetForegroundWindow to all processes (-1 = ASFW_ANY)
        try:
            u32.AllowSetForegroundWindow(-1)
        except Exception:
            pass

        # 3. Simulate ALT key event to bypass Windows foreground lock
        VK_MENU = 0x12
        KEYEVENTF_KEYUP = 0x0002
        try:
            u32.keybd_event(VK_MENU, 0, 0, 0)
            u32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
        except Exception:
            pass

        # 4. AttachThreadInput bypass if needed
        fore_hwnd = self.get_foreground_hwnd()
        if fore_hwnd != target_hwnd and HAS_WIN32 and win32process and win32api:
            try:
                fore_thread, _ = win32process.GetWindowThreadProcessId(fore_hwnd)
                app_thread = win32api.GetCurrentThreadId()
                if fore_thread != app_thread:
                    win32process.AttachThreadInput(fore_thread, app_thread, True)
                    win32gui.SetForegroundWindow(target_hwnd)
                    win32gui.BringWindowToTop(target_hwnd)
                    win32process.AttachThreadInput(fore_thread, app_thread, False)
                else:
                    win32gui.SetForegroundWindow(target_hwnd)
            except Exception as exc:
                logger.debug(f"[ChromeWindowManager] AttachThreadInput attempt: {exc}")
                try:
                    win32gui.SetForegroundWindow(target_hwnd)
                except Exception:
                    pass
        else:
            try:
                if HAS_WIN32:
                    win32gui.SetForegroundWindow(target_hwnd)
                    win32gui.BringWindowToTop(target_hwnd)
                else:
                    u32.SetForegroundWindow(target_hwnd)
                    u32.BringWindowToTop(target_hwnd)
            except Exception:
                pass

        # 5. Bounded poll for foreground ownership
        start_time = time.time()
        while time.time() - start_time < timeout:
            if self.get_foreground_hwnd() == target_hwnd:
                logger.info(f"[ChromeWindowManager] Chrome HWND={target_hwnd} successfully focused.")
                return self.FOCUS_SUCCESS
            time.sleep(0.05)

        # Re-check if foreground belongs to any chrome PID
        current_fg = self.get_foreground_hwnd()
        if HAS_WIN32 and current_fg:
            try:
                _, fg_pid = win32process.GetWindowThreadProcessId(current_fg)
                if self._is_pid_chrome(fg_pid):
                    logger.info(f"[ChromeWindowManager] Chrome focused (active HWND={current_fg}).")
                    return self.FOCUS_SUCCESS
            except Exception:
                pass

        logger.warning(f"[ChromeWindowManager] Focus verification timed out. Active HWND={current_fg}, Target={target_hwnd}")
        return self.FOCUS_FAILED
