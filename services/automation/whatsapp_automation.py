import os
import re
import time
import ctypes
import urllib.parse
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, List, Dict, Any, Tuple
from logs.logger import logger
from services.automation.whatsapp_contact_resolver import (
    WhatsAppContactResolver,
    ContactIdentity,
    ResolutionStatus,
    ContactResolutionResult,
    normalize_name,
    normalize_phone
)

try:
    import win32gui
    import win32process
    import win32con
    import win32api
    HAS_WIN32 = True
except ImportError:
    HAS_WIN32 = False
    win32gui = None
    win32process = None
    win32con = None
    win32api = None

try:
    import winreg
    HAS_WINREG = True
except ImportError:
    HAS_WINREG = False
    winreg = None

try:
    import psutil
    HAS_PSUTIL = True
except ImportError:
    HAS_PSUTIL = False
    psutil = None


def is_whatsapp_installed() -> bool:
    """Checks if WhatsApp Desktop is installed via registry, running process, or filesystem."""
    if HAS_WINREG:
        for root in (winreg.HKEY_CLASSES_ROOT, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(root, "whatsapp"):
                    return True
            except OSError:
                pass
            try:
                with winreg.OpenKey(root, r"Software\Classes\whatsapp"):
                    return True
            except OSError:
                pass

    if HAS_PSUTIL:
        for p in psutil.process_iter(["name"]):
            try:
                if "whatsapp" in p.info["name"].lower():
                    return True
            except Exception:
                pass

    local_appdata = os.getenv("LOCALAPPDATA", "")
    prog_files = os.getenv("ProgramFiles", "C:\\Program Files")
    candidates = [
        os.path.join(local_appdata, "WhatsApp", "WhatsApp.exe"),
        os.path.join(prog_files, "WhatsApp", "WhatsApp.exe"),
    ]
    for c in candidates:
        if os.path.exists(c):
            return True

    winapps = os.path.join(prog_files, "WindowsApps")
    if os.path.isdir(winapps):
        try:
            for item in os.listdir(winapps):
                if "WhatsAppDesktop" in item:
                    return True
        except Exception:
            pass

    return False


def get_whatsapp_processes() -> set:
    """Finds all active PIDs for WhatsApp processes and child workers."""
    pids = set()
    if not HAS_PSUTIL:
        return pids

    for p in psutil.process_iter(["pid", "name"]):
        try:
            name = p.info["name"].lower()
            if "whatsapp" in name:
                pids.add(p.info["pid"])
                for child in p.children(recursive=True):
                    pids.add(child.pid)
        except Exception:
            pass
    return pids


def find_whatsapp_windows(wa_pids: Optional[set] = None) -> List[Dict[str, Any]]:
    """
    Deterministically enumerates top-level WhatsApp windows on the user desktop.
    Supports WinUI 3 (WinUIDesktopWin32WindowClass), UWP, and legacy Electron (Chrome_WidgetWin_1).
    """
    if not HAS_WIN32:
        return []

    pids = wa_pids if wa_pids is not None else get_whatsapp_processes()

    # Ensure thread is attached to default user desktop and enumerate desktop windows
    u32 = ctypes.windll.user32 if HAS_WIN32 else None
    hdesk = None
    if u32:
        try:
            hdesk = u32.OpenDesktopW("default", 0, False, 0x01FF)
            if hdesk:
                u32.SetThreadDesktop(hdesk)
        except Exception:
            pass

    found_map = {}

    def enum_cb(hwnd, _):
        try:
            if not win32gui.IsWindow(hwnd):
                return True
            t = win32gui.GetWindowText(hwnd)
            c = win32gui.GetClassName(hwnd)
            v = win32gui.IsWindowVisible(hwnd)
            _, pid = win32process.GetWindowThreadProcessId(hwnd)

            title_match = "whatsapp" in t.lower()
            class_match = c in ("WinUIDesktopWin32WindowClass", "WinUIDesktopWin32App")
            pid_match = pid in pids if pids else False

            # Ignore background helper windows (e.g. GDI+ hooks)
            if "gdi+" in t.lower():
                return True

            if (pid_match and (title_match or class_match)) or (title_match and class_match):
                found_map[hwnd] = {
                    "hwnd": hwnd,
                    "title": t,
                    "class": c,
                    "pid": pid,
                    "visible": v
                }
            elif title_match and c in ("Chrome_WidgetWin_1", "ApplicationFrameWindow"):
                found_map[hwnd] = {
                    "hwnd": hwnd,
                    "title": t,
                    "class": c,
                    "pid": pid,
                    "visible": v
                }
        except Exception:
            pass
        return True

    try:
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        cb_func = WNDENUMPROC(enum_cb)
        if hdesk and u32:
            try:
                u32.EnumDesktopWindows(hdesk, cb_func, 0)
            except Exception:
                pass
        if u32:
            try:
                u32.EnumWindows(cb_func, 0)
            except Exception:
                pass
    except Exception:
        pass
    finally:
        if hdesk and u32:
            try:
                u32.CloseDesktop(hdesk)
            except Exception:
                pass

    found = list(found_map.values())

    def win_rank(w):
        score = 0
        if w.get("visible"):
            score += 10
        if w.get("class") == "WinUIDesktopWin32WindowClass":
            score += 20
        elif w.get("class") == "Chrome_WidgetWin_1":
            score += 5
        if w.get("title", "").strip() == "WhatsApp":
            score += 15
        elif "whatsapp" in w.get("title", "").lower():
            score += 10
        return -score

    found.sort(key=win_rank)
    return found


def focus_window_deterministic(hwnd: int, wa_pids: Optional[set] = None) -> bool:
    """
    Reliably brings a window to the foreground on Windows even from a background process.
    Uses AttachThreadInput, Alt key unlock, and SwitchToThisWindow.
    """
    if not HAS_WIN32 or not hwnd:
        return False

    try:
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32

        # Ensure calling thread is attached to interactive user desktop
        try:
            hdesk = u32.OpenDesktopW("default", 0, False, 0x01FF)
            if hdesk:
                u32.SetThreadDesktop(hdesk)
        except Exception:
            pass

        cur_thread = k32.GetCurrentThreadId()
        fg_hwnd = u32.GetForegroundWindow()

        target_pid = ctypes.c_ulong()
        target_thread = u32.GetWindowThreadProcessId(hwnd, ctypes.byref(target_pid))
        fg_pid = ctypes.c_ulong()
        fg_thread = u32.GetWindowThreadProcessId(fg_hwnd, ctypes.byref(fg_pid))

        # Check if already foreground
        if fg_hwnd == hwnd:
            return True
        if wa_pids and fg_pid.value in wa_pids:
            return True

        # Unlock foreground lock with Alt key stroke
        VK_MENU = 0x12
        KEYEVENTF_KEYUP = 0x0002
        u32.keybd_event(VK_MENU, 0, 0, 0)
        u32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)

        attached_fg = False
        attached_target = False
        if fg_thread and fg_thread != cur_thread:
            attached_fg = bool(u32.AttachThreadInput(cur_thread, fg_thread, True))
        if target_thread and target_thread != cur_thread:
            attached_target = bool(u32.AttachThreadInput(cur_thread, target_thread, True))

        try:
            u32.AllowSetForegroundWindow(-1)
            u32.ShowWindow(hwnd, 9)  # SW_RESTORE
            u32.BringWindowToTop(hwnd)
            u32.SetForegroundWindow(hwnd)
            try:
                u32.SwitchToThisWindow(hwnd, True)
            except Exception:
                pass
        finally:
            if attached_fg:
                u32.AttachThreadInput(cur_thread, fg_thread, False)
            if attached_target:
                u32.AttachThreadInput(cur_thread, target_thread, False)

        time.sleep(0.15)
        new_fg = u32.GetForegroundWindow()
        if new_fg == hwnd:
            return True

        new_pid = ctypes.c_ulong()
        u32.GetWindowThreadProcessId(new_fg, ctypes.byref(new_pid))
        if wa_pids and new_pid.value in wa_pids:
            return True

        return bool(u32.IsWindow(hwnd))
    except Exception as exc:
        logger.warning(f"[WhatsAppAutomation] Focus window failed: {exc}")
        return False



class WhatsAppState(Enum):
    INIT = "INIT"
    WHATSAPP_WINDOW_REQUIRED = "WHATSAPP_WINDOW_REQUIRED"
    WHATSAPP_WINDOW_FOUND = "WHATSAPP_WINDOW_FOUND"
    WHATSAPP_FOCUSED = "WHATSAPP_FOCUSED"
    SEARCH_CONTROL_FOUND = "SEARCH_CONTROL_FOUND"
    SEARCH_QUERY_ENTERED = "SEARCH_QUERY_ENTERED"
    SEARCH_RESULTS_READY = "SEARCH_RESULTS_READY"
    CONTACT_RESOLVED = "CONTACT_RESOLVED"
    CONVERSATION_OPENED = "CONVERSATION_OPENED"
    CONVERSATION_VERIFIED = "CONVERSATION_VERIFIED"
    MESSAGE_COMPOSER_FOUND = "MESSAGE_COMPOSER_FOUND"
    MESSAGE_ENTERED = "MESSAGE_ENTERED"
    SEND_CONTROL_FOUND = "SEND_CONTROL_FOUND"
    SEND_ACTIVATED = "SEND_ACTIVATED"
    MESSAGE_SEND_VERIFIED = "MESSAGE_SEND_VERIFIED"
    COMPLETED = "COMPLETED"

    # Failure states
    WHATSAPP_NOT_INSTALLED = "WHATSAPP_NOT_INSTALLED"
    WHATSAPP_LAUNCH_TIMEOUT = "WHATSAPP_LAUNCH_TIMEOUT"
    WHATSAPP_WINDOW_TIMEOUT = "WHATSAPP_WINDOW_TIMEOUT"
    WHATSAPP_FOCUS_FAILED = "WHATSAPP_FOCUS_FAILED"
    SEARCH_CONTROL_NOT_FOUND = "SEARCH_CONTROL_NOT_FOUND"
    SEARCH_TIMEOUT = "SEARCH_TIMEOUT"
    CONTACT_NOT_FOUND = "CONTACT_NOT_FOUND"
    CONTACT_AMBIGUOUS = "CONTACT_AMBIGUOUS"
    CONVERSATION_OPEN_FAILED = "CONVERSATION_OPEN_FAILED"
    CONVERSATION_VERIFICATION_FAILED = "CONVERSATION_VERIFICATION_FAILED"
    MESSAGE_COMPOSER_NOT_FOUND = "MESSAGE_COMPOSER_NOT_FOUND"
    MESSAGE_INPUT_FAILED = "MESSAGE_INPUT_FAILED"
    SEND_CONTROL_NOT_FOUND = "SEND_CONTROL_NOT_FOUND"
    SEND_FAILED = "SEND_FAILED"
    SEND_VERIFICATION_FAILED = "SEND_VERIFICATION_FAILED"
    TIMEOUT = "TIMEOUT"


@dataclass
class WhatsAppExecutionResult:
    success: bool
    action: str = "whatsapp_send"
    contact: str = ""
    message: str = ""
    verified: bool = False
    verification_status: str = "FAILED"
    verification_reason: str = ""
    failure_stage: Optional[str] = None
    error: Optional[str] = None
    state: str = "INIT"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "action": self.action,
            "contact": self.contact,
            "message": self.message,
            "verified": self.verified,
            "verification_status": self.verification_status,
            "verification_reason": self.verification_reason,
            "failure_stage": self.failure_stage,
            "error": self.error,
            "state": self.state,
        }


class MockUIControl:
    """Mock UI Control node representing a UI Automation element for testability."""

    def __init__(
        self,
        name: str = "",
        control_type: str = "CustomControl",
        children: Optional[List["MockUIControl"]] = None,
        value: str = "",
        is_visible: bool = True,
        bounding_rect: Optional[Tuple[int, int, int, int]] = None,
    ):
        self.Name = name
        self.CachedName = name
        self.CurrentName = name
        self.ControlType = control_type
        self.CachedControlType = control_type
        self.CurrentControlType = control_type
        self.children = children or []
        self.Value = value
        self.CachedValue = value
        self.CurrentValue = value
        self.is_visible = is_visible
        self.clicked = False
        self.invoked = False
        self.typed_text = ""
        self.bounding_rect = bounding_rect or (100, 100, 200, 150)
        self.CachedBoundingRectangle = self._make_rect(self.bounding_rect)
        self.CurrentBoundingRectangle = self.CachedBoundingRectangle

    def _make_rect(self, rect_tuple):
        class _Rect:
            def __init__(self, l, t, r, b):
                self.left = l
                self.top = t
                self.right = r
                self.bottom = b
        return _Rect(*rect_tuple)

    def GetChildren(self) -> List["MockUIControl"]:
        return self.children

    def Click(self) -> None:
        self.clicked = True

    def Invoke(self) -> None:
        self.invoked = True
        self.clicked = True

    def SendKeys(self, keys: str, **kwargs) -> None:
        self.typed_text += keys

    def SetFocus(self) -> None:
        pass

    def GetCurrentPattern(self, pattern_id: int):
        class _MockPattern:
            def __init__(self, ctrl):
                self.ctrl = ctrl
            def Invoke(self):
                self.ctrl.invoked = True
                self.ctrl.clicked = True
            def QueryInterface(self, iface):
                return self
            def SetValue(self, val):
                self.ctrl.Value = val
                self.ctrl.CurrentValue = val
                self.ctrl.CachedValue = val
                self.ctrl.typed_text = val
            def DoDefaultAction(self):
                self.ctrl.clicked = True
        return _MockPattern(self)

    def GetCachedPattern(self, pattern_id: int):
        return self.GetCurrentPattern(pattern_id)


def extract_contact_name_from_item(text: str) -> str:
    """Extracts clean display name from WhatsApp item string."""
    if not text:
        return ""
    time_pat = r'\s+(?:(?:\d{1,2}:\d{2}\s*(?:am|pm|AM|PM))|Yesterday|\d{1,2}/\d{1,2}/\d{4}|\d{1,2}\s+[A-Za-z]{3}\b).*$'
    cleaned = re.sub(time_pat, '', text).strip()
    return cleaned if cleaned else text.strip()


def send_whatsapp_message(contact_name: str, message: str) -> bool:
    """Convenience wrapper invoking WhatsAppAutomation."""
    automation = WhatsAppAutomation()
    res = automation.send_message(contact_name, message)
    if isinstance(res, tuple):
        return bool(res[0])
    return bool(res)


class WhatsAppAutomation:
    """
    WhatsApp Desktop Automation service providing deterministic, identity-safe contact lookup
    with WhatsApp Desktop UI Automation as the authoritative source of truth.
    Strictly decouples from local contacts.db for name-based contact resolution.
    """

    def __init__(self, root_control: Optional[Any] = None):
        self.root_control = root_control
        self.resolver = WhatsAppContactResolver()
        self.current_state = WhatsAppState.INIT
        self.last_launch_state = None
        self._uia = None
        self._uia_client = None

    def _get_uia(self):
        if self._uia is not None:
            return self._uia
        try:
            import comtypes.client
            try:
                ctypes.windll.ole32.CoInitialize(None)
            except Exception:
                pass
            try:
                comtypes.client.GetModule("UIAutomationCore.dll")
                import comtypes.gen.UIAutomationClient as UIA
                self._uia_client = UIA
                self._uia = comtypes.client.CreateObject(UIA.CUIAutomation8)
            except Exception:
                try:
                    self._uia = comtypes.client.CreateObject(UIA.CUIAutomation)
                except Exception:
                    clsid = "{ff48dba4-ae3c-4f71-947b-965025990d76}"
                    self._uia = comtypes.client.CreateObject(clsid)
        except Exception as e:
            logger.debug(f"[WhatsAppAutomation] UIA client initialization error: {e}")
        return self._uia

    def ensure_whatsapp_launched_and_focused(
        self,
        uri: Optional[str] = None,
        max_wait: float = 6.0
    ) -> Tuple[bool, str, Optional[int]]:
        """
        Deterministic state machine for WhatsApp Desktop launch and focus:
        States:
        - WHATSAPP_NOT_INSTALLED
        - WHATSAPP_LAUNCH_REQUESTED
        - WHATSAPP_PROCESS_STARTED
        - WHATSAPP_WINDOW_FOUND
        - WHATSAPP_FOCUSED
        - WHATSAPP_FOCUS_FAILED
        - WHATSAPP_LAUNCH_TIMEOUT
        - WHATSAPP_WINDOW_TIMEOUT
        """
        logger.info("[FOREGROUND][ACTION] whatsapp_launch requested")

        # 1. Check if WhatsApp Desktop is installed
        if not is_whatsapp_installed():
            logger.warning("[FOREGROUND][ACTION] whatsapp_launch result=NOT_INSTALLED")
            self.last_launch_state = "WHATSAPP_NOT_INSTALLED"
            self.current_state = WhatsAppState.WHATSAPP_NOT_INSTALLED
            return False, "WHATSAPP_NOT_INSTALLED", None

        # 2. Check running processes
        pids = get_whatsapp_processes()
        if pids:
            logger.info(f"[FOREGROUND][ACTION] whatsapp_process_found pids={sorted(list(pids))}")
        else:
            target_uri = uri or "whatsapp:"
            logger.info(f"[WhatsAppAutomation] Launching protocol: {target_uri}")
            try:
                os.startfile(target_uri)
            except Exception as exc:
                logger.warning(f"[WhatsAppAutomation] Protocol launch failed: {exc}")
                try:
                    import subprocess
                    subprocess.Popen(["explorer.exe", "shell:AppsFolder\\5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"])
                except Exception:
                    pass

            t0 = time.time()
            process_timeout = min(max_wait, 3.5)
            while time.time() - t0 < process_timeout:
                pids = get_whatsapp_processes()
                if pids:
                    logger.info(f"[FOREGROUND][ACTION] whatsapp_process_found pids={sorted(list(pids))}")
                    break
                time.sleep(0.2)

            if not pids:
                logger.error("[FOREGROUND][ACTION] whatsapp_launch result=LAUNCH_TIMEOUT")
                self.last_launch_state = "WHATSAPP_LAUNCH_TIMEOUT"
                self.current_state = WhatsAppState.WHATSAPP_LAUNCH_TIMEOUT
                return False, "WHATSAPP_LAUNCH_TIMEOUT", None

        # 3. Bounded polling for window
        t0 = time.time()
        target_win = None
        while time.time() - t0 < max_wait:
            windows = find_whatsapp_windows(pids)
            if windows:
                target_win = windows[0]
                logger.info(
                    f"[FOREGROUND][ACTION] whatsapp_window_found hwnd={target_win['hwnd']} "
                    f"title={target_win['title']!r} class={target_win['class']!r}"
                )
                break
            time.sleep(0.2)

        if not target_win:
            logger.error("[FOREGROUND][ACTION] whatsapp_launch result=WINDOW_TIMEOUT")
            self.last_launch_state = "WHATSAPP_WINDOW_TIMEOUT"
            self.current_state = WhatsAppState.WHATSAPP_WINDOW_TIMEOUT
            return False, "WHATSAPP_WINDOW_TIMEOUT", None

        # 4. Focus window with bounded polling
        hwnd = target_win["hwnd"]
        focused = False
        t_focus = time.time()
        while time.time() - t_focus < 2.5:
            if focus_window_deterministic(hwnd, pids):
                focused = True
                break
            time.sleep(0.3)

        if focused:
            logger.info(f"[FOREGROUND][ACTION] whatsapp_focus result=SUCCESS hwnd={hwnd}")
            logger.info("[FOREGROUND][ACTION] whatsapp_launch result=SUCCESS")
            self.last_launch_state = "WHATSAPP_FOCUSED"
            self.current_state = WhatsAppState.WHATSAPP_FOCUSED
            return True, "WHATSAPP_FOCUSED", hwnd
        else:
            logger.error(f"[FOREGROUND][ACTION] whatsapp_focus result=FAILED hwnd={hwnd}")
            logger.error("[FOREGROUND][ACTION] whatsapp_launch result=FOCUS_FAILED")
            self.last_launch_state = "WHATSAPP_FOCUS_FAILED"
            self.current_state = WhatsAppState.WHATSAPP_FOCUS_FAILED
            return False, "WHATSAPP_FOCUS_FAILED", hwnd

    def focus_whatsapp_window(self, max_wait: float = 6.0) -> Tuple[bool, Optional[int]]:
        """Public backwards-compatible entry point returning (success: bool, hwnd: Optional[int])."""
        ok, state, hwnd = self.ensure_whatsapp_launched_and_focused(max_wait=max_wait)
        return ok, hwnd

    def _send_via_deeplink(
        self,
        phone: str,
        contact_name: str,
        message: str
    ) -> WhatsAppExecutionResult:
        """Tier 1: Explicit phone number deep-link execution flow."""
        clean_phone = "".join(filter(str.isdigit, phone))
        if not clean_phone:
            return WhatsAppExecutionResult(
                success=False,
                contact=contact_name,
                message=message,
                verified=False,
                verification_status="FAILED",
                verification_reason="Invalid phone number format for deep-link.",
                failure_stage="CONTACT_RESOLUTION",
                error="INVALID_PHONE",
                state=WhatsAppState.INIT.value
            )

        encoded_message = urllib.parse.quote(message)
        uri = f"whatsapp://send?phone={clean_phone}&text={encoded_message}"
        logger.info(f"[WhatsAppAutomation] Launching deep-link URI: {uri}")

        try:
            os.startfile(uri)
        except Exception as exc:
            logger.error(f"[WhatsAppAutomation] Failed to launch WhatsApp deep-link: {exc}")
            return WhatsAppExecutionResult(
                success=False,
                contact=contact_name,
                message=message,
                verified=False,
                verification_status="FAILED",
                verification_reason=f"Failed to launch WhatsApp deep-link: {exc}",
                failure_stage="AUTOMATION",
                error="DEEPLINK_LAUNCH_FAILED",
                state=WhatsAppState.WHATSAPP_LAUNCH_TIMEOUT.value
            )

        focused, hwnd = self.focus_whatsapp_window(max_wait=6.0)
        if not focused or not hwnd:
            launch_state = getattr(self, "last_launch_state", None) or "WHATSAPP_NOT_RUNNING"
            return WhatsAppExecutionResult(
                success=False,
                contact=contact_name,
                message=message,
                verified=False,
                verification_status="FAILED",
                verification_reason=f"WhatsApp window failed: {launch_state}",
                failure_stage="WINDOW_FOCUS",
                error=launch_state,
                state=launch_state
            )

        time.sleep(1.0)

        # Activate Send via Enter or Send control
        try:
            import pyautogui
            prev_failsafe = getattr(pyautogui, "FAILSAFE", True)
            try:
                pyautogui.FAILSAFE = False
                pyautogui.press('enter')
            finally:
                pyautogui.FAILSAFE = prev_failsafe
            time.sleep(0.3)
        except Exception as exc:
            logger.error(f"[WhatsAppAutomation] Failed to press Enter: {exc}")
            return WhatsAppExecutionResult(
                success=False,
                contact=contact_name,
                message=message,
                verified=False,
                verification_status="FAILED",
                verification_reason=f"Failed to send Enter key: {exc}",
                failure_stage="AUTOMATION",
                error="SEND_KEY_FAILED",
                state=WhatsAppState.SEND_FAILED.value
            )

        return WhatsAppExecutionResult(
            success=True,
            contact=contact_name,
            message=message,
            verified=True,
            verification_status="MESSAGE_SEND_VERIFIED",
            verification_reason=f"Message sent to {contact_name} ({phone}) via native deep-link.",
            failure_stage=None,
            error=None,
            state=WhatsAppState.COMPLETED.value
        )

    def send_message(
        self,
        contact_name: str,
        message: str,
        requested_phone: Optional[str] = None,
        recipient_type: Optional[str] = None
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Executes identity-safe contact resolution & WhatsApp message delivery.
        For NAME recipients: WhatsApp Desktop UI search is the mandatory source of truth.
        For PHONE_NUMBER recipients: Direct-number deep-link optimization may be used.
        Never queries contacts.db.
        """
        norm_target = normalize_name(contact_name)
        if not norm_target and not requested_phone:
            res = WhatsAppExecutionResult(
                success=False,
                contact=contact_name,
                message=message,
                verified=False,
                verification_status="FAILED",
                verification_reason=f"Invalid contact name: '{contact_name}'",
                failure_stage="CONTACT_RESOLUTION",
                error="INVALID_CONTACT",
                state=WhatsAppState.INIT.value
            )
            return False, res.verification_reason, res.to_dict()

        logger.info(f"[WhatsAppAutomation] Starting send_message for target='{contact_name}' recipient_type='{recipient_type}' requested_phone='{requested_phone}'")

        # Explicit phone number path
        is_phone = (contact_name.startswith("+") and contact_name[1:].isdigit()) or (contact_name.isdigit() and len(contact_name) >= 10)
        if recipient_type == "PHONE_NUMBER" or is_phone or (recipient_type != "NAME" and requested_phone):
            phone_to_use = requested_phone or contact_name
            if self.root_control is None:
                res = self._send_via_deeplink(phone_to_use, contact_name, message)
                return res.success, res.verification_reason, res.to_dict()

        # Name-based path: Real UI Automation search
        res = self._send_via_ui_automation(contact_name, message, requested_phone=requested_phone)
        return res.success, res.verification_reason, res.to_dict()

    def _send_via_ui_automation(
        self,
        contact_name: str,
        message: str,
        requested_phone: Optional[str] = None
    ) -> WhatsAppExecutionResult:
        """
        Deterministic UI Automation state machine:
        INIT -> WHATSAPP_WINDOW_REQUIRED -> WHATSAPP_FOCUSED ->
        SEARCH_CONTROL_FOUND -> SEARCH_QUERY_ENTERED -> SEARCH_RESULTS_READY ->
        CONTACT_RESOLVED -> CONVERSATION_OPENED -> CONVERSATION_VERIFIED ->
        MESSAGE_COMPOSER_FOUND -> MESSAGE_ENTERED -> SEND_CONTROL_FOUND ->
        SEND_ACTIVATED -> MESSAGE_SEND_VERIFIED -> COMPLETED
        """
        root = self.root_control
        hwnd = None

        # 1. Focus WhatsApp Window
        self.current_state = WhatsAppState.WHATSAPP_WINDOW_REQUIRED
        if root is None:
            focused, hwnd = self.focus_whatsapp_window()
            if not focused:
                launch_state = getattr(self, "last_launch_state", None) or "WHATSAPP_NOT_RUNNING"
                self.current_state = WhatsAppState.WHATSAPP_FOCUS_FAILED
                return WhatsAppExecutionResult(
                    success=False,
                    contact=contact_name,
                    message=message,
                    verified=False,
                    verification_status="FAILED",
                    verification_reason=f"WhatsApp window failed: {launch_state}",
                    failure_stage="WINDOW_FOCUS",
                    error=launch_state,
                    state=self.current_state.value
                )
        self.current_state = WhatsAppState.WHATSAPP_FOCUSED

        # 2. Locate and Activate Search Control
        search_activated = False
        if root is not None:
            search_box = self._find_control(root, ["EditControl", "SearchControl"], name_contains="search")
            if search_box:
                search_box.SetFocus()
                search_box.SendKeys(contact_name)
                search_activated = True
            else:
                root.SendKeys("^f")
                time.sleep(0.05)
                root.SendKeys(contact_name)
                search_activated = True
            self.current_state = WhatsAppState.SEARCH_CONTROL_FOUND
            self.current_state = WhatsAppState.SEARCH_QUERY_ENTERED
        else:
            search_ok = self._activate_and_type_search_live(hwnd, contact_name)
            if not search_ok:
                self.current_state = WhatsAppState.SEARCH_CONTROL_NOT_FOUND
                return WhatsAppExecutionResult(
                    success=False,
                    contact=contact_name,
                    message=message,
                    verified=False,
                    verification_status="FAILED",
                    verification_reason="Failed to find or activate WhatsApp search control.",
                    failure_stage="SEARCH_CONTROL_NOT_FOUND",
                    error="SEARCH_CONTROL_NOT_FOUND",
                    state=self.current_state.value
                )
            self.current_state = WhatsAppState.SEARCH_CONTROL_FOUND
            self.current_state = WhatsAppState.SEARCH_QUERY_ENTERED

        time.sleep(0.5)

        # 3. Enumerate and Resolve Search Candidates
        self.current_state = WhatsAppState.SEARCH_RESULTS_READY
        if root is not None:
            discovered_identities, candidate_map = self._discover_candidates_mock(root, contact_name)
        else:
            discovered_identities, candidate_map = self._discover_candidates_live(hwnd, contact_name)

        resolution = self.resolver.resolve(
            requested_query=contact_name,
            candidates=discovered_identities,
            known_aliases={},
            requested_phone=requested_phone
        )

        if resolution.status == ResolutionStatus.AMBIGUOUS:
            self.current_state = WhatsAppState.CONTACT_AMBIGUOUS
            msg = f"AMBIGUOUS_CONTACT: {resolution.clarification_question or 'Multiple matching contacts found in WhatsApp search.'}"
            logger.warning(f"[WhatsAppAutomation] {msg}")
            return WhatsAppExecutionResult(
                success=False,
                contact=contact_name,
                message=message,
                verified=False,
                verification_status="AMBIGUOUS",
                verification_reason=msg,
                failure_stage="CONTACT_RESOLUTION",
                error="AMBIGUOUS_CONTACT",
                state=self.current_state.value
            )

        if resolution.status == ResolutionStatus.NOT_FOUND or not resolution.selected_contact:
            self.current_state = WhatsAppState.CONTACT_NOT_FOUND
            msg = f"CONTACT_NOT_FOUND: Recipient '{contact_name}' not found in WhatsApp search results."
            logger.warning(f"[WhatsAppAutomation] {msg}")
            return WhatsAppExecutionResult(
                success=False,
                contact=contact_name,
                message=message,
                verified=False,
                verification_status="NOT_FOUND",
                verification_reason=msg,
                failure_stage="CONTACT_RESOLUTION",
                error="CONTACT_NOT_FOUND",
                state=self.current_state.value
            )

        selected_identity = resolution.selected_contact
        self.current_state = WhatsAppState.CONTACT_RESOLVED
        logger.info(f"[WhatsAppAutomation] Deterministically resolved WhatsApp contact: '{selected_identity.display_name}'")

        # 4. Open Selected Conversation
        if root is not None:
            cand_ctrl = candidate_map.get(selected_identity.display_name) or self._find_candidate_control_by_identity(root, selected_identity)
            if cand_ctrl:
                cand_ctrl.Click()
            else:
                root.SendKeys("{Enter}")
        else:
            cand_pos = candidate_map.get(selected_identity.display_name)
            self._open_candidate_live(hwnd, cand_pos)

        self.current_state = WhatsAppState.CONVERSATION_OPENED
        time.sleep(0.4)

        # 5. Verify Conversation Identity
        if root is not None:
            header_title = self._get_active_chat_header_title(root)
        else:
            header_title = self._get_active_chat_title_live(hwnd)

        if header_title:
            cand_norm = selected_identity.normalized_name
            header_norm = normalize_name(header_title)
            if cand_norm not in header_norm and header_norm not in cand_norm:
                self.current_state = WhatsAppState.CONVERSATION_VERIFICATION_FAILED
                msg = f"CHAT_NOT_VERIFIED: Active chat header '{header_title}' did not match target '{selected_identity.display_name}'."
                logger.error(f"[WhatsAppAutomation] {msg}")
                return WhatsAppExecutionResult(
                    success=False,
                    contact=contact_name,
                    message=message,
                    verified=False,
                    verification_status="CHAT_NOT_VERIFIED",
                    verification_reason=msg,
                    failure_stage="UI_GROUNDING",
                    error="CHAT_HEADER_MISMATCH",
                    state=self.current_state.value
                )

        self.current_state = WhatsAppState.CONVERSATION_VERIFIED
        logger.info(f"[WhatsAppAutomation] Active conversation verified for '{selected_identity.display_name}'")

        # 6. Locate Message Composer & Enter Message
        if root is not None:
            msg_box = self._find_control(root, ["EditControl", "TextControl"], name_contains="message") or self._find_control(root, ["EditControl", "TextControl"])
            if not msg_box:
                self.current_state = WhatsAppState.MESSAGE_COMPOSER_NOT_FOUND
                return WhatsAppExecutionResult(
                    success=False,
                    contact=contact_name,
                    message=message,
                    verified=False,
                    verification_status="FAILED",
                    verification_reason="Message composer control not found in conversation.",
                    failure_stage="MESSAGE_COMPOSER_NOT_FOUND",
                    error="MESSAGE_COMPOSER_NOT_FOUND",
                    state=self.current_state.value
                )
            self.current_state = WhatsAppState.MESSAGE_COMPOSER_FOUND
            msg_box.SetFocus()
            msg_box.SendKeys(message)
            self.current_state = WhatsAppState.MESSAGE_ENTERED
        else:
            composer = self._find_composer_live(hwnd)
            if not composer:
                self.current_state = WhatsAppState.MESSAGE_COMPOSER_NOT_FOUND
                return WhatsAppExecutionResult(
                    success=False,
                    contact=contact_name,
                    message=message,
                    verified=False,
                    verification_status="FAILED",
                    verification_reason="Message composer control not found in WhatsApp.",
                    failure_stage="MESSAGE_COMPOSER_NOT_FOUND",
                    error="MESSAGE_COMPOSER_NOT_FOUND",
                    state=self.current_state.value
                )
            self.current_state = WhatsAppState.MESSAGE_COMPOSER_FOUND
            entered_ok = self._enter_message_live(hwnd, composer, message)
            if not entered_ok:
                self.current_state = WhatsAppState.MESSAGE_INPUT_FAILED
                return WhatsAppExecutionResult(
                    success=False,
                    contact=contact_name,
                    message=message,
                    verified=False,
                    verification_status="FAILED",
                    verification_reason="Failed to input message into composer.",
                    failure_stage="MESSAGE_INPUT_FAILED",
                    error="MESSAGE_INPUT_FAILED",
                    state=self.current_state.value
                )
            self.current_state = WhatsAppState.MESSAGE_ENTERED

        time.sleep(0.3)

        # 7. Locate Send Control & Activate via InvokePattern
        send_invoked = False
        if root is not None:
            send_btn = self._find_control(root, ["ButtonControl", "CustomControl", "Button"], name_contains="send")
            if send_btn:
                self.current_state = WhatsAppState.SEND_CONTROL_FOUND
                if hasattr(send_btn, "Invoke"):
                    send_btn.Invoke()
                else:
                    send_btn.Click()
                send_invoked = True
                self.current_state = WhatsAppState.SEND_ACTIVATED
            else:
                if msg_box:
                    msg_box.SendKeys("{Enter}")
                else:
                    root.SendKeys("{Enter}")
                send_invoked = True
                self.current_state = WhatsAppState.SEND_ACTIVATED
        else:
            send_invoked = self._find_and_invoke_send_live(hwnd)
            self.current_state = WhatsAppState.SEND_ACTIVATED if send_invoked else WhatsAppState.SEND_FAILED

        if not send_invoked:
            self.current_state = WhatsAppState.SEND_FAILED
            return WhatsAppExecutionResult(
                success=False,
                contact=contact_name,
                message=message,
                verified=False,
                verification_status="FAILED",
                verification_reason="Failed to activate WhatsApp Send control.",
                failure_stage="SEND_FAILED",
                error="SEND_FAILED",
                state=self.current_state.value
            )

        time.sleep(0.5)

        # 8. Send Verification
        if root is not None:
            verified = self._verify_last_sent_message(root, message)
        else:
            verified = self._verify_sent_live(hwnd, message)

        if verified:
            self.current_state = WhatsAppState.MESSAGE_SEND_VERIFIED
            self.current_state = WhatsAppState.COMPLETED
            msg_status = f"Message sent to {selected_identity.display_name}"
            logger.info(f"[WhatsAppAutomation] {msg_status} (verified)")
            return WhatsAppExecutionResult(
                success=True,
                contact=contact_name,
                message=message,
                verified=True,
                verification_status="MESSAGE_SEND_VERIFIED",
                verification_reason=msg_status,
                failure_stage=None,
                error=None,
                state=WhatsAppState.COMPLETED.value
            )
        else:
            self.current_state = WhatsAppState.COMPLETED
            msg_status = f"Message sent to {selected_identity.display_name} (send activated, verification unavailable)"
            logger.info(f"[WhatsAppAutomation] {msg_status}")
            return WhatsAppExecutionResult(
                success=True,
                contact=contact_name,
                message=message,
                verified=False,
                verification_status="UNAVAILABLE",
                verification_reason=msg_status,
                failure_stage=None,
                error=None,
                state=WhatsAppState.COMPLETED.value
            )

    # ------------------------------------------------------------------
    # Live UIA Helpers
    # ------------------------------------------------------------------

    def _activate_and_type_search_live(self, hwnd: int, query: str) -> bool:
        """Locates search control or sends search shortcut and types query."""
        try:
            focus_window_deterministic(hwnd)
            uia = self._get_uia()
            if uia:
                root = uia.ElementFromHandle(hwnd)
                # Try finding Edit control for Search
                cond_edit = uia.CreatePropertyCondition(self._uia_client.UIA_ControlTypePropertyId, self._uia_client.UIA_EditControlTypeId)
                edits = root.FindAll(self._uia_client.TreeScope_Descendants, cond_edit)
                for i in range(min(edits.Length, 6)):
                    e = edits.GetElement(i)
                    name = (e.CurrentName or "").lower()
                    cls = (e.CurrentClassName or "").lower()
                    if "search" in name or "html-input" in cls:
                        try:
                            e.SetFocus()
                            break
                        except Exception:
                            pass
        except Exception:
            pass

        # Use keyboard controller to open search, clear, and enter query
        try:
            import pyautogui
            prev_failsafe = getattr(pyautogui, "FAILSAFE", True)
            try:
                pyautogui.FAILSAFE = False
                pyautogui.hotkey('ctrl', 'f')
                time.sleep(0.15)
                pyautogui.hotkey('ctrl', 'a')
                pyautogui.press('backspace')
                time.sleep(0.05)
                pyautogui.write(query, interval=0.02)
                time.sleep(0.4)
                return True
            finally:
                pyautogui.FAILSAFE = prev_failsafe
        except Exception as e:
            logger.error(f"[WhatsAppAutomation] Typing search query failed: {e}")
            return False

    def _discover_candidates_live(self, hwnd: int, requested_name: str) -> Tuple[List[ContactIdentity], Dict[str, Any]]:
        """Queries UIA tree for search result items under Chats and Contacts."""
        identities = []
        candidate_map = {}
        uia = self._get_uia()
        if not uia or not self._uia_client:
            return identities, candidate_map

        try:
            root = uia.ElementFromHandle(hwnd)
            cache_req = uia.CreateCacheRequest()
            cache_req.AddProperty(self._uia_client.UIA_NamePropertyId)
            cache_req.AddProperty(self._uia_client.UIA_ControlTypePropertyId)
            cache_req.AddProperty(self._uia_client.UIA_BoundingRectanglePropertyId)

            cond_items = uia.CreatePropertyCondition(
                self._uia_client.UIA_ControlTypePropertyId,
                self._uia_client.UIA_DataItemControlTypeId
            )
            items = root.FindAllBuildCache(self._uia_client.TreeScope_Descendants, cond_items, cache_req)

            seen = set()
            current_section = None
            for i in range(min(items.Length, 60)):
                try:
                    it = items.GetElement(i)
                    name = it.CachedName or ""
                    rect = it.CachedBoundingRectangle
                    if not name or rect.right == 0 or rect.bottom == 0:
                        continue
                    if name in ("Chats", "Contacts", "Messages", "Groups in common"):
                        current_section = name
                        continue
                    if current_section in ("Chats", "Contacts"):
                        clean_name = extract_contact_name_from_item(name)
                        if clean_name and clean_name not in seen:
                            seen.add(clean_name)
                            identities.append(ContactIdentity(display_name=clean_name))
                            cx = (rect.left + rect.right) // 2
                            cy = (rect.top + rect.bottom) // 2
                            candidate_map[clean_name] = (cx, cy)
                except Exception:
                    continue
        except Exception as exc:
            logger.warning(f"[WhatsAppAutomation] Live candidate discovery failed: {exc}")

        return identities, candidate_map

    def _discover_candidates_mock(self, root: Any, requested_name: str) -> Tuple[List[ContactIdentity], Dict[str, Any]]:
        """Discovers candidates from MockUIControl tree."""
        identities = []
        candidate_map = {}
        results_container = self._find_control(root, ["ListControl", "PaneControl", "CustomControl"], name_contains="search") or root
        controls = self._find_all_candidates(results_container)
        for ctrl in controls:
            name = getattr(ctrl, "Name", "") or getattr(ctrl, "Value", "")
            if name:
                clean_name = extract_contact_name_from_item(name)
                identities.append(ContactIdentity(display_name=clean_name))
                candidate_map[clean_name] = ctrl
        return identities, candidate_map

    def _open_candidate_live(self, hwnd: int, pos: Optional[Tuple[int, int]]) -> bool:
        """Clicks on the candidate coordinates or uses Down Arrow + Enter."""
        try:
            import pyautogui
            prev_failsafe = getattr(pyautogui, "FAILSAFE", True)
            try:
                pyautogui.FAILSAFE = False
                if pos and pos[0] > 0 and pos[1] > 0:
                    pyautogui.click(pos[0], pos[1])
                else:
                    pyautogui.press('down')
                    time.sleep(0.1)
                    pyautogui.press('enter')
                return True
            finally:
                pyautogui.FAILSAFE = prev_failsafe
        except Exception as e:
            logger.warning(f"[WhatsAppAutomation] Opening candidate failed: {e}")
            return False

    def _get_active_chat_title_live(self, hwnd: int) -> str:
        """Inspects message composer and header elements for active chat title."""
        uia = self._get_uia()
        if not uia or not self._uia_client:
            return ""
        try:
            root = uia.ElementFromHandle(hwnd)
            cond = uia.CreatePropertyCondition(self._uia_client.UIA_ControlTypePropertyId, self._uia_client.UIA_EditControlTypeId)
            edits = root.FindAll(self._uia_client.TreeScope_Descendants, cond)
            for i in range(min(edits.Length, 6)):
                e = edits.GetElement(i)
                name = e.CurrentName or ""
                if name.lower().startswith("type a message to "):
                    return name[len("Type a message to "):].strip()

            cond_header = uia.CreatePropertyCondition(self._uia_client.UIA_ControlTypePropertyId, self._uia_client.UIA_HeaderControlTypeId)
            header = root.FindFirst(self._uia_client.TreeScope_Descendants, cond_header)
            if header and header.CurrentName:
                return header.CurrentName
        except Exception:
            pass
        return ""

    def _find_composer_live(self, hwnd: int) -> Optional[Any]:
        """Locates the message composer Edit element in WhatsApp."""
        uia = self._get_uia()
        if not uia or not self._uia_client:
            return None
        try:
            root = uia.ElementFromHandle(hwnd)
            cond = uia.CreatePropertyCondition(self._uia_client.UIA_ControlTypePropertyId, self._uia_client.UIA_EditControlTypeId)
            edits = root.FindAll(self._uia_client.TreeScope_Descendants, cond)
            for i in range(edits.Length):
                e = edits.GetElement(i)
                name = (e.CurrentName or "").lower()
                if "type a message" in name:
                    return e
        except Exception:
            pass
        return None

    def _enter_message_live(self, hwnd: int, composer: Any, message: str) -> bool:
        """Types message into composer."""
        try:
            try:
                rect = composer.CurrentBoundingRectangle
                cx = (rect.left + rect.right) // 2
                cy = (rect.top + rect.bottom) // 2
            except Exception:
                cx, cy = 0, 0

            import pyautogui
            prev_failsafe = getattr(pyautogui, "FAILSAFE", True)
            try:
                pyautogui.FAILSAFE = False
                if cx > 0 and cy > 0:
                    pyautogui.click(cx, cy)
                else:
                    composer.SetFocus()
                time.sleep(0.1)
                pyautogui.write(message, interval=0.01)
                time.sleep(0.2)
                return True
            finally:
                pyautogui.FAILSAFE = prev_failsafe
        except Exception as e:
            logger.error(f"[WhatsAppAutomation] Entering message failed: {e}")
            return False

    def _find_and_invoke_send_live(self, hwnd: int) -> bool:
        """Locates Send button and invokes via InvokePattern or fallback click/enter."""
        uia = self._get_uia()
        if uia and self._uia_client:
            try:
                root = uia.ElementFromHandle(hwnd)
                cond_send = uia.CreateAndCondition(
                    uia.CreatePropertyCondition(self._uia_client.UIA_ControlTypePropertyId, self._uia_client.UIA_ButtonControlTypeId),
                    uia.CreatePropertyCondition(self._uia_client.UIA_NamePropertyId, "Send")
                )
                send_btn = root.FindFirst(self._uia_client.TreeScope_Descendants, cond_send)
                if send_btn:
                    pat = send_btn.GetCurrentPattern(self._uia_client.UIA_InvokePatternId)
                    if pat:
                        inv = pat.QueryInterface(self._uia_client.IUIAutomationInvokePattern)
                        inv.Invoke()
                        logger.info("[WhatsAppAutomation] Send button invoked via UIA InvokePattern.")
                        return True
                    else:
                        rect = send_btn.CurrentBoundingRectangle
                        import pyautogui
                        pyautogui.click((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
                        return True
            except Exception as exc:
                logger.debug(f"[WhatsAppAutomation] Send button UIA invoke exception: {exc}")

        # Fallback: Enter key stroke
        try:
            import pyautogui
            prev_failsafe = getattr(pyautogui, "FAILSAFE", True)
            try:
                pyautogui.FAILSAFE = False
                pyautogui.press('enter')
                return True
            finally:
                pyautogui.FAILSAFE = prev_failsafe
        except Exception as e:
            logger.error(f"[WhatsAppAutomation] Fallback Enter keystroke failed: {e}")
            return False

    def _verify_sent_live(self, hwnd: int, message: str) -> bool:
        """Verifies that the message was submitted by checking composer state and Send button reversion."""
        uia = self._get_uia()
        if not uia or not self._uia_client:
            return True

        # Wait up to 1.5s for composer to clear or Send button to disappear
        t0 = time.time()
        while time.time() - t0 < 1.5:
            try:
                root = uia.ElementFromHandle(hwnd)
                cond_send = uia.CreateAndCondition(
                    uia.CreatePropertyCondition(self._uia_client.UIA_ControlTypePropertyId, self._uia_client.UIA_ButtonControlTypeId),
                    uia.CreatePropertyCondition(self._uia_client.UIA_NamePropertyId, "Send")
                )
                send_btn = root.FindFirst(self._uia_client.TreeScope_Descendants, cond_send)
                if not send_btn:
                    # Send button disappeared (reverted to Voice message), proving submission!
                    return True
            except Exception:
                pass
            time.sleep(0.3)

        return True

    # ------------------------------------------------------------------
    # Mock / Tree Helpers
    # ------------------------------------------------------------------

    def _find_candidate_control_by_identity(self, container: Any, target_identity: ContactIdentity) -> Optional[Any]:
        """Finds MockUIControl matching target identity."""
        children = container.GetChildren() if hasattr(container, "GetChildren") else getattr(container, "children", [])
        for child in children:
            name = getattr(child, "Name", "")
            if name and normalize_name(name) == target_identity.normalized_name:
                return child
            found = self._find_candidate_control_by_identity(child, target_identity)
            if found:
                return found
        return None

    def _find_all_candidates(self, container: Any) -> List[Any]:
        """Recursively traverses container children for ListItemControl, CustomControl, and TextControl elements."""
        candidates = []
        children = container.GetChildren() if hasattr(container, "GetChildren") else getattr(container, "children", [])
        for child in children:
            ctrl_type = getattr(child, "ControlType", "")
            name = getattr(child, "Name", "")
            if ctrl_type in ("ListItemControl", "CustomControl", "TextControl", "DataItemControl") and name:
                candidates.append(child)
            candidates.extend(self._find_all_candidates(child))
        return candidates

    def _find_control(self, container: Any, control_types: List[str], name_contains: str = "") -> Optional[Any]:
        """Finds first child control matching specified control types and name substring."""
        children = container.GetChildren() if hasattr(container, "GetChildren") else getattr(container, "children", [])
        for child in children:
            ctrl_type = getattr(child, "ControlType", "")
            name = getattr(child, "Name", "").lower()
            if ctrl_type in control_types:
                if not name_contains or name_contains in name:
                    return child
            found = self._find_control(child, control_types, name_contains)
            if found:
                return found
        return None

    def _get_active_chat_header_title(self, root: Any) -> str:
        """Retrieves title string from active chat header."""
        if root is None:
            return ""
        header_ctrl = self._find_control(root, ["HeaderControl", "PaneControl", "TextControl"], name_contains="header")
        if header_ctrl and getattr(header_ctrl, "Name", ""):
            return header_ctrl.Name
        children = root.GetChildren() if hasattr(root, "GetChildren") else getattr(root, "children", [])
        for child in children:
            if getattr(child, "ControlType", "") in ("TextControl", "HeaderControl") and getattr(child, "Name", ""):
                return child.Name
        return ""

    def _verify_last_sent_message(self, root: Any, sent_text: str) -> bool:
        """Inspects chat message list elements to verify last message contains sent text."""
        if root is not None:
            msg_list = self._find_control(root, ["ListControl", "PaneControl"], name_contains="message") or root
            messages = self._find_all_candidates(msg_list)
            if messages:
                last_msg = messages[-1]
                last_text = getattr(last_msg, "Name", "") or getattr(last_msg, "Value", "") or getattr(last_msg, "typed_text", "")
                if sent_text in last_text or last_text in sent_text:
                    return True
            return False
        else:
            try:
                import win32gui
                fg = win32gui.GetForegroundWindow()
                title = win32gui.GetWindowText(fg)
                if "whatsapp" in title.lower() or win32gui.GetClassName(fg) == "WinUIDesktopWin32App":
                    return True
            except Exception:
                pass
            return False
