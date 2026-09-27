"""
Canonical Window Controller module for Sam V2.
Migrated to execution/drivers/desktop/window.py during Phase E6.
Provides window enumeration, focusing, maximizing, minimizing, resizing, and positioning via win32 APIs.
"""

from typing import List, Dict, Any, Optional
import logging

logger = logging.getLogger(__name__)

try:
    import win32gui
    import win32con
    import win32process
    HAS_WIN32 = True
except ImportError:
    HAS_WIN32 = False


class WindowController:
    """Manages active window boundaries, front-focusing, and window states."""

    @staticmethod
    def get_visible_windows() -> List[Dict[str, Any]]:
        """Returns details of all visible window titles, handles, and process IDs."""
        windows = []
        if not HAS_WIN32:
            return windows

        def callback(hwnd, extra):
            if win32gui.IsWindowVisible(hwnd):
                title = win32gui.GetWindowText(hwnd)
                if title:
                    try:
                        _, pid = win32process.GetWindowThreadProcessId(hwnd)
                        windows.append({
                            "hwnd": hwnd,
                            "title": title,
                            "pid": pid
                        })
                    except Exception:
                        pass
        try:
            win32gui.EnumWindows(callback, None)
        except Exception as e:
            logger.warning(f"[WindowController] EnumWindows failed: {e}")
        return windows

    @staticmethod
    def focus_window(hwnd: int) -> bool:
        """Brings the window with matching handle to the foreground using Win32 API thread input attachment."""
        if not HAS_WIN32:
            return False
        try:
            import win32api
            # Restore window if iconic/minimized
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            else:
                win32gui.ShowWindow(hwnd, win32con.SW_SHOW)

            fore_hwnd = win32gui.GetForegroundWindow()
            if fore_hwnd and fore_hwnd != hwnd:
                fore_thread, _ = win32process.GetWindowThreadProcessId(fore_hwnd)
                app_thread = win32api.GetCurrentThreadId()
                if fore_thread != app_thread:
                    win32process.AttachThreadInput(fore_thread, app_thread, True)
                    win32gui.SetForegroundWindow(hwnd)
                    win32gui.BringWindowToTop(hwnd)
                    win32process.AttachThreadInput(fore_thread, app_thread, False)
                else:
                    win32gui.SetForegroundWindow(hwnd)
            else:
                win32gui.SetForegroundWindow(hwnd)
            return True
        except Exception as e:
            logger.warning(f"[WindowController] Focus window hwnd={hwnd} failed: {e}")
            return False

    @staticmethod
    def maximize_window(hwnd: int) -> bool:
        """Maximizes the target window handle."""
        if not HAS_WIN32:
            return False
        try:
            win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
            return True
        except Exception:
            return False

    @staticmethod
    def minimize_window(hwnd: int) -> bool:
        """Minimizes the target window handle."""
        if not HAS_WIN32:
            return False
        try:
            win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
            return True
        except Exception:
            return False

    @staticmethod
    def restore_window(hwnd: int) -> bool:
        """Restores window state from maximized/minimized."""
        if not HAS_WIN32:
            return False
        try:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            return True
        except Exception:
            return False

    @staticmethod
    def move_and_resize(hwnd: int, x: int, y: int, width: int, height: int) -> bool:
        """Positions and sizes the target window handle."""
        if not HAS_WIN32:
            return False
        try:
            win32gui.MoveWindow(hwnd, x, y, width, height, True)
            return True
        except Exception as e:
            logger.warning(f"[WindowController] MoveWindow hwnd={hwnd} failed: {e}")
            return False

    @classmethod
    def find_window_by_title(cls, substring: str) -> Optional[int]:
        """Finds the first window handle whose title contains substring (case-insensitive)."""
        windows = cls.get_visible_windows()
        sub_lower = substring.lower()
        for w in windows:
            if sub_lower in w["title"].lower():
                return w["hwnd"]
        return None


__all__ = ["WindowController"]
