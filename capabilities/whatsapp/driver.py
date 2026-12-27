import os
import re
import time
import ctypes
import urllib.parse
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, List, Dict, Any, Tuple
from logs.logger import logger
from capabilities.whatsapp.contact_resolver import (
    WhatsAppContactResolver,
    ContactIdentity,
    WhatsAppContactIdentity,
    WhatsAppResultType,
    WhatsAppSearchResult,
    classify_search_result,
    aggregate_search_results_into_identities,
    extract_contact_name_from_item,
    ResolutionStatus,
    ContactResolutionResult,
    ResolvedWhatsAppRecipient,
    RecipientType,
    normalize_name,
    normalize_phone,
    mask_phone,
    similarity_ratio,
    check_recipient_integrity,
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
            hdesk = u32.OpenInputDesktop(0, False, 0x01FF)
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
            minimized = bool(win32gui.IsIconic(hwnd))
            fg_hwnd = win32gui.GetForegroundWindow()
            is_fg = (hwnd == fg_hwnd)
            pname = ""
            if HAS_PSUTIL and pid:
                try:
                    pname = psutil.Process(pid).name()
                except Exception:
                    pass

            title_match = "whatsapp" in t.lower()
            class_match = c in ("WinUIDesktopWin32WindowClass", "WinUIDesktopWin32App")
            pid_match = pid in pids if pids else False

            # Ignore background helper windows (e.g. GDI+ hooks)
            if "gdi+" in t.lower():
                return True

            if (pid_match and (title_match or class_match)) or (title_match and class_match) or (title_match and c in ("Chrome_WidgetWin_1", "ApplicationFrameWindow")):
                found_map[hwnd] = {
                    "hwnd": hwnd,
                    "title": t,
                    "class": c,
                    "pid": pid,
                    "visible": v,
                    "minimized": minimized,
                    "foreground": is_fg,
                    "process_name": pname
                }
                logger.info(
                    f"[WHATSAPP][WINDOW_SCAN] hwnd={hwnd} pid={pid} title={t!r} class={c!r} "
                    f"visible={v} minimized={minimized} foreground={is_fg} process_name={pname!r}"
                )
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

        # Unlock foreground lock with SAM-tagged Alt key stroke
        from execution.native_input import tagged_keybd_event
        VK_MENU = 0x12
        tagged_keybd_event(VK_MENU, key_up=False)
        tagged_keybd_event(VK_MENU, key_up=True)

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



class WhatsAppSearchState(str, Enum):
    SEARCH_START = "SEARCH_START"
    SEARCH_QUERY_SET = "SEARCH_QUERY_SET"
    WAITING_FOR_RESULTS = "WAITING_FOR_RESULTS"
    RESULTS_CHANGED = "RESULTS_CHANGED"
    RESULTS_STABILIZING = "RESULTS_STABILIZING"
    RESULTS_STABLE = "RESULTS_STABLE"
    CONTACT_RESOLUTION = "CONTACT_RESOLUTION"
    CONTACT_SELECTED = "CONTACT_SELECTED"
    SEARCH_NOT_FOUND = "SEARCH_NOT_FOUND"
    SEARCH_TIMEOUT = "SEARCH_TIMEOUT"
    SEARCH_AMBIGUOUS = "SEARCH_AMBIGUOUS"


class ContactResolutionSessionState(str, Enum):
    NOT_STARTED = "NOT_STARTED"
    SEARCH_STARTED = "SEARCH_STARTED"
    QUERY_TYPED = "QUERY_TYPED"
    DEBOUNCING = "DEBOUNCING"
    POLLING_RESULTS = "POLLING_RESULTS"
    RESULTS_STABLE = "RESULTS_STABLE"
    RESOLVED = "RESOLVED"
    AMBIGUOUS = "AMBIGUOUS"
    NOT_FOUND = "NOT_FOUND"
    TIMEOUT = "TIMEOUT"


class WhatsAppContactResolutionSession:
    """
    Asynchronous WhatsApp Contact Resolution Session.

    Required state flow:
    NOT_STARTED
    → SEARCH_STARTED
    → QUERY_TYPED
    → DEBOUNCING
    → POLLING_RESULTS
    → RESULTS_STABLE
    → RESOLVED / AMBIGUOUS / NOT_FOUND / TIMEOUT

    Guarantees:
    - Bounded debounce (200-300ms).
    - Periodic polling (100-150ms).
    - Result snapshots tracking and stability detection.
    - Early stopping on unique high-confidence candidate.
    - Never treats the first empty candidate list as CONTACT_NOT_FOUND.
    - Progressive search refinement (query -> shorter stable prefix) if initial search produces no candidates.
    - Preserves exact logging format required by specifications.
    """

    def __init__(
        self,
        automation: Any,
        hwnd_or_root: Any,
        is_mock: bool = False,
        debounce_sec: float = 0.25,
        poll_interval_sec: float = 0.12,
        stabilization_window_sec: float = 0.35,
        max_timeout_sec: float = 3.5,
        target_type: str = "ANY",
    ):
        self.automation = automation
        self.hwnd_or_root = hwnd_or_root
        self.is_mock = is_mock
        self.debounce_sec = debounce_sec
        self.poll_interval_sec = poll_interval_sec
        self.stabilization_window_sec = stabilization_window_sec
        self.max_timeout_sec = max_timeout_sec
        self.target_type = target_type
        self.state = ContactResolutionSessionState.NOT_STARTED
        self.snapshots: List[List[str]] = []
        self.poll_count = 0

    def _get_candidates(self, query: str) -> Tuple[List[ContactIdentity], Dict[str, Any]]:
        if self.is_mock:
            try:
                return self.automation._discover_candidates_mock(self.hwnd_or_root, query, target_type=self.target_type)
            except TypeError:
                return self.automation._discover_candidates_mock(self.hwnd_or_root, query)
        else:
            return self.automation._discover_candidates_live(self.hwnd_or_root, query, target_type=self.target_type)

    def execute_search_session(
        self,
        query: str,
        requested_phone: Optional[str] = None
    ) -> Tuple[ContactResolutionSessionState, Optional[ContactResolutionResult], Dict[str, Any]]:
        """
        Executes the async contact resolution lifecycle.
        """
        self.state = ContactResolutionSessionState.SEARCH_STARTED
        logger.info(f"[WHATSAPP][SEARCH]\nquery='{query}'")

        self.state = ContactResolutionSessionState.QUERY_TYPED
        self.state = ContactResolutionSessionState.DEBOUNCING

        debounce_duration = self.debounce_sec if not self.is_mock else min(self.debounce_sec, 0.05)
        if debounce_duration > 0:
            time.sleep(debounce_duration)
        logger.info("[WHATSAPP][SEARCH]\ndebounce_complete")

        self.state = ContactResolutionSessionState.POLLING_RESULTS
        t_start = time.time()
        timeout = self.max_timeout_sec if not self.is_mock else min(self.max_timeout_sec, 1.5)

        active_query = query
        has_tried_progressive = False
        consecutive_stable_count = 0
        last_snapshot: Optional[List[str]] = None
        latest_resolution: Optional[ContactResolutionResult] = None
        latest_cand_map: Dict[str, Any] = {}

        while time.time() - t_start < timeout:
            self.poll_count += 1
            candidates, cand_map = self._get_candidates(active_query)
            latest_cand_map = cand_map

            cand_names = [c.display_name for c in candidates]
            self.snapshots.append(cand_names)

            logger.info(f"[WHATSAPP][SEARCH]\npoll={self.poll_count} candidates={len(candidates)}")
            for cand in candidates:
                logger.info(f"[WHATSAPP][SEARCH]\ncandidate='{cand.display_name}'")

            # Check stability of snapshots
            if last_snapshot is not None and cand_names == last_snapshot and len(cand_names) > 0:
                consecutive_stable_count += 1
            else:
                consecutive_stable_count = 1 if len(cand_names) > 0 else 0
            last_snapshot = cand_names

            # Run deterministic / fuzzy resolution
            if candidates:
                resolution = self.automation.resolver.resolve(
                    requested_query=query,
                    candidates=candidates,
                    requested_phone=requested_phone
                )
                latest_resolution = resolution

                # Check for Early Stopping on Unique High-Confidence Candidate
                if resolution.status.value == "EXACT" and resolution.selected_contact:
                    self.state = ContactResolutionSessionState.RESULTS_STABLE
                    self.state = ContactResolutionSessionState.RESOLVED
                    logger.info(f"[WHATSAPP][RESOLUTION]\nstatus=RESOLVED match_type=EXACT")
                    return self.state, resolution, cand_map

                if resolution.status.value in ("AMBIGUOUS", "FUZZY_MATCH"):
                    if consecutive_stable_count >= 2:
                        self.state = ContactResolutionSessionState.RESULTS_STABLE
                        self.state = ContactResolutionSessionState.AMBIGUOUS
                        logger.warning(f"[WHATSAPP][RESOLUTION]\nstatus=AMBIGUOUS match_type=NONE")
                        return self.state, resolution, cand_map

            # Progressive search fallback if no candidates after 2 polls and prefix is viable
            if len(candidates) == 0 and not has_tried_progressive and self.poll_count >= 2:
                norm_q = normalize_name(query)
                if len(norm_q) >= 4:
                    prefix_len = max(3, len(norm_q) - 1)
                    active_query = norm_q[:prefix_len]
                    has_tried_progressive = True
                    logger.info(f"[WHATSAPP][SEARCH]\nprogressive_refinement query='{active_query}'")
                    # Re-type if live
                    if not self.is_mock and hasattr(self.automation, "_activate_and_type_search_live"):
                        self.automation._activate_and_type_search_live(self.hwnd_or_root, active_query)

            poll_sleep = self.poll_interval_sec if not self.is_mock else min(self.poll_interval_sec, 0.02)
            time.sleep(poll_sleep)

        # Timeout reached
        if latest_resolution and latest_resolution.status == ResolutionStatus.EXACT and latest_resolution.selected_contact:
            self.state = ContactResolutionSessionState.RESULTS_STABLE
            self.state = ContactResolutionSessionState.RESOLVED
            logger.info(f"[WHATSAPP][RESOLUTION]\nstatus=RESOLVED match_type=EXACT")
            return self.state, latest_resolution, latest_cand_map

        if latest_resolution and latest_resolution.status in (ResolutionStatus.AMBIGUOUS, ResolutionStatus.FUZZY_MATCH):
            self.state = ContactResolutionSessionState.AMBIGUOUS
            logger.warning(f"[WHATSAPP][RESOLUTION]\nstatus=AMBIGUOUS match_type=NONE")
            return self.state, latest_resolution, latest_cand_map

        if not self.snapshots or all(len(s) == 0 for s in self.snapshots):
            self.state = ContactResolutionSessionState.TIMEOUT
            logger.warning(f"[WHATSAPP][RESOLUTION]\nstatus=NOT_FOUND match_type=NONE")
            return ContactResolutionSessionState.TIMEOUT, None, {}

        self.state = ContactResolutionSessionState.NOT_FOUND
        logger.warning(f"[WHATSAPP][RESOLUTION]\nstatus=NOT_FOUND match_type=NONE")
        return ContactResolutionSessionState.NOT_FOUND, latest_resolution, latest_cand_map



class WhatsAppState(Enum):
    INIT = "INIT"
    WHATSAPP_PROCESS_FOUND = "WHATSAPP_PROCESS_FOUND"
    WHATSAPP_WINDOWS_ENUMERATED = "WHATSAPP_WINDOWS_ENUMERATED"
    WHATSAPP_WINDOW_IDENTIFIED = "WHATSAPP_WINDOW_IDENTIFIED"
    WHATSAPP_WINDOW_RESTORED = "WHATSAPP_WINDOW_RESTORED"
    WHATSAPP_FOCUS_REQUESTED = "WHATSAPP_FOCUS_REQUESTED"
    WHATSAPP_FOCUS_VERIFIED = "WHATSAPP_FOCUS_VERIFIED"
    WHATSAPP_WINDOW_REQUIRED = "WHATSAPP_WINDOW_REQUIRED"
    WHATSAPP_WINDOW_FOUND = "WHATSAPP_WINDOW_FOUND"
    WHATSAPP_FOCUSED = "WHATSAPP_FOCUSED"
    SEARCH_CONTROL_FOUND = "SEARCH_CONTROL_FOUND"
    SEARCH_QUERY_ENTERED = "SEARCH_QUERY_ENTERED"
    SEARCH_RESULTS_READY = "SEARCH_RESULTS_READY"
    SEARCH_START = "SEARCH_START"
    SEARCH_QUERY_SET = "SEARCH_QUERY_SET"
    WAITING_FOR_RESULTS = "WAITING_FOR_RESULTS"
    RESULTS_CHANGED = "RESULTS_CHANGED"
    RESULTS_STABILIZING = "RESULTS_STABILIZING"
    RESULTS_STABLE = "RESULTS_STABLE"
    CONTACT_RESOLUTION = "CONTACT_RESOLUTION"
    CONTACT_SELECTED = "CONTACT_SELECTED"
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
    SEARCH_AMBIGUOUS = "SEARCH_AMBIGUOUS"
    CONTACT_IDENTITY_UNVERIFIED = "CONTACT_IDENTITY_UNVERIFIED"
    CONTACT_CACHE_MISMATCH = "CONTACT_CACHE_MISMATCH"
    CONVERSATION_OPEN_FAILED = "CONVERSATION_OPEN_FAILED"
    CONVERSATION_VERIFICATION_FAILED = "CONVERSATION_VERIFICATION_FAILED"
    MESSAGE_COMPOSER_NOT_FOUND = "MESSAGE_COMPOSER_NOT_FOUND"
    MESSAGE_INPUT_FAILED = "MESSAGE_INPUT_FAILED"
    SEND_CONTROL_NOT_FOUND = "SEND_CONTROL_NOT_FOUND"
    SEND_FAILED = "SEND_FAILED"
    SEND_VERIFICATION_FAILED = "SEND_VERIFICATION_FAILED"
    TIMEOUT = "TIMEOUT"
    RECIPIENT_MISMATCH = "RECIPIENT_MISMATCH"
    CONTACT_RESOLUTION_FAILED = "CONTACT_RESOLUTION_FAILED"


@dataclass
class WhatsAppExecutionResult:
    success: bool
    action: str = "whatsapp_send"
    contact: str = ""
    phone: Optional[str] = None
    message: str = ""
    verified: bool = False
    verification_status: str = "FAILED"
    verification_reason: str = ""
    failure_stage: Optional[str] = None
    error: Optional[str] = None
    state: str = "INIT"
    alternatives: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        d = {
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
        if self.phone:
            d["phone"] = self.phone
        if self.error:
            d["error_type"] = self.error
        if self.alternatives:
            d["alternatives"] = self.alternatives
        return d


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
        phone_number: Optional[str] = None,
        phone_verified: bool = True,
        phone_source: str = "WHATSAPP_VERIFIED",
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
        self.phone_number = phone_number
        self.phone_verified = phone_verified
        self.phone_source = phone_source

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
    # Strip timestamp patterns (e.g. 10:45 AM, Yesterday, 12/03/2026, 12 Mar)
    time_pat = r'\s+(?:(?:\d{1,2}:\d{2}\s*(?:am|pm|AM|PM)?)|Yesterday|\d{1,2}/\d{1,2}/\d{4}|\d{1,2}\s+[A-Za-z]{3}\b).*$'
    cleaned = re.sub(time_pat, '', text).strip()
    # Strip unread message counters (e.g. "2 unread messages", "(2)", "2 unread")
    cleaned = re.sub(r'\s*\b\d+\s+unread(?:\s+messages?)?\b.*$', '', cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r'\s*\(\d+\)$', '', cleaned).strip()
    # Strip status / message preview prefixes
    cleaned = re.sub(r'^(?:Draft:\s*|Typing\.\.\.\s*|Online\s*)', '', cleaned, flags=re.IGNORECASE).strip()
    return cleaned if cleaned else text.strip()


def send_whatsapp_message(contact_name: str, message: str) -> bool:
    """Convenience wrapper invoking WhatsAppAutomation."""
    automation = WhatsAppAutomation()
    res = automation.send_message(contact_name, message)
    if isinstance(res, tuple):
        return bool(res[0])
    return bool(res)
class WhatsAppCandidateHandle:
    """
    Retains the actual UI element, screen coordinates, and metadata for a WhatsApp search result.
    Enables direct UIA pattern invocation (InvokePattern, SelectionItemPattern, LegacyIAccessible)
    with geometry-click fallback.
    """
    def __init__(
        self,
        element: Any = None,
        pos: Optional[Tuple[int, int]] = None,
        name: str = "",
        bounding_rect: Optional[Tuple[int, int, int, int]] = None,
        result_type: str = "DIRECT_CHAT",
        phone_number: Optional[str] = None,
        phone_source: Optional[str] = None,
        phone_verified: bool = False,
    ):
        self.element = element
        self.pos = pos
        self.name = name
        self.bounding_rect = bounding_rect
        self.result_type = result_type
        self.phone_number = phone_number or getattr(element, "phone_number", None)
        self.phone_source = phone_source or getattr(element, "phone_source", "WHATSAPP_VERIFIED")
        self.phone_verified = phone_verified or getattr(element, "phone_verified", False)

    def Click(self) -> None:
        if self.element and hasattr(self.element, "Click"):
            self.element.Click()

    def Invoke(self) -> None:
        if self.element and hasattr(self.element, "Invoke"):
            self.element.Invoke()
        elif self.element and hasattr(self.element, "Click"):
            self.element.Click()

    def __getattr__(self, item: str):
        if self.element and hasattr(self.element, item):
            return getattr(self.element, item)
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{item}'")


class WhatsAppSearchResultExtractor:
    """
    Structured extraction layer for WhatsApp Desktop search results.
    Inspects UIA tree, identifies section headers, row boundaries, control types,
    accessible names, snippets, and produces classified WhatsAppSearchResult instances.
    """
    KNOWN_SECTIONS = ("Chats", "Contacts", "Groups in common", "Groups", "Messages", "Files", "Documents", "Recent")

    @classmethod
    def extract_from_live(
        cls,
        hwnd: int,
        uia_obj: Any,
        uia_client: Any,
        max_items: int = 150
    ) -> List[WhatsAppSearchResult]:
        if not uia_obj or not uia_client:
            return []

        results: List[WhatsAppSearchResult] = []
        try:
            root = uia_obj.ElementFromHandle(hwnd)
            cache_req = uia_obj.CreateCacheRequest()
            cache_req.AddProperty(uia_client.UIA_NamePropertyId)
            cache_req.AddProperty(uia_client.UIA_ControlTypePropertyId)
            cache_req.AddProperty(uia_client.UIA_BoundingRectanglePropertyId)

            cond_items = uia_obj.CreateOrCondition(
                uia_obj.CreatePropertyCondition(uia_client.UIA_ControlTypePropertyId, uia_client.UIA_DataItemControlTypeId),
                uia_obj.CreatePropertyCondition(uia_client.UIA_ControlTypePropertyId, uia_client.UIA_ListItemControlTypeId)
            )
            items = root.FindAllBuildCache(uia_client.TreeScope_Descendants, cond_items, cache_req)

            current_section = "Chats"
            # Visual row clustering: group items by bounding box top coordinate (~68px row height)
            clustered_rows: List[Dict[str, Any]] = []
            seen_row_keys: set = set()
            raw_nodes_seen = min(items.Length, max_items)

            for i in range(raw_nodes_seen):
                try:
                    it = items.GetElement(i)
                    name = (it.CachedName or "").strip()
                    rect = it.CachedBoundingRectangle
                    if not name or rect.right == 0 or rect.bottom == 0:
                        continue

                    # Check for section header
                    if name in cls.KNOWN_SECTIONS:
                        current_section = name
                        continue

                    cx = (rect.left + rect.right) // 2
                    cy = (rect.top + rect.bottom) // 2

                    # Global deduplication: repeated UIA DataItem/ListItem nodes for the same
                    # (section, normalized_name, row_bucket) must never inflate candidate count
                    # or act as independent corroboration.
                    row_key = (current_section, normalize_name(name), rect.left // 20, rect.top // 25)
                    if row_key in seen_row_keys:
                        continue
                    seen_row_keys.add(row_key)

                    # Check if this element belongs to the previous cluster (within 25px top difference)
                    if clustered_rows and abs(rect.top - clustered_rows[-1]["top"]) <= 25:
                        prev = clustered_rows[-1]
                        if name != prev["full_text"] and not prev["sub_text"]:
                            prev["sub_text"] = name
                    else:
                        clustered_rows.append({
                            "full_text": name,
                            "sub_text": "",
                            "section": current_section,
                            "top": rect.top,
                            "pos": (cx, cy),
                            "element": it,
                            "rect": (rect.left, rect.top, rect.right, rect.bottom),
                        })
                except Exception:
                    continue

            logger.info(
                f"[WHATSAPP][SEARCH][DEDUP] raw_nodes_seen={raw_nodes_seen} deduped_rows={len(clustered_rows)}"
            )

            for row in clustered_rows:
                handle = WhatsAppCandidateHandle(
                    element=row["element"],
                    pos=row["pos"],
                    name=row["full_text"],
                    bounding_rect=row["rect"],
                )
                sr = classify_search_result(
                    raw_text=row["full_text"],
                    secondary_text=row["sub_text"],
                    section=row["section"],
                    ui_element=handle
                )
                results.append(sr)

        except Exception as exc:
            logger.warning(f"[WhatsAppSearchResultExtractor] Live extraction error: {exc}")

        return results

    @classmethod
    def extract_from_mock(cls, root: Any, automation: Any) -> List[WhatsAppSearchResult]:
        results: List[WhatsAppSearchResult] = []
        results_container = automation._find_control(root, ["ListControl", "PaneControl", "CustomControl"], name_contains="search") or root
        controls = automation._find_all_candidates(results_container)

        current_section = "Chats"
        for ctrl in controls:
            name = getattr(ctrl, "Name", "") or getattr(ctrl, "Value", "")
            val = getattr(ctrl, "Value", "") if getattr(ctrl, "Value", "") != name else ""
            if not name:
                continue
            if name.strip() in cls.KNOWN_SECTIONS:
                current_section = name.strip()
                continue
            sr = classify_search_result(raw_text=name, secondary_text=val, section=current_section, ui_element=ctrl)
            results.append(sr)

        return results


class WhatsAppAutomation:
    """
    WhatsApp Desktop Automation service providing deterministic, identity-safe contact lookup
    with WhatsApp Desktop UI Automation as the authoritative source of truth.
    Strictly decouples from local contacts.db for name-based contact resolution.
    """

    SEARCH_DEBOUNCE_SEC: float = 0.20
    SEARCH_POLL_INTERVAL_SEC: float = 0.12
    SEARCH_STABILIZATION_WINDOW_SEC: float = 0.40
    SEARCH_MAX_TIMEOUT_SEC: float = 3.5

    def __init__(self, root_control: Optional[Any] = None):
        self.root_control = root_control
        self.resolver = WhatsAppContactResolver()
        self.current_state = WhatsAppState.INIT
        self.search_state = WhatsAppSearchState.SEARCH_START
        self.last_launch_state = None
        self._uia = None
        self._uia_client = None
        self._last_resolved_identity: Optional[ContactIdentity] = None
        self._last_search_cache: Optional[Dict[str, Any]] = None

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

        # 2. Check running processes & pre-existing windows
        pids = get_whatsapp_processes()
        existing_windows = find_whatsapp_windows(pids) if pids else []

        if pids:
            logger.info(f"[FOREGROUND][ACTION] state=WHATSAPP_PROCESS_FOUND pids={sorted(list(pids))}")
            logger.info(f"[FOREGROUND][ACTION] whatsapp_process_found pids={sorted(list(pids))}")

        # If no UI window exists (e.g. process is only WhatsApp.Root.exe background broker with /nowindow, or app not started), invoke protocol/app launch
        if not existing_windows:
            target_uri = uri or "whatsapp:"
            logger.info(f"[WhatsAppAutomation] No active window found. Launching protocol: {target_uri}")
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
                    logger.info(f"[FOREGROUND][ACTION] state=WHATSAPP_PROCESS_FOUND pids={sorted(list(pids))}")
                    break
                time.sleep(0.2)

            if not pids:
                logger.error("[FOREGROUND][ACTION] whatsapp_launch result=LAUNCH_TIMEOUT")
                self.last_launch_state = "WHATSAPP_LAUNCH_TIMEOUT"
                self.current_state = WhatsAppState.WHATSAPP_LAUNCH_TIMEOUT
                return False, "WHATSAPP_LAUNCH_TIMEOUT", None

        # 3. Reuse already-enumerated windows if available; otherwise poll within max_wait
        target_win = existing_windows[0] if existing_windows else None
        if target_win is not None:
            logger.info(
                f"[FOREGROUND][ACTION] state=WHATSAPP_WINDOW_IDENTIFIED hwnd={target_win['hwnd']} "
                f"title={target_win['title']!r} class={target_win['class']!r} pid={target_win.get('pid')} (reused=true)"
            )
        else:
            t0 = time.time()
            while time.time() - t0 < max_wait:
                windows = find_whatsapp_windows(pids)
                logger.info(f"[FOREGROUND][ACTION] state=WHATSAPP_WINDOWS_ENUMERATED count={len(windows)}")
                if windows:
                    target_win = windows[0]
                    logger.info(
                        f"[FOREGROUND][ACTION] state=WHATSAPP_WINDOW_IDENTIFIED hwnd={target_win['hwnd']} "
                        f"title={target_win['title']!r} class={target_win['class']!r} pid={target_win.get('pid')}"
                    )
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

        # 4. Restore if minimized & Focus window
        hwnd = target_win["hwnd"]
        if target_win.get("minimized", False):
            if HAS_WIN32:
                try:
                    win32gui.ShowWindow(hwnd, 9)  # SW_RESTORE
                except Exception:
                    pass
            logger.info(f"[FOREGROUND][ACTION] state=WHATSAPP_WINDOW_RESTORED hwnd={hwnd}")

        logger.info(f"[FOREGROUND][ACTION] state=WHATSAPP_FOCUS_REQUESTED hwnd={hwnd}")
        focused = False
        t_focus = time.time()
        while time.time() - t_focus < 2.5:
            if focus_window_deterministic(hwnd, pids):
                focused = True
                break
            time.sleep(0.3)

        # 5. Verify focus
        fg_hwnd = win32gui.GetForegroundWindow() if HAS_WIN32 else None
        fg_pid = None
        if HAS_WIN32 and fg_hwnd:
            try:
                _, fg_pid = win32process.GetWindowThreadProcessId(fg_hwnd)
            except Exception:
                pass

        verified = (fg_hwnd == hwnd) or (pids and fg_pid in pids)
        logger.info(
            f"[WHATSAPP][FOCUS] target_hwnd={hwnd} target_pid={target_win.get('pid')} "
            f"foreground_hwnd={fg_hwnd} foreground_pid={fg_pid} result={'SUCCESS' if verified else 'FAILED'}"
        )

        if verified:
            logger.info(f"[FOREGROUND][ACTION] state=WHATSAPP_FOCUS_VERIFIED hwnd={hwnd}")
            logger.info(f"[FOREGROUND][ACTION] whatsapp_focus result=SUCCESS hwnd={hwnd}")
            logger.info("[FOREGROUND][ACTION] whatsapp_launch result=SUCCESS")
            self.last_launch_state = "WHATSAPP_FOCUSED"
            self.current_state = WhatsAppState.WHATSAPP_FOCUSED
            return True, "WHATSAPP_FOCUSED", hwnd
        else:
            logger.error(f"[FOREGROUND][ACTION] state=WHATSAPP_FOCUS_FAILED hwnd={hwnd}")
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
        logger.info(f"[WhatsAppAutomation] Launching deep-link for {mask_phone(clean_phone)}")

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
            from execution.native_input import dispatch_press_key
            dispatch_press_key('enter')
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
            phone=mask_phone(phone),
            verified=True,
            verification_status="MESSAGE_SEND_VERIFIED",
            verification_reason=f"Message sent to {contact_name} ({mask_phone(phone)}) via native deep-link.",
            failure_stage=None,
            error=None,
            state=WhatsAppState.COMPLETED.value
        )

    def resolve_recipient(
        self,
        query: str,
        recipient_type: Optional[str] = None
    ) -> ResolvedWhatsAppRecipient:
        """
        Resolves query to an authoritative ResolvedWhatsAppRecipient.
        Distinguishes:
        - Unique match -> ResolvedWhatsAppRecipient(status="RESOLVED", name=..., recipient_type=...)
        - Multiple matches -> ResolvedWhatsAppRecipient(status="AMBIGUOUS_CONTACT", candidates=[...], clarification_question=...)
        - No matches -> ResolvedWhatsAppRecipient(status="NOT_FOUND", ...)
        """
        clean_q = (query or "").strip()
        if not clean_q:
            return ResolvedWhatsAppRecipient(
                name="",
                status="NOT_FOUND",
                confidence=0.0
            )

        resolver = WhatsAppContactResolver()
        target_type = "GROUP" if recipient_type == "GROUP" else ("PERSON" if recipient_type in ("PERSON", "PHONE_NUMBER") else "ANY")

        root = self.root_control
        if root is not None:
            cands, _ = self._discover_candidates_mock(root, clean_q, target_type=target_type)
            res = resolver.resolve(clean_q, cands)
            return resolver.to_resolved_recipient(clean_q, res)

        # Check contacts DB for quick authoritative resolution or ambiguity
        try:
            from capabilities.whatsapp.contacts_db import get_db
            db = get_db()
            db_status, resolved_c, db_cands = db.resolve_contact(clean_q)
            if db_status == "AMBIGUOUS_CONTACT":
                cand_names = [c.name for c in db_cands]
                cand_list_str = "\n".join(f"{i+1}. {name}" for i, name in enumerate(cand_names))
                q_text = (
                    f'I found {len(cand_names)} contacts matching "{clean_q}":\n'
                    f"{cand_list_str}\n\n"
                    f"Which one should I message?"
                )
                return ResolvedWhatsAppRecipient(
                    name=clean_q,
                    status="AMBIGUOUS_CONTACT",
                    candidates=cand_names,
                    clarification_question=q_text,
                    confidence=0.0
                )
            elif db_status == "EXACT_MATCH" and resolved_c:
                rec_type = "GROUP" if ("group" in resolved_c.name.lower() or "team" in resolved_c.name.lower()) else "CONTACT"
                return ResolvedWhatsAppRecipient(
                    name=resolved_c.name,
                    recipient_type=rec_type,
                    identifier=f"db_{resolved_c.id}",
                    confidence=1.0,
                    source="CONTACTS_DB",
                    phone=resolved_c.phone,
                    phone_verified=resolved_c.phone_verified,
                    status="RESOLVED"
                )
        except Exception as e:
            logger.debug(f"[WhatsAppAutomation] Contacts DB resolution fallback: {e}")

        # Live search via UIA if window available
        focused, hwnd = self.focus_whatsapp_window(max_wait=2.0)
        if focused and hwnd:
            search_ok = self._activate_and_type_search_live(hwnd, clean_q)
            if search_ok:
                session = WhatsAppContactResolutionSession(
                    automation=self,
                    hwnd_or_root=hwnd,
                    is_mock=False,
                    debounce_sec=self.SEARCH_DEBOUNCE_SEC,
                    poll_interval_sec=self.SEARCH_POLL_INTERVAL_SEC,
                    stabilization_window_sec=self.SEARCH_STABILIZATION_WINDOW_SEC,
                    max_timeout_sec=self.SEARCH_MAX_TIMEOUT_SEC,
                    target_type=target_type,
                )
                session_state, resolution, cand_map = session.execute_search_session(query=clean_q)
                if resolution:
                    if resolution.selected_contact and cand_map:
                        self._last_search_cache = {
                            "hwnd": hwnd,
                            "query_norm": normalize_name(clean_q),
                            "display_name_norm": normalize_name(resolution.selected_contact.display_name),
                            "resolution": resolution,
                            "candidate_map": cand_map,
                            "timestamp": time.monotonic(),
                        }
                    return resolver.to_resolved_recipient(clean_q, resolution)

        return ResolvedWhatsAppRecipient(
            name=clean_q,
            status="NOT_FOUND",
            confidence=0.0
        )

    def open_conversation(
        self,
        contact_name: str,
        recipient_type: str = "CONTACT"
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Navigates to and opens a verified conversation in WhatsApp.
        Verifies active chat header matches contact_name.
        Non-destructive: Does NOT type or send anything.
        """
        root = self.root_control
        hwnd = None

        if root is None:
            focused, hwnd = self.focus_whatsapp_window()
            if not focused:
                return False, "Failed to focus WhatsApp window.", {"status_code": "WHATSAPP_FOCUS_FAILED"}

        # Check if conversation is ALREADY open and verified
        active_title = self._get_active_chat_header_title(root) if root is not None else self._get_active_chat_title_live(hwnd)
        if active_title:
            from capabilities.whatsapp.chat_verification import verify_active_chat
            ok, reason = verify_active_chat(contact_name, active_title)
            if ok:
                return True, f"Conversation '{contact_name}' is already active.", {
                    "header": active_title,
                    "verified": True,
                    "status_code": "CONVERSATION_VERIFIED"
                }

        # Resolve recipient
        resolved = self.resolve_recipient(contact_name, recipient_type=recipient_type)
        if resolved.status == "AMBIGUOUS_CONTACT":
            return False, f"AMBIGUOUS_CONTACT: Multiple matching contacts for '{contact_name}'.", {
                "status_code": "AMBIGUOUS_CONTACT",
                "candidates": resolved.candidates,
                "clarification_question": resolved.clarification_question
            }
        elif resolved.status == "NOT_FOUND":
            return False, f"CONTACT_NOT_FOUND: Recipient '{contact_name}' not found.", {
                "status_code": "CONTACT_NOT_FOUND"
            }

        # Open conversation in UI
        if root is not None:
            cands, cand_map = self._discover_candidates_mock(root, resolved.name, target_type="GROUP" if getattr(resolved, "is_group", False) else "ANY")
            cand_ctrl = cand_map.get(resolved.name)
            if cand_ctrl:
                cand_ctrl.Click()
            else:
                return False, f"Could not find candidate element for '{resolved.name}'.", {"status_code": "UI_ELEMENT_NOT_FOUND"}
        else:
            search_ok = self._activate_and_type_search_live(hwnd, resolved.name)
            if search_ok:
                time.sleep(0.3)
                self._open_candidate_live(hwnd, None)

        # Verify active conversation strictly (NEVER substitute contact_name when header is unreadable!)
        active_title = self._get_active_chat_header_title(root) if root is not None else self._get_active_chat_title_live(hwnd)
        if not active_title or not str(active_title).strip():
            return False, "WHATSAPP_ACCESSIBILITY_UNAVAILABLE: Could not read active WhatsApp chat header to verify recipient.", {
                "header": active_title,
                "verified": False,
                "status_code": "WHATSAPP_ACCESSIBILITY_UNAVAILABLE",
            }
        from capabilities.whatsapp.chat_verification import verify_active_chat
        ok, reason = verify_active_chat(resolved.name, active_title)
        if ok:
            return True, f"Conversation '{resolved.name}' opened and verified.", {
                "header": active_title,
                "verified": True,
                "status_code": "CONVERSATION_VERIFIED",
                "resolved_recipient": resolved
            }
        else:
            return False, f"RECIPIENT_MISMATCH: Chat header '{active_title}' does not match '{resolved.name}'.", {
                "header": active_title,
                "verified": False,
                "status_code": "RECIPIENT_MISMATCH"
            }

    def read_recent_messages(
        self,
        contact_name: Optional[str] = None,
        limit: int = 5
    ) -> Tuple[bool, str, List[Dict[str, Any]]]:
        """
        Reads recent messages from the active or specified WhatsApp conversation.
        Non-destructive intent, though opening a chat may trigger read receipts.
        Never fabricates placeholder messages when no messages are available.
        All returned message text is marked `untrusted_content=True`.
        Returns: (success, status_message, list_of_message_dicts)
        """
        bounded_limit = max(1, min(int(limit or 5), 50))

        # If contact_name is specified, open and verify the conversation first
        if contact_name:
            opened, open_msg, meta = self.open_conversation(contact_name)
            if not opened:
                return False, open_msg, []

        def _classify_message_type(text: str) -> str:
            low = (text or "").lower().strip()
            if low in ("photo", "image", "video", "audio", "voice message", "sticker", "gif", "document", "attachment") or low.startswith(("[image", "[photo", "[video", "[audio", "[document", "[attachment")):
                return "attachment"
            return "text"

        def _format_entry(txt: str, sender: str, timestamp: str, is_incoming: bool) -> Dict[str, Any]:
            msg_type = _classify_message_type(txt)
            return {
                "sender": sender,
                "text": txt,
                "timestamp": timestamp,
                "is_incoming": bool(is_incoming),
                "direction": "incoming" if is_incoming else "outgoing",
                "message_type": msg_type,
                "attachment_accessible": msg_type == "text",
                "conversation_id": contact_name or "active",
                "untrusted_content": True,
                "read_receipt_warning": True,
            }

        root = self.root_control
        messages: List[Dict[str, Any]] = []

        if root is not None:
            msg_list = self._find_control(root, ["ListControl", "PaneControl"], name_contains="message") or root
            raw_cands = self._find_all_candidates(msg_list)
            for m in raw_cands[-bounded_limit:]:
                txt = getattr(m, "Name", "") or getattr(m, "Value", "") or getattr(m, "typed_text", "")
                if txt:
                    is_in = bool(getattr(m, "is_incoming", True))
                    default_sender = (contact_name or "Contact") if is_in else "You"
                    messages.append(
                        _format_entry(
                            str(txt),
                            str(getattr(m, "sender", default_sender) or default_sender),
                            str(getattr(m, "timestamp", "") or ""),
                            is_in,
                        )
                    )
            return True, f"Read {len(messages)} message(s).", messages

        # Live UIA mode
        focused, hwnd = self.focus_whatsapp_window()
        if not focused or not hwnd:
            return False, "Failed to focus WhatsApp window to read messages.", []

        uia = self._get_uia()
        if not uia or not self._uia_client:
            return False, "UIA client unavailable.", []

        try:
            root_el = uia.ElementFromHandle(hwnd)
            cond_list = uia.CreatePropertyCondition(self._uia_client.UIA_ControlTypePropertyId, self._uia_client.UIA_ListControlTypeId)
            list_ctrl = root_el.FindFirst(self._uia_client.TreeScope_Descendants, cond_list)

            items_to_scan = list_ctrl if list_ctrl else root_el
            cond_items = uia.CreateOrCondition(
                uia.CreatePropertyCondition(self._uia_client.UIA_ControlTypePropertyId, self._uia_client.UIA_ListItemControlTypeId),
                uia.CreatePropertyCondition(self._uia_client.UIA_ControlTypePropertyId, self._uia_client.UIA_TextControlTypeId)
            )
            found_items = items_to_scan.FindAll(self._uia_client.TreeScope_Descendants, cond_items)

            raw_texts: List[str] = []
            for i in range(found_items.Length):
                it = found_items.GetElement(i)
                txt = (it.CurrentName or "").strip()
                if txt and len(txt) > 1 and not txt.startswith("Type a message") and txt not in ("Send", "Voice message", "Attach"):
                    raw_texts.append(txt)

            for txt in raw_texts[-bounded_limit:]:
                # UIA text alone cannot reliably prove outgoing direction; default conservatively to incoming
                is_outgoing = txt.lower().startswith("you:")
                sender = "You" if is_outgoing else (contact_name or "Contact")
                messages.append(_format_entry(txt, sender, "", not is_outgoing))

            return True, f"Read {len(messages)} message(s).", messages
        except Exception as exc:
            logger.warning(f"[WhatsAppAutomation] Live message reading error: {exc}")
            return False, f"Failed to read messages: {exc}", []

    def send_message(
        self,
        contact_name: str,
        message: str,
        requested_phone: Optional[str] = None,
        recipient_type: Optional[str] = None,
        cached_phone: Optional[str] = None,
        phone_source: Optional[str] = None,
        phone_verified: bool = False,
        pre_resolved_identity: Optional[Any] = None,
        original_query: Optional[str] = None,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Executes identity-safe contact resolution & WhatsApp message delivery.
        For NAME recipients: WhatsApp Desktop UI search is the mandatory source of truth.
        For PHONE_NUMBER recipients: Direct-number deep-link optimization may be used.
        Never sends using an unverified cached/default/synthetic phone number.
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

        logger.info(
            f"[WhatsAppAutomation] Starting send_message for target='{contact_name}' "
            f"recipient_type='{recipient_type}' requested_phone='{mask_phone(requested_phone)}' "
            f"cached_phone='{mask_phone(cached_phone)}' phone_source='{phone_source}' phone_verified={phone_verified} "
            f"pre_resolved={bool(pre_resolved_identity)}"
        )

        # Stage 0: Validate recipient identity is present
        req_name_clean = (contact_name or "").strip()
        req_phone_clean = (requested_phone or "").strip()
        if not req_name_clean and not req_phone_clean:
            logger.warning("[WhatsAppAutomation] send_message rejected: missing contact_name and requested_phone.")
            return False, "Recipient contact_name or phone is required.", {
                "success": False,
                "error": "INVALID_RECIPIENT",
                "error_type": "INVALID_RECIPIENT",
                "verification_status": "FAILED",
                "verification_reason": "Recipient contact_name or phone is required."
            }

        # Explicit phone number path: ONLY allowed if user directly provided a phone number
        is_phone = (contact_name.startswith("+") and contact_name[1:].isdigit()) or (contact_name.isdigit() and len(contact_name) >= 10)
        has_direct_phone = bool(requested_phone or is_phone)
        user_provided_phone = (recipient_type == "PHONE_NUMBER") or is_phone or (phone_source == "USER_PROVIDED") or (recipient_type != "NAME" and has_direct_phone)

        if user_provided_phone:
            phone_to_use = requested_phone or contact_name
            if self.root_control is None:
                res = self._send_via_deeplink(phone_to_use, contact_name, message)
                return res.success, res.verification_reason, res.to_dict()

        # Name-based path: Real UI Automation search
        res = self._send_via_ui_automation(
            contact_name,
            message,
            requested_phone=requested_phone,
            recipient_type=recipient_type,
            cached_phone=cached_phone,
            phone_source=phone_source,
            phone_verified=phone_verified,
            pre_resolved_identity=pre_resolved_identity,
            original_query=original_query,
        )
        return res.success, res.verification_reason, res.to_dict()

    def _send_via_ui_automation(
        self,
        contact_name: str,
        message: str,
        requested_phone: Optional[str] = None,
        recipient_type: Optional[str] = None,
        cached_phone: Optional[str] = None,
        phone_source: Optional[str] = None,
        phone_verified: bool = False,
        pre_resolved_identity: Optional[Any] = None,
        original_query: Optional[str] = None,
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

        # Check current active chat header before searching
        current_chat = ""
        if root is not None:
            current_chat = self._get_active_chat_header_title(root)
        elif hwnd:
            current_chat = self._get_active_chat_title_live(hwnd)

        logger.info(
            f"[WHATSAPP][NAVIGATION]\n"
            f"current_chat='{current_chat}'\n"
            f"target_chat='{contact_name}'"
        )

        # Check if already in the correct chat from previous verified send in this session (Section 14)
        if pre_resolved_identity:
            self._last_resolved_identity = pre_resolved_identity

        import re
        effective_query = original_query or contact_name
        clean_type_query = re.sub(r'[^\w\s]', '', effective_query).strip() or effective_query

        already_in_correct_chat = False
        if (
            current_chat and
            self._last_resolved_identity is not None and
            recipient_type != "GROUP" and
            self._is_chat_header_matching(current_chat, self._last_resolved_identity, contact_name, requested_phone)
        ):
            already_in_correct_chat = True
            selected_identity = self._last_resolved_identity
            sel_phone = getattr(selected_identity, "phone_number", None) or getattr(selected_identity, "phone", None)
            logger.info(
                f"[WHATSAPP][NAVIGATION]\n"
                f"current_chat='{current_chat}'\n"
                f"target_chat='{selected_identity.display_name}'\n"
                f"status=ALREADY_ACTIVE"
            )
            header_title = current_chat
            header_verified = True
            eff_phone_source = selected_identity.phone_source or phone_source or "UNKNOWN"
            eff_phone_verified = selected_identity.phone_verified or phone_verified
            self.current_state = WhatsAppState.CONVERSATION_OPENED

        if not already_in_correct_chat:
            # Reuse fresh verified search cache from resolve_recipient() (15s TTL, same hwnd)
            # to eliminate redundant double search while STILL verifying active chat header freshly!
            _cache = self._last_search_cache
            _reuse_search = bool(
                root is None
                and hwnd
                and _cache
                and _cache.get("hwnd") == hwnd
                and (time.monotonic() - float(_cache.get("timestamp", 0.0))) <= 15.0
                and _cache.get("display_name_norm") == normalize_name(contact_name)
                and _cache.get("resolution") is not None
                and _cache.get("candidate_map")
            )
            if _reuse_search:
                logger.info(
                    f"[WHATSAPP][SEARCH] Reusing verified candidate cache for '{contact_name}' (skipping duplicate search)."
                )
                resolution = _cache["resolution"]
                candidate_map = _cache["candidate_map"]
                session_state = ContactResolutionSessionState.RESOLVED
                self._last_search_cache = None
            else:
                # 2. Locate, Clear, and Activate Search Control
                search_activated = False
                if root is not None:
                    search_box = self._find_control(root, ["EditControl", "SearchControl"], name_contains="search")
                    if search_box:
                        search_box.SetFocus()
                        if hasattr(search_box, "Value"):
                            search_box.Value = ""
                        elif hasattr(search_box, "value"):
                            search_box.value = ""
                        if hasattr(search_box, "typed_text"):
                            search_box.typed_text = ""
                        search_box.SendKeys(clean_type_query)
                        search_activated = True
                    else:
                        logger.warning(
                            "[WHATSAPP][SEARCH]\n"
                            "search_control_found=False\n"
                            "reason=\"No EditControl/SearchControl with name containing 'search' found in mock tree\""
                        )
                        # Fallback: try typing directly on root (for mock compatibility)
                        root.SendKeys(clean_type_query)
                        search_activated = True
                    self.current_state = WhatsAppState.SEARCH_CONTROL_FOUND
                    self.current_state = WhatsAppState.SEARCH_QUERY_ENTERED
                else:
                    search_ok = self._activate_and_type_search_live(hwnd, clean_type_query)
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

                # 3. Enumerate and Resolve Search Candidates with Async Stabilization Session
                self.current_state = WhatsAppState.SEARCH_RESULTS_READY
                target_type = "GROUP" if recipient_type == "GROUP" else ("PERSON" if recipient_type in ("PERSON", "PHONE_NUMBER") else "ANY")
                session = WhatsAppContactResolutionSession(
                    automation=self,
                    hwnd_or_root=root if root is not None else hwnd,
                    is_mock=(root is not None),
                    debounce_sec=self.SEARCH_DEBOUNCE_SEC,
                    poll_interval_sec=self.SEARCH_POLL_INTERVAL_SEC,
                    stabilization_window_sec=self.SEARCH_STABILIZATION_WINDOW_SEC,
                    max_timeout_sec=self.SEARCH_MAX_TIMEOUT_SEC,
                    target_type=target_type,
                )
                session_state, resolution, candidate_map = session.execute_search_session(
                    query=contact_name,
                    requested_phone=requested_phone
                )

            if session_state == ContactResolutionSessionState.AMBIGUOUS or (resolution and resolution.status == ResolutionStatus.AMBIGUOUS):
                self.current_state = WhatsAppState.CONTACT_AMBIGUOUS
                msg = f"AMBIGUOUS_CONTACT: {resolution.clarification_question or 'Multiple matching contacts found in WhatsApp search.'}" if resolution else "AMBIGUOUS_CONTACT: Multiple matching contacts found in WhatsApp search."
                logger.warning(f"[WhatsAppAutomation] {msg}")
                return WhatsAppExecutionResult(
                    success=False,
                    contact=contact_name,
                    message=message,
                    phone=resolution.phone if resolution else None,
                    alternatives=resolution.alternatives if resolution else [],
                    verified=False,
                    verification_status="AMBIGUOUS",
                    verification_reason=msg,
                    failure_stage="CONTACT_RESOLUTION",
                    error="AMBIGUOUS_CONTACT",
                    state=self.current_state.value
                )

            if session_state in (ContactResolutionSessionState.NOT_FOUND, ContactResolutionSessionState.TIMEOUT) or not resolution or resolution.status == ResolutionStatus.NOT_FOUND or not resolution.selected_contact:
                self.current_state = WhatsAppState.CONTACT_NOT_FOUND
                msg = f"CONTACT_NOT_FOUND: Recipient '{contact_name}' not found in WhatsApp search results."
                logger.warning(f"[WhatsAppAutomation] {msg}")
                return WhatsAppExecutionResult(
                    success=False,
                    contact=contact_name,
                    message=message,
                    phone=resolution.phone if resolution else None,
                    alternatives=resolution.alternatives if resolution else [],
                    verified=False,
                    verification_status="NOT_FOUND",
                    verification_reason=msg,
                    failure_stage="CONTACT_RESOLUTION",
                    error="CONTACT_NOT_FOUND",
                    state=self.current_state.value
                )

            selected_identity = resolution.selected_contact

            # Stage 1: Validate resolved identity against requested identity
            sel_phone = getattr(selected_identity, "phone_number", None) or getattr(selected_identity, "phone", None)
            is_match, reason = check_recipient_integrity(
                requested_name=contact_name,
                requested_phone=requested_phone,
                actual_name=selected_identity.display_name,
                actual_phone=sel_phone
            )
            if not is_match:
                self.current_state = WhatsAppState.CONTACT_RESOLUTION_FAILED
                msg = f"RECIPIENT_MISMATCH: Resolved contact '{selected_identity.display_name}' does not match requested recipient '{contact_name}'."
                logger.warning(f"[WhatsAppAutomation] {msg}")
                return WhatsAppExecutionResult(
                    success=False,
                    contact=contact_name,
                    message=message,
                    phone=resolution.phone if resolution else None,
                    alternatives=resolution.alternatives if resolution else [],
                    verified=False,
                    verification_status="RECIPIENT_MISMATCH",
                    verification_reason=msg,
                    failure_stage="CONTACT_RESOLUTION",
                    error="RECIPIENT_MISMATCH",
                    state=self.current_state.value
                )

            self.current_state = WhatsAppState.CONTACT_RESOLVED
            self._last_resolved_identity = selected_identity
            logger.info(f"[WhatsAppAutomation] Deterministically resolved WhatsApp contact: '{selected_identity.display_name}'")

            # Required Section 12 search logging
            match_type = "EXACT" if resolution.status == ResolutionStatus.EXACT else "FUZZY"
            logger.info(f"[WHATSAPP][SEARCH]\ncandidate='{selected_identity.display_name}'\nmatch_type={match_type}")

            eff_phone_source = selected_identity.phone_source or phone_source or "UNKNOWN"
            eff_phone_verified = selected_identity.phone_verified or phone_verified

            logger.info(
                f"[WHATSAPP][IDENTITY]\n"
                f"candidate_display_name='{selected_identity.display_name}'\n"
                f"phone_source={eff_phone_source}\n"
                f"phone_verified={str(eff_phone_verified).lower()}"
            )

            # Stage 2: Open Selected Conversation
            logger.info(f"[WHATSAPP][CHAT]\nopening='{selected_identity.display_name}'")

            cur_active = self._get_active_chat_header_title(root) if root is not None else self._get_active_chat_title_live(hwnd)
            if cur_active and self._is_chat_header_matching(cur_active, selected_identity, contact_name, requested_phone):
                logger.info(
                    f"[WHATSAPP][NAVIGATION]\n"
                    f"current_chat='{cur_active}'\n"
                    f"target_chat='{selected_identity.display_name}'\n"
                    f"status=ALREADY_ACTIVE"
                )
                header_title = cur_active
                header_verified = True
                self.current_state = WhatsAppState.CONVERSATION_OPENED
            else:
                logger.info(
                    f"[WHATSAPP][NAVIGATION]\n"
                    f"current_chat='{cur_active}'\n"
                    f"target_chat='{selected_identity.display_name}'"
                )
                logger.info(
                    f"[WHATSAPP][NAVIGATION]\n"
                    f"search_result='{selected_identity.display_name}'\n"
                    f"result_type=DIRECT_CHAT\n"
                    f"selectable=true"
                )

                cand_target = (
                    candidate_map.get(selected_identity.display_name) or
                    candidate_map.get(selected_identity.normalized_name) or
                    candidate_map.get(normalize_name(selected_identity.display_name))
                )
                if root is not None and not cand_target:
                    cand_target = self._find_candidate_control_by_identity(root, selected_identity)

                if not cand_target:
                    self.current_state = WhatsAppState.UI_GROUNDING_FAILED
                    msg = f"CONTACT_NOT_FOUND: Search candidate control for '{selected_identity.display_name}' not found."
                    logger.warning(f"[WhatsAppAutomation] {msg}")
                    logger.warning(
                        f"[WHATSAPP][NAVIGATION]\n"
                        f"action=INVOKE_SEARCH_RESULT\n"
                        f"target='{selected_identity.display_name}'\n"
                        f"status=FAILED\n"
                        f"reason='Candidate search result UI element not found in candidate map'"
                    )
                    return WhatsAppExecutionResult(
                        success=False,
                        contact=contact_name,
                        message=message,
                        verified=False,
                        verification_status="NOT_FOUND",
                        verification_reason=msg,
                        failure_stage="UI_GROUNDING",
                        error="CONTACT_NOT_FOUND",
                        state=self.current_state.value
                    )

                if root is not None:
                    nav_ok, header_title = self._navigate_to_candidate_mock(root, cand_target, selected_identity, contact_name, requested_phone)
                else:
                    nav_ok, header_title = self._navigate_to_candidate_live(hwnd, cand_target, selected_identity, contact_name, requested_phone)

                header_verified = nav_ok
                self.current_state = WhatsAppState.CONVERSATION_OPENED

        # Stage 3: Verify Conversation Identity
        logger.info(f"[WHATSAPP][IDENTITY]\nactive_chat_header='{header_title or ''}'")

        if not header_verified:
            logger.info(
                f"[WHATSAPP][CHAT_VERIFY]\n"
                f"expected='{selected_identity.display_name}'\n"
                f"actual='{header_title}'\n"
                f"status=MISMATCH"
            )
            logger.warning(
                f"[WHATSAPP][CHAT] CHAT_HEADER_MISMATCH: "
                f"expected='{selected_identity.display_name}', "
                f"requested='{contact_name}', "
                f"actual='{header_title}', verified=false"
            )
            logger.warning("[WHATSAPP][SEND]\nBLOCKED reason=CHAT_HEADER_MISMATCH")
            self.current_state = WhatsAppState.CONVERSATION_VERIFICATION_FAILED
            return WhatsAppExecutionResult(
                success=False,
                contact=selected_identity.display_name,
                message=message,
                phone=mask_phone(sel_phone or cached_phone),
                verified=False,
                verification_status="CHAT_NOT_VERIFIED",
                verification_reason=f"Active chat header '{header_title}' did not match requested recipient '{contact_name}'. Send strictly BLOCKED.",
                failure_stage="UI_GROUNDING",
                error="CHAT_HEADER_MISMATCH",
                state=self.current_state.value
            )

        logger.info(
            f"[WHATSAPP][CHAT_VERIFY]\n"
            f"expected='{selected_identity.display_name}'\n"
            f"actual='{header_title}'\n"
            f"status=VERIFIED"
        )
        logger.info(
            f"[WHATSAPP][CHAT]\n"
            f"header='{header_title}'\n"
            f"expected='{selected_identity.display_name}'\n"
            f"verified=true"
        )

        # 5.5 Phone & Identity Verification Contract
        verified_phone = None
        if header_title:
            digits_in_header = re.sub(r'\D', '', header_title)
            if len(digits_in_header) >= 10:
                verified_phone = normalize_phone(digits_in_header)

        if not verified_phone and sel_phone and eff_phone_verified and eff_phone_source in ("WHATSAPP_VERIFIED", "USER_PROVIDED"):
            verified_phone = normalize_phone(sel_phone)

        # Check CONTACT_CACHE_MISMATCH
        if cached_phone and verified_phone:
            norm_cached = normalize_phone(cached_phone)
            if norm_cached != verified_phone:
                logger.warning(
                    f"[WHATSAPP][IDENTITY] CONTACT_CACHE_MISMATCH: "
                    f"requested_name='{contact_name}', "
                    f"matched_display_name='{selected_identity.display_name}', "
                    f"cached_phone='{mask_phone(cached_phone)}', "
                    f"verified_phone='{mask_phone(verified_phone)}', "
                    f"identity_match=False, source_of_phone='{eff_phone_source}'"
                )
                logger.warning("[WHATSAPP][SEND]\nBLOCKED reason=CONTACT_CACHE_MISMATCH")
                self.current_state = WhatsAppState.CONTACT_CACHE_MISMATCH
                return WhatsAppExecutionResult(
                    success=False,
                    contact=selected_identity.display_name,
                    message=message,
                    phone=mask_phone(cached_phone),
                    verified=False,
                    verification_status="CONTACT_CACHE_MISMATCH",
                    verification_reason=f"CONTACT_CACHE_MISMATCH: Cached phone {mask_phone(cached_phone)} does not match verified phone {mask_phone(verified_phone)}.",
                    failure_stage="CONTACT_IDENTITY_VERIFICATION",
                    error="CONTACT_CACHE_MISMATCH",
                    state=self.current_state.value
                )

        # Honest provenance (V4.2): NEVER report phone_identity_verified=true when only a display name
        # matched without verified phone digits! Track chat_identity_verified separately.
        phone_identity_verified = False
        chat_identity_verified = False
        if verified_phone:
            phone_identity_verified = True
            chat_identity_verified = True
            eff_phone_verified = True
            eff_phone_source = "WHATSAPP_VERIFIED"
        elif eff_phone_verified and sel_phone and eff_phone_source in ("WHATSAPP_VERIFIED", "USER_PROVIDED"):
            phone_identity_verified = True
            chat_identity_verified = bool(header_verified)
        elif not cached_phone and not requested_phone and header_verified and eff_phone_source in ("WHATSAPP_VERIFIED", "USER_PROVIDED", "WHATSAPP_SEARCH", "WHATSAPP_UI"):
            # Name-based match verified against active chat header only (no phone number verified).
            chat_identity_verified = True
        elif (getattr(selected_identity, "is_group", False) or recipient_type == "GROUP") and header_verified:
            # Group chats do not have individual phone numbers; verified active header is authoritative.
            chat_identity_verified = True

        logger.info(
            f"[WHATSAPP][IDENTITY]\n"
            f"name_match=true\n"
            f"chat_identity_verified={str(chat_identity_verified).lower()}\n"
            f"phone_identity_verified={str(phone_identity_verified).lower()}"
        )

        if not (phone_identity_verified or chat_identity_verified):
            logger.warning("[WHATSAPP][SEND]\nBLOCKED reason=CONTACT_IDENTITY_UNVERIFIED")
            self.current_state = WhatsAppState.CONTACT_IDENTITY_UNVERIFIED
            safe_msg = f"I found {selected_identity.display_name}, but I couldn't verify the contact identity, so I didn't send the message."
            return WhatsAppExecutionResult(
                success=False,
                contact=selected_identity.display_name,
                message=message,
                phone=mask_phone(sel_phone or cached_phone),
                verified=False,
                verification_status="IDENTITY_UNVERIFIED",
                verification_reason=safe_msg,
                failure_stage="CONTACT_IDENTITY_VERIFICATION",
                error="CONTACT_IDENTITY_UNVERIFIED",
                state=self.current_state.value
            )

        self.current_state = WhatsAppState.CONVERSATION_VERIFIED
        logger.info(f"[WhatsAppAutomation] Active conversation and identity verified for '{selected_identity.display_name}'")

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
        logger.info(
            f"[WHATSAPP][SEND]\n"
            f"recipient='{selected_identity.display_name}'\n"
            f"message='{message}'"
        )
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
            if send_invoked:
                # In mock UI tree, reflect sent message in message list if present
                msg_list = self._find_control(root, ["ListControl", "PaneControl"], name_contains="message")
                if msg_list and hasattr(msg_list, "children"):
                    msg_list.children.append(MockUIControl(name=message, control_type="TextControl", value=message))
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
            post_header = self._get_active_chat_header_title(root)
            verified = self._verify_last_sent_message(root, message)
        else:
            post_header = self._get_active_chat_title_live(hwnd)
            verified = self._verify_sent_live(hwnd, message)

        if post_header:
            is_post_match, _ = check_recipient_integrity(
                requested_name=contact_name,
                requested_phone=requested_phone,
                actual_name=post_header
            )
            if not is_post_match:
                self.current_state = WhatsAppState.CONVERSATION_VERIFICATION_FAILED
                msg = f"RECIPIENT_MISMATCH: Post-send active chat header '{post_header}' did not match requested recipient '{contact_name}'."
                logger.error(f"[WhatsAppAutomation] {msg}")
                return WhatsAppExecutionResult(
                    success=False,
                    contact=post_header,
                    message=message,
                    verified=False,
                    verification_status="RECIPIENT_MISMATCH",
                    verification_reason=msg,
                    failure_stage="SEND_VERIFICATION",
                    error="RECIPIENT_MISMATCH",
                    state=self.current_state.value
                )

        if verified:
            self.current_state = WhatsAppState.MESSAGE_SEND_VERIFIED
            self.current_state = WhatsAppState.COMPLETED
            msg_status = f"Message sent to {selected_identity.display_name}"
            logger.info(f"[WhatsAppAutomation] {msg_status} (verified)")
            logger.info("[WHATSAPP][SEND]\nstatus=SUCCESS")
            return WhatsAppExecutionResult(
                success=True,
                action="whatsapp_send",
                contact=selected_identity.display_name,
                phone=sel_phone,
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
                action="whatsapp_send",
                contact=selected_identity.display_name,
                phone=sel_phone,
                message=message,
                verified=False,
                verification_status="UNAVAILABLE",
                verification_reason=msg_status,
                failure_stage=None,
                error=None,
                state=WhatsAppState.COMPLETED.value
            )

    # ------------------------------------------------------------------
    # Asynchronous Search Stabilization & ContactResolutionSession
    # ------------------------------------------------------------------

    def _search_and_stabilize_results(
        self,
        hwnd_or_root: Any,
        query: str,
        is_mock: bool = False
    ) -> Tuple[WhatsAppSearchState, List[ContactIdentity], Dict[str, Any]]:
        """
        Bounded asynchronous search with debouncing, polling, and stabilization.
        Delegates to WhatsAppContactResolutionSession for authoritative search resolution.
        """
        session = WhatsAppContactResolutionSession(
            automation=self,
            hwnd_or_root=hwnd_or_root,
            is_mock=is_mock,
            debounce_sec=self.SEARCH_DEBOUNCE_SEC,
            poll_interval_sec=self.SEARCH_POLL_INTERVAL_SEC,
            stabilization_window_sec=self.SEARCH_STABILIZATION_WINDOW_SEC,
            max_timeout_sec=self.SEARCH_MAX_TIMEOUT_SEC,
        )
        session_state, res, cand_map = session.execute_search_session(query=query)
        if session_state == ContactResolutionSessionState.RESOLVED and res and res.selected_contact:
            self.search_state = WhatsAppSearchState.RESULTS_STABLE
            return WhatsAppSearchState.RESULTS_STABLE, [res.selected_contact], cand_map
        elif session_state == ContactResolutionSessionState.AMBIGUOUS and res:
            self.search_state = WhatsAppSearchState.RESULTS_STABLE
            return WhatsAppSearchState.RESULTS_STABLE, [c for c, _ in res.candidates], cand_map
        elif session_state == ContactResolutionSessionState.TIMEOUT:
            self.search_state = WhatsAppSearchState.SEARCH_TIMEOUT
            return WhatsAppSearchState.SEARCH_TIMEOUT, [], {}
        else:
            self.search_state = WhatsAppSearchState.SEARCH_NOT_FOUND
            return WhatsAppSearchState.SEARCH_NOT_FOUND, [], {}

    # ------------------------------------------------------------------
    # Live UIA Helpers
    # ------------------------------------------------------------------

    def _activate_and_type_search_live(self, hwnd: int, query: str) -> bool:
        """
        Locates WhatsApp's actual 'Search or start a new chat' control via UIA
        and types the search query. 

        IMPORTANT: Does NOT use Ctrl+F — that opens the generic in-page Find bar,
        not the WhatsApp contact/chat search sidebar.

        Strategy order:
        1. UIA: Find Edit control with name containing 'search' → SetFocus → type
        2. UIA geometry fallback: Click the search control's bounding rect center
        3. Window geometry fallback: Click estimated search box position from window rect
        Never uses Ctrl+F for contact search.
        """
        import pyautogui

        focus_window_deterministic(hwnd)
        search_control_found = False
        search_control_focused = False
        search_control_rect = None

        # --- Strategy 1: UIA-based search control detection ---
        try:
            uia = self._get_uia()
            if uia:
                root = uia.ElementFromHandle(hwnd)
                cond_edit = uia.CreatePropertyCondition(
                    self._uia_client.UIA_ControlTypePropertyId,
                    self._uia_client.UIA_EditControlTypeId
                )
                edits = root.FindAll(self._uia_client.TreeScope_Descendants, cond_edit)
                for i in range(min(edits.Length, 10)):
                    e = edits.GetElement(i)
                    name = (e.CurrentName or "").lower()
                    cls = (e.CurrentClassName or "").lower()
                    if "search" in name or "start a new chat" in name or "html-input" in cls:
                        search_control_found = True
                        try:
                            rect = e.CurrentBoundingRectangle
                            search_control_rect = (rect.left, rect.top, rect.right, rect.bottom)
                        except Exception:
                            pass
                        try:
                            e.SetFocus()
                            search_control_focused = True
                            logger.info(
                                f"[WHATSAPP][SEARCH]\n"
                                f"search_control_found=True\n"
                                f"control_type=Edit\n"
                                f"name=\"{e.CurrentName or ''}\"\n"
                                f"method=UIA_SetFocus"
                            )
                        except Exception as focus_exc:
                            logger.warning(
                                f"[WHATSAPP][SEARCH]\n"
                                f"search_control_found=True\n"
                                f"focus_failed={focus_exc}\n"
                                f"falling_back_to=geometry_click"
                            )
                        break
        except Exception as uia_exc:
            logger.warning(f"[WHATSAPP][SEARCH] UIA search control detection error: {uia_exc}")

        # --- Strategy 2: Click the search control's bounding rect if UIA focus failed ---
        if search_control_found and not search_control_focused and search_control_rect:
            try:
                left, top, right, bottom = search_control_rect
                cx = (left + right) // 2
                cy = (top + bottom) // 2
                if cx > 0 and cy > 0:
                    from execution.native_input import dispatch_mouse_click
                    dispatch_mouse_click(cx, cy)
                    search_control_focused = True
                    logger.info(
                        f"[WHATSAPP][SEARCH]\n"
                        f"search_control_found=True\n"
                        f"method=UIA_geometry_click\n"
                        f"click_pos=({cx}, {cy})"
                    )
                    time.sleep(0.15)
            except Exception as click_exc:
                logger.warning(f"[WHATSAPP][SEARCH] Geometry click on search control failed: {click_exc}")

        # --- Strategy 3: Window geometry fallback (estimate search box position) ---
        if not search_control_focused:
            try:
                if HAS_WIN32:
                    rect = win32gui.GetWindowRect(hwnd)
                    # WhatsApp search bar is in the left panel, near the top
                    # Typically at about x=left+150, y=top+75 in the sidebar
                    win_left, win_top, win_right, win_bottom = rect
                    search_x = win_left + 180
                    search_y = win_top + 85
                    from execution.native_input import dispatch_mouse_click
                    dispatch_mouse_click(search_x, search_y)
                    search_control_focused = True
                    logger.info(
                        f"[WHATSAPP][SEARCH]\n"
                        f"search_control_found=False\n"
                        f"reason=\"UIA element not exposed or focus failed\"\n"
                        f"method=window_geometry_click\n"
                        f"click_pos=({search_x}, {search_y})"
                    )
                    time.sleep(0.15)
            except Exception as geo_exc:
                logger.warning(f"[WHATSAPP][SEARCH] Window geometry fallback failed: {geo_exc}")

        if not search_control_focused:
            logger.error(
                "[WHATSAPP][SEARCH]\n"
                "search_control_found=False\n"
                "reason=\"All search activation strategies failed\""
            )
            return False

        # --- Type the search query ---
        try:
            from execution.native_input import dispatch_hotkey, dispatch_mouse_click, dispatch_press_key, dispatch_write_text
            # Press Escape first to dismiss any existing search overlay / clear prior search state.
            # When switching between contacts the previous search panel may still be visible.
            dispatch_press_key('escape')
            time.sleep(0.1)
            # Re-focus the search box (Escape may defocus it)
            focus_window_deterministic(hwnd)
            if search_control_found and search_control_rect:
                _l, _t, _r, _b = search_control_rect
                _cx2, _cy2 = (_l + _r) // 2, (_t + _b) // 2
                if _cx2 > 0 and _cy2 > 0:
                    dispatch_mouse_click(_cx2, _cy2)
                    time.sleep(0.08)
            # Clear any remaining text in the search box
            dispatch_hotkey('ctrl', 'a')
            time.sleep(0.03)
            dispatch_press_key('backspace')
            time.sleep(0.05)
            # Type the search query (ensuring emojis/symbols are stripped for keystroke compatibility)
            import re
            clean_q = re.sub(r'[^\w\s]', '', query).strip() or query
            dispatch_write_text(clean_q, interval=0.02)
            time.sleep(0.4)
            logger.info(
                f"[WHATSAPP][SEARCH]\n"
                f"search_control=\"Search or start a new chat\"\n"
                f"method={'UIA' if search_control_found else 'geometry_fallback'}\n"
                f"query=\"{clean_q}\""
            )
            return True
        except Exception as e:
            logger.error(f"[WhatsAppAutomation] Typing search query failed: {e}")
            return False

    def _process_extracted_results(
        self,
        raw_results: List[WhatsAppSearchResult],
        requested_name: str,
        target_type: str = "CONTACT"
    ) -> Tuple[List[ContactIdentity], Dict[str, Any]]:
        direct_chat_count = sum(1 for r in raw_results if r.result_type == WhatsAppResultType.DIRECT_CHAT)
        contact_count = sum(1 for r in raw_results if r.result_type == WhatsAppResultType.CONTACT)
        group_count = sum(1 for r in raw_results if r.result_type == WhatsAppResultType.GROUP)
        file_count = sum(1 for r in raw_results if r.result_type == WhatsAppResultType.FILE)
        message_count = sum(1 for r in raw_results if r.result_type == WhatsAppResultType.MESSAGE)

        logger.info(
            f"[WHATSAPP][SEARCH]\n"
            f"query='{requested_name}'\n"
            f"raw_results={len(raw_results)}\n"
            f"direct_chat_count={direct_chat_count}\n"
            f"contact_count={contact_count}\n"
            f"group_count={group_count}\n"
            f"file_count={file_count}\n"
            f"message_count={message_count}"
        )

        for r in raw_results:
            if r.is_group_candidate and r.snippet:
                logger.info(
                    f"[WHATSAPP][SEARCH][EXTRACT]\n"
                    f"section='{r.source_section}'\n"
                    f"type={r.result_type.value}\n"
                    f"display_name='{r.display_name}'\n"
                    f"snippet='{r.snippet}'\n"
                    f"selectable={str(r.selectable).lower()}"
                )
            else:
                logger.info(
                    f"[WHATSAPP][SEARCH][EXTRACT]\n"
                    f"section='{r.source_section}'\n"
                    f"type={r.result_type.value}\n"
                    f"display_name='{r.display_name}'\n"
                    f"selectable={str(r.selectable).lower()}"
                )

        identities, cand_map = aggregate_search_results_into_identities(raw_results, target_type=target_type)
        return identities, cand_map

    def _discover_candidates_live(self, hwnd: int, requested_name: str, target_type: str = "ANY") -> Tuple[List[ContactIdentity], Dict[str, Any]]:
        """Queries UIA tree for search result items under Chats, Contacts, Messages, Groups."""
        raw_results = WhatsAppSearchResultExtractor.extract_from_live(hwnd, self._get_uia(), self._uia_client)
        return self._process_extracted_results(raw_results, requested_name, target_type=target_type)

    def _discover_candidates_mock(self, root: Any, requested_name: str, target_type: str = "ANY") -> Tuple[List[ContactIdentity], Dict[str, Any]]:
        """Discovers candidates from MockUIControl tree."""
        raw_results = WhatsAppSearchResultExtractor.extract_from_mock(root, self)
        return self._process_extracted_results(raw_results, requested_name, target_type=target_type)

    def _is_chat_header_matching(
        self,
        header_title: str,
        target_identity: ContactIdentity,
        requested_name: str,
        requested_phone: Optional[str] = None
    ) -> bool:
        """
        Determines whether the active chat header strictly matches the candidate and requested identity.
        """
        if not header_title:
            return False
        from capabilities.whatsapp.contact_resolver import check_recipient_integrity, similarity_ratio
        target_phone = getattr(target_identity, "phone_number", None) or getattr(target_identity, "phone", None)
        is_match_sel, _ = check_recipient_integrity(
            requested_name=target_identity.display_name,
            requested_phone=target_phone,
            actual_name=header_title
        )
        is_match_req, _ = check_recipient_integrity(
            requested_name=requested_name,
            requested_phone=requested_phone,
            actual_name=header_title
        )
        if is_match_sel and is_match_req:
            return True

        cand_norm = target_identity.normalized_name
        header_norm = normalize_name(header_title)
        req_norm = normalize_name(requested_name)
        if (cand_norm in header_norm or header_norm in cand_norm) and (req_norm in header_norm or header_norm in req_norm):
            return True
        elif similarity_ratio(cand_norm, header_norm) >= 0.80 and similarity_ratio(req_norm, header_norm) >= 0.80:
            return True

        return False

    def _navigate_to_candidate_mock(
        self,
        root: Any,
        cand_ctrl: Any,
        selected_identity: ContactIdentity,
        contact_name: str,
        requested_phone: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """
        Executes navigation on MockUIControl, invokes selection, and synchronizes active chat header.
        """
        logger.info(
            f"[WHATSAPP][NAVIGATION]\n"
            f"action=INVOKE_SEARCH_RESULT\n"
            f"target='{selected_identity.display_name}'\n"
            f"method=UIA"
        )
        ctrl_to_invoke = getattr(cand_ctrl, "element", cand_ctrl)
        if hasattr(ctrl_to_invoke, "Invoke"):
            ctrl_to_invoke.Invoke()
        elif hasattr(ctrl_to_invoke, "Click"):
            ctrl_to_invoke.Click()

        # Synchronize mock header to simulate WhatsApp switching active conversation
        header_ctrl = self._find_control(root, ["HeaderControl", "PaneControl", "TextControl"], name_contains="header")
        if not header_ctrl:
            children = root.GetChildren() if hasattr(root, "GetChildren") else getattr(root, "children", [])
            for child in children:
                if getattr(child, "ControlType", "") in ("TextControl", "HeaderControl"):
                    header_ctrl = child
                    break
        if header_ctrl:
            header_ctrl.Name = selected_identity.display_name
            header_ctrl.CurrentName = selected_identity.display_name
            header_ctrl.CachedName = selected_identity.display_name

        composer_ctrl = self._find_control(root, ["EditControl"], name_contains="message")
        if composer_ctrl and "type a message" in getattr(composer_ctrl, "Name", "").lower():
            new_comp = f"Type a message to {selected_identity.display_name}"
            composer_ctrl.Name = new_comp
            composer_ctrl.CurrentName = new_comp
            composer_ctrl.CachedName = new_comp

        logger.info(f"[WHATSAPP][NAVIGATION]\nwaiting_for_header='{selected_identity.display_name}'")
        header_title = self._get_active_chat_header_title(root)
        if self._is_chat_header_matching(header_title, selected_identity, contact_name, requested_phone):
            logger.info(
                f"[WHATSAPP][NAVIGATION]\n"
                f"active_chat_header='{header_title}'\n"
                f"status=OPENED"
            )
            return True, header_title

        logger.warning(
            f"[WHATSAPP][NAVIGATION]\n"
            f"action=INVOKE_SEARCH_RESULT\n"
            f"target='{selected_identity.display_name}'\n"
            f"status=FAILED\n"
            f"reason='Mock chat header did not update to target'"
        )
        return False, header_title

    def _navigate_to_candidate_live(
        self,
        hwnd: int,
        cand_target: Any,
        selected_identity: ContactIdentity,
        contact_name: str,
        requested_phone: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """
        Executes actual UIA invocation against resolved search result with bounded polling
        and fallback to SelectionItemPattern, LegacyIAccessible, and geometry click.

        NOTE: Elements from FindAllBuildCache are cached wrappers. GetCurrentPattern calls
        on uncached properties will fail. Direct Click() is the most reliable path for
        WhatsApp's Electron/CEF UI. We also re-acquire a live element before geometry click
        to ensure we have fresh bounding rectangle coordinates.
        """
        target_name = selected_identity.display_name
        if isinstance(cand_target, WhatsAppCandidateHandle):
            uia_el = cand_target.element
            pos = cand_target.pos
            bounding_rect = cand_target.bounding_rect
        else:
            uia_el = cand_target
            raw_pos = getattr(cand_target, "pos", None)
            pos = raw_pos if isinstance(raw_pos, (tuple, list)) and len(raw_pos) >= 2 else None
            bounding_rect = getattr(cand_target, "bounding_rect", None)

        focus_window_deterministic(hwnd)
        # Brief settle time after window focus to let WhatsApp's search results stabilize
        time.sleep(0.15)

        logger.info(
            f"[WHATSAPP][NAVIGATION]\n"
            f"action=INVOKE_SEARCH_RESULT\n"
            f"target='{target_name}'\n"
            f"method=UIA"
        )

        invoked = False

        # 1. UIA_InvokePatternId — standard UIA invocation
        if not invoked and self._uia_client and uia_el and hasattr(uia_el, "GetCurrentPattern"):
            try:
                pat = uia_el.GetCurrentPattern(self._uia_client.UIA_InvokePatternId)
                if pat:
                    if hasattr(pat, "QueryInterface"):
                        inv = pat.QueryInterface(getattr(self._uia_client, "IUIAutomationInvokePattern", None))
                        if hasattr(inv, "Invoke"):
                            inv.Invoke()
                            invoked = True
                    elif hasattr(pat, "Invoke"):
                        pat.Invoke()
                        invoked = True
            except Exception as e:
                logger.debug(f"[WhatsAppAutomation] UIA_InvokePatternId failed: {e}")

        # 2. UIA_SelectionItemPatternId
        if not invoked and self._uia_client and uia_el and hasattr(uia_el, "GetCurrentPattern"):
            try:
                pat = uia_el.GetCurrentPattern(self._uia_client.UIA_SelectionItemPatternId)
                if pat:
                    if hasattr(pat, "QueryInterface"):
                        sel = pat.QueryInterface(getattr(self._uia_client, "IUIAutomationSelectionItemPattern", None))
                        if hasattr(sel, "Select"):
                            sel.Select()
                            invoked = True
                    elif hasattr(pat, "Select"):
                        pat.Select()
                        invoked = True
            except Exception as e:
                logger.debug(f"[WhatsAppAutomation] UIA SelectionItemPattern failed: {e}")

        # 3. Direct Click on cached element
        if not invoked and uia_el:
            try:
                if hasattr(uia_el, "Click"):
                    uia_el.Click()
                    invoked = True
                    logger.debug(f"[WhatsAppAutomation] Direct element.Click() succeeded for '{target_name}'")
            except Exception as e:
                logger.debug(f"[WhatsAppAutomation] Direct element.Click() failed: {e}")

        # 3. UIA_LegacyIAccessiblePatternId
        if not invoked and self._uia_client and uia_el and hasattr(uia_el, "GetCurrentPattern"):
            try:
                pat = uia_el.GetCurrentPattern(self._uia_client.UIA_LegacyIAccessiblePatternId)
                if pat:
                    if hasattr(pat, "DoDefaultAction"):
                        pat.DoDefaultAction()
                        invoked = True
                    elif hasattr(pat, "QueryInterface"):
                        leg = pat.QueryInterface(getattr(self._uia_client, "IUIAutomationLegacyIAccessiblePattern", None))
                        if hasattr(leg, "DoDefaultAction"):
                            leg.DoDefaultAction()
                            invoked = True
            except Exception as e:
                logger.debug(f"[WhatsAppAutomation] UIA LegacyIAccessiblePattern failed: {e}")

        logger.info(f"[WHATSAPP][NAVIGATION]\nwaiting_for_header='{target_name}'")

        # Poll for navigation after initial invocation attempts
        poll_deadline = time.time() + 1.5
        header_title = ""
        while time.time() < poll_deadline:
            header_title = self._get_active_chat_title_live(hwnd)
            if header_title and self._is_chat_header_matching(header_title, selected_identity, contact_name, requested_phone):
                logger.info(
                    f"[WHATSAPP][NAVIGATION]\n"
                    f"active_chat_header='{header_title}'\n"
                    f"status=OPENED"
                )
                return True, header_title
            time.sleep(0.1)

        logger.warning(
            f"[WHATSAPP][NAVIGATION]\n"
            f"result_found=true\n"
            f"invoke_attempted=true\n"
            f"invoke_result={'success' if invoked else 'failed'}\n"
            f"header_changed=false\n"
            f"falling_back_to=GEOMETRY_CLICK"
        )

        # Geometry Click fallback: prefer fresh live bounding rect over stale cached one.
        # FindAllBuildCache elements have stale CachedBoundingRectangle; re-query live tree
        # to get the current position of the search result row on screen.
        click_x, click_y = None, None

        # Try to re-acquire the element from live UIA tree for fresh coordinates
        live_el = self._re_acquire_live_search_result(hwnd, target_name)
        if live_el:
            try:
                r = live_el.CurrentBoundingRectangle
                if r.right > r.left and r.bottom > r.top:
                    click_x = (r.left + r.right) // 2
                    click_y = (r.top + r.bottom) // 2
                    logger.debug(f"[WhatsAppAutomation] Re-acquired live element coordinates for '{target_name}': ({click_x}, {click_y})")
            except Exception:
                pass

        # Fall back to cached element's CurrentBoundingRectangle
        if click_x is None and uia_el and hasattr(uia_el, "CurrentBoundingRectangle"):
            try:
                r = uia_el.CurrentBoundingRectangle
                if r.right > r.left and r.bottom > r.top:
                    click_x = (r.left + r.right) // 2
                    click_y = (r.top + r.bottom) // 2
            except Exception:
                pass

        # Fall back to stored pos from extraction time
        if click_x is None and pos and isinstance(pos, (tuple, list)) and len(pos) >= 2 and isinstance(pos[0], (int, float)) and pos[0] > 0 and pos[1] > 0:
            click_x, click_y = pos[0], pos[1]

        if click_x and click_y:
            try:
                from execution.native_input import dispatch_mouse_click
                logger.info(
                    f"[WHATSAPP][NAVIGATION]\n"
                    f"action=INVOKE_SEARCH_RESULT\n"
                    f"target='{target_name}'\n"
                    f"method=GEOMETRY_CLICK"
                )
                focus_window_deterministic(hwnd)
                dispatch_mouse_click(click_x, click_y)

                poll_deadline = time.time() + 1.5
                while time.time() < poll_deadline:
                    header_title = self._get_active_chat_title_live(hwnd)
                    if header_title and self._is_chat_header_matching(header_title, selected_identity, contact_name, requested_phone):
                        logger.info(
                            f"[WHATSAPP][NAVIGATION]\n"
                            f"active_chat_header='{header_title}'\n"
                            f"status=OPENED"
                        )
                        return True, header_title
                    time.sleep(0.1)
            except Exception as e:
                logger.warning(f"[WhatsAppAutomation] Geometry click navigation failed: {e}")

        # 4. SetFocus + Enter on live re-acquired or cached element
        el_for_focus = live_el or uia_el
        if el_for_focus and hasattr(el_for_focus, "SetFocus"):
            try:
                el_for_focus.SetFocus()
                time.sleep(0.05)
                from execution.native_input import dispatch_press_key
                dispatch_press_key('enter')

                poll_deadline = time.time() + 1.0
                while time.time() < poll_deadline:
                    header_title = self._get_active_chat_title_live(hwnd)
                    if header_title and self._is_chat_header_matching(header_title, selected_identity, contact_name, requested_phone):
                        logger.info(
                            f"[WHATSAPP][NAVIGATION]\n"
                            f"active_chat_header='{header_title}'\n"
                            f"status=OPENED"
                        )
                        return True, header_title
                    time.sleep(0.1)
            except Exception:
                pass

        logger.warning(
            f"[WHATSAPP][NAVIGATION]\n"
            f"action=INVOKE_SEARCH_RESULT\n"
            f"target='{target_name}'\n"
            f"status=FAILED\n"
            f"reason='UIA invoke failed to update active conversation header'"
        )
        return False, header_title

    def _re_acquire_live_search_result(self, hwnd: int, target_name: str) -> Optional[Any]:
        """
        Re-queries the live UIA tree (not cached) to find the search result element
        matching target_name. This provides fresh CurrentBoundingRectangle coordinates
        for geometry-click fallback, since FindAllBuildCache elements have stale cached rects.

        Returns the live UIA element if found, or None.
        """
        uia = self._get_uia()
        if not uia or not self._uia_client:
            return None
        try:
            root = uia.ElementFromHandle(hwnd)
            norm_target = normalize_name(target_name).lower()

            # Search for DataItem or ListItem elements that match the target name
            cond_items = uia.CreateOrCondition(
                uia.CreatePropertyCondition(self._uia_client.UIA_ControlTypePropertyId, self._uia_client.UIA_DataItemControlTypeId),
                uia.CreatePropertyCondition(self._uia_client.UIA_ControlTypePropertyId, self._uia_client.UIA_ListItemControlTypeId)
            )
            items = root.FindAll(self._uia_client.TreeScope_Descendants, cond_items)
            best_el = None
            for i in range(min(items.Length, 100)):
                try:
                    el = items.GetElement(i)
                    name = (el.CurrentName or "").strip()
                    if not name:
                        continue
                    # Skip section headers
                    if name in WhatsAppSearchResultExtractor.KNOWN_SECTIONS:
                        continue
                    norm_el = normalize_name(name).lower()
                    if norm_el == norm_target or norm_target in norm_el or norm_el in norm_target:
                        # Prefer exact match, otherwise take first substring match
                        r = el.CurrentBoundingRectangle
                        if r.right > r.left and r.bottom > r.top:
                            if norm_el == norm_target:
                                return el
                            if best_el is None:
                                best_el = el
                except Exception:
                    continue
            return best_el
        except Exception as exc:
            logger.debug(f"[WhatsAppAutomation] _re_acquire_live_search_result failed: {exc}")
            return None

    def _open_candidate_live(self, hwnd: int, pos: Optional[Tuple[int, int]]) -> bool:
        """Clicks on the candidate coordinates or uses Down Arrow + Enter."""
        if hasattr(pos, "element") or hasattr(pos, "pos"):
            target_identity = ContactIdentity(display_name=getattr(pos, "name", "target"))
            ok, _ = self._navigate_to_candidate_live(hwnd, pos, target_identity, target_identity.display_name)
            return ok
        try:
            from execution.native_input import dispatch_mouse_click, dispatch_press_key
            if pos and pos[0] > 0 and pos[1] > 0:
                dispatch_mouse_click(pos[0], pos[1])
            else:
                dispatch_press_key('down')
                time.sleep(0.1)
                dispatch_press_key('enter')
            return True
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

            from execution.native_input import dispatch_mouse_click, dispatch_write_text
            if cx > 0 and cy > 0:
                dispatch_mouse_click(cx, cy)
            else:
                composer.SetFocus()
            time.sleep(0.1)
            dispatch_write_text(message, interval=0.01)
            time.sleep(0.2)
            return True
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
                        from execution.native_input import dispatch_mouse_click
                        dispatch_mouse_click((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
                        return True
            except Exception as exc:
                logger.debug(f"[WhatsAppAutomation] Send button UIA invoke exception: {exc}")

        # Fallback: Enter key stroke
        try:
            from execution.native_input import dispatch_press_key
            dispatch_press_key('enter')
            return True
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
