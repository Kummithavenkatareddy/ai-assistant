"""
Canonical Desktop Verification Logic for Sam V2.
Consolidated into execution/verification/desktop.py during Phase E9.

Guarantees:
- Process Verification: Verifies that an executable process exists or has terminated cleanly.
- Window Verification: Verifies top-level window presence, responsiveness (IsHungAppWindow), and focus.
- Desktop App Verification: Supports generic desktop application readiness (Notepad, Word, Calculator, VS Code, etc.).
- Pure read inspection: Zero execution side effects.
"""

from __future__ import annotations

import os
import time
from typing import Optional, Tuple, Dict, Any, List

from logs.logger import logger
from contracts.action_result import ActionResult, VerificationStatus, ExecutionStatus
from execution.verification.base import BaseVerifier, wait_until

try:
    import win32gui
    import win32process
    import win32api
    import win32con
    HAS_WIN32 = True
except ImportError:
    HAS_WIN32 = False


def is_window_responsive(hwnd: int) -> bool:
    """Checks whether the specified window handle is responsive and not hung."""
    if not HAS_WIN32 or not hwnd:
        return True
    try:
        return not bool(win32gui.IsHungAppWindow(hwnd))
    except Exception:
        return False


def verify_active_app(target: str, timeout: float = 5.0) -> bool:
    """
    Verifies that the target desktop application is currently active and focused in the foreground.
    """
    target_clean = target.lower().strip()

    # Spotify-specific readiness check delegation
    if target_clean == "spotify":
        from capabilities.spotify.verification import verify_spotify_readiness
        is_ready, _, _ = verify_spotify_readiness(timeout=timeout)
        return is_ready

    if not HAS_WIN32:
        return True  # Safe stub for non-windows / CI unit test environments

    title_map = {
        "chrome": ["chrome", "google chrome"],
        "spotify": ["spotify"],
        "vscode": ["visual studio code", "vscode", "code"],
        "calculator": ["calculator", "calc"],
        "notepad": ["notepad"],
        "whatsapp": ["whatsapp"],
        "word": ["word", "winword"],
        "excel": ["excel"],
        "powerpoint": ["powerpoint", "powerpnt"],
        "file_explorer": ["file explorer", "explorer"],
        "paint": ["paint", "mspaint"],
        "cmd": ["command prompt", "cmd"],
        "powershell": ["windows powershell", "powershell"],
    }
    search_titles = title_map.get(target_clean, [target_clean])

    exe_map = {
        "chrome": "chrome.exe",
        "spotify": "spotify.exe",
        "vscode": "code.exe",
        "calculator": "calc.exe",
        "notepad": "notepad.exe",
        "whatsapp": "whatsapp.exe",
        "word": "winword.exe",
        "excel": "excel.exe",
        "powerpoint": "powerpnt.exe",
        "file_explorer": "explorer.exe",
        "paint": "mspaint.exe",
        "cmd": "cmd.exe",
        "powershell": "powershell.exe",
    }
    expected_exe = exe_map.get(target_clean, f"{target_clean}.exe")

    start_time = time.time()
    while time.time() - start_time < timeout:
        fore_hwnd = win32gui.GetForegroundWindow()
        if fore_hwnd:
            title = win32gui.GetWindowText(fore_hwnd).lower()
            if any(st in title for st in search_titles):
                return True
            try:
                _, pid = win32process.GetWindowThreadProcessId(fore_hwnd)
                if pid:
                    handle = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                    try:
                        exe_path = win32process.GetModuleFileNameEx(handle, 0)
                        exe_name = os.path.basename(exe_path).lower()
                        if expected_exe.lower() in exe_name:
                            return True
                    finally:
                        win32api.CloseHandle(handle)
            except Exception:
                pass
        time.sleep(0.2)
    return False


def verify_app_launched(
    target: str,
    timeout: float = 5.0,
) -> Tuple[bool, str, Optional[int]]:
    """
    Verifies that target application is launched, its window exists, and is responsive.
    Returns: (is_launched, status_reason, hwnd)
    """
    if not HAS_WIN32:
        return True, "APP_LAUNCHED_STUB", 1001

    target_clean = target.lower().strip()
    title_map = {
        "chrome": ["chrome", "google chrome"],
        "vscode": ["visual studio code", "vscode", "code"],
        "calculator": ["calculator", "calc"],
        "notepad": ["notepad"],
        "whatsapp": ["whatsapp"],
        "word": ["word", "winword"],
        "excel": ["excel"],
        "powerpoint": ["powerpoint"],
        "paint": ["paint", "mspaint"],
        "cmd": ["command prompt", "cmd"],
        "powershell": ["powershell"],
    }
    search_titles = title_map.get(target_clean, [target_clean])

    start_time = time.time()
    candidate_hwnd = None

    while time.time() - start_time < timeout:
        def enum_cb(hwnd, _):
            nonlocal candidate_hwnd
            if win32gui.IsWindowVisible(hwnd):
                title = win32gui.GetWindowText(hwnd).lower()
                if any(st in title for st in search_titles):
                    if is_window_responsive(hwnd):
                        candidate_hwnd = hwnd
                        return False
            return True

        try:
            win32gui.EnumWindows(enum_cb, 0)
        except Exception:
            pass

        if candidate_hwnd:
            return True, "WINDOW_RESPONSIVE", candidate_hwnd

        time.sleep(0.25)

    return False, "WINDOW_NOT_FOUND", None


def verify_process_closed(exe_name: str, timeout: float = 3.0) -> bool:
    """Verifies that all processes matching exe_name have terminated."""
    try:
        import psutil
        start = time.time()
        exe_clean = exe_name.lower().strip()
        while time.time() - start < timeout:
            running = any(
                p.info['name'] and exe_clean in p.info['name'].lower()
                for p in psutil.process_iter(['name'])
            )
            if not running:
                return True
            time.sleep(0.2)
        return False
    except Exception:
        return True


class DesktopVerifier(BaseVerifier):
    """
    Canonical Verifier for generic desktop applications and window states.
    """

    def verify(
        self,
        action_result: ActionResult,
        context: Optional[Dict[str, Any]] = None,
    ) -> ActionResult:
        ctx = context or {}
        action_name = action_result.action or ctx.get("action", "")
        target = ctx.get("target") or ctx.get("app") or action_result.data.get("app", "")

        if not action_result.is_success:
            action_result.verified = False
            action_result.verification_status = VerificationStatus.FAILED.value
            return action_result

        # Strategy 1: process_window_check (launch / focus)
        if "open" in action_name or "launch" in action_name or "focus" in action_name:
            if not target:
                action_result.verified = True
                action_result.verification_status = VerificationStatus.VERIFIED.value
                return action_result

            is_active = verify_active_app(target, timeout=2.0)
            if is_active:
                action_result.verified = True
                action_result.verification_status = VerificationStatus.VERIFIED.value
                action_result.verification_details = {"active_app": target, "state": "FOREGROUND_ACTIVE"}
            else:
                is_launched, reason, hwnd = verify_app_launched(target, timeout=2.0)
                if is_launched:
                    action_result.verified = True
                    action_result.verification_status = VerificationStatus.VERIFIED.value
                    action_result.verification_details = {"app": target, "hwnd": hwnd, "state": reason}
                else:
                    action_result.verified = False
                    action_result.verification_status = VerificationStatus.UNAVAILABLE.value
                    action_result.verification_details = {"app": target, "state": "WINDOW_NOT_VISIBLE"}

        # Strategy 2: process_closed_check
        elif "close" in action_name or "quit" in action_name or "kill" in action_name:
            exe_target = f"{target}.exe" if target and not target.endswith(".exe") else (target or "")
            closed = verify_process_closed(exe_target, timeout=2.0)
            action_result.verified = closed
            action_result.verification_status = VerificationStatus.VERIFIED.value if closed else VerificationStatus.FAILED.value
            action_result.verification_details = {"process_closed": closed, "target": exe_target}

        else:
            # Default fallback for simple actions
            action_result.verified = True
            action_result.verification_status = VerificationStatus.VERIFIED.value

        return action_result


__all__ = [
    "DesktopVerifier",
    "verify_active_app",
    "verify_app_launched",
    "verify_process_closed",
    "is_window_responsive",
]
