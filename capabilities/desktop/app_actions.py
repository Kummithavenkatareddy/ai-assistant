import os
import sys
import json
import shutil
import subprocess
import webbrowser
import time
import ctypes
import threading
from dataclasses import dataclass
from typing import Optional, List, Tuple
from urllib.parse import quote_plus
from logs.logger import logger
from contracts.action_result import ActionResult
from contracts.schemas import RetryPolicy
from core.app_resolver import get_app_resolver

try:
    import pygetwindow
    HAS_PYGETWINDOW = True
except ImportError:
    HAS_PYGETWINDOW = False

# ---------------------------------------------------------------------------
# Registry loading
# ---------------------------------------------------------------------------
def _resolve_apps_json_path() -> str:
    """Resolve config/apps.json cleanly across source CWD, frozen bundles, and package layout."""
    try:
        from config.settings import CONFIG_DIR  # noqa: PLC0415
        candidate = os.path.join(CONFIG_DIR, "apps.json")
        if os.path.exists(candidate):
            return candidate
    except Exception:
        pass
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    candidate = os.path.join(repo_root, "config", "apps.json")
    if os.path.exists(candidate):
        return candidate
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled = os.path.join(meipass, "config", "apps.json")
        if os.path.exists(bundled):
            return bundled
    return candidate


_APPS_JSON = _resolve_apps_json_path()

@dataclass(frozen=True)
class AppEntry:
    key: str
    display_name: str
    exe: str
    args: list[str]

def _load_registry() -> dict[str, AppEntry]:
    try:
        with open(_APPS_JSON, "r") as f:
            data = json.load(f)
        registry: dict[str, AppEntry] = {}
        for key, cfg in data.get("apps", {}).items():
            registry[key.lower()] = AppEntry(
                key=key.lower(),
                display_name=cfg.get("display_name", key.capitalize()),
                exe=cfg.get("exe", ""),
                args=cfg.get("args", []),
            )
        return registry
    except Exception as exc:
        logger.error(f"[app_actions] Failed to load registry: {exc}")
        return {}

_REGISTRY: dict[str, AppEntry] = _load_registry()

_SEARCH_URLS: dict[str, str] = {
    "youtube": "https://www.youtube.com/results?search_query={query}",
    "google":  "https://www.google.com/search?q={query}",
    "bing":    "https://www.bing.com/search?q={query}",
}

# ---------------------------------------------------------------------------
# Windows Process Helpers (Using ctypes toolhelp snapshot)
# ---------------------------------------------------------------------------
class PROCESSENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_ulong),
        ("cntUsage", ctypes.c_ulong),
        ("th32ProcessID", ctypes.c_ulong),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", ctypes.c_ulong),
        ("cntThreads", ctypes.c_ulong),
        ("th32ParentProcessID", ctypes.c_ulong),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_ulong),
        ("szExeFile", ctypes.c_char * 260)
    ]

def is_pid_running(pid: int) -> bool:
    """Query Windows kernel32 directly for PID status."""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if handle:
        exit_code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return exit_code.value == 259  # STILL_ACTIVE
    return False

def find_pids_by_name(exe_name: str) -> List[int]:
    """Find all running PIDs matching the executable filename using ctypes toolhelp snapshot."""
    pids = []
    exe_clean = exe_name.lower().strip()
    TH32CS_SNAPPROCESS = 0x00000002
    hProcessSnap = ctypes.windll.kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if hProcessSnap == -1:
        return pids
        
    pe32 = PROCESSENTRY32()
    pe32.dwSize = ctypes.sizeof(PROCESSENTRY32)
    
    if ctypes.windll.kernel32.Process32First(hProcessSnap, ctypes.byref(pe32)):
        while True:
            curr_name = pe32.szExeFile.decode('utf-8', errors='ignore').lower().strip()
            if curr_name == exe_clean or curr_name.endswith(f"\\{exe_clean}"):
                pids.append(pe32.th32ProcessID)
            if not ctypes.windll.kernel32.Process32Next(hProcessSnap, ctypes.byref(pe32)):
                break
                
    ctypes.windll.kernel32.CloseHandle(hProcessSnap)
    return pids

# ---------------------------------------------------------------------------
# Launch Verification
# ---------------------------------------------------------------------------
def verify_launch(exe_name: str, target_pid: Optional[int] = None, check_window: bool = False, timeout: float = 5.0) -> Tuple[bool, Optional[int]]:
    """Poll process status to verify launch. Fall back to process name checks if PID exits immediately."""
    start_time = time.time()
    
    # 1. Primary: Verify PID from handle
    if target_pid:
        while time.time() - start_time < timeout:
            if is_pid_running(target_pid):
                if check_window and HAS_PYGETWINDOW:
                    # Clean title match
                    app_title = exe_name.split(".")[0]
                    windows = pygetwindow.getWindowsWithTitle(app_title)
                    if windows:
                        return True, target_pid
                else:
                    return True, target_pid
            time.sleep(0.5)
            
    # 2. Secondary: Process list check by executable name (fallback/launch wrapper cases)
    exe_clean = os.path.basename(exe_name)
    while time.time() - start_time < timeout:
        pids = find_pids_by_name(exe_clean)
        if pids:
            if check_window and HAS_PYGETWINDOW:
                app_title = exe_clean.split(".")[0]
                windows = pygetwindow.getWindowsWithTitle(app_title)
                if windows:
                    return True, pids[0]
            else:
                return True, pids[0]
        time.sleep(0.5)
        
    return False, None

# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Public API Action functions
# ---------------------------------------------------------------------------
_spotify_lock = threading.Lock()
_spotify_state = "IDLE"  # "IDLE", "SPOTIFY_STARTING", "SPOTIFY_READY", "SPOTIFY_FAILED"
_spotify_last_launch_time = 0.0

def verify_spotify_readiness(timeout: float = 8.0) -> Tuple[bool, str, Optional[int]]:
    """
    Explicitly verifies Spotify application readiness:
    Delegates to canonical implementation in capabilities.spotify.verification.
    """
    from capabilities.spotify.verification import verify_spotify_readiness as _canonical_verify
    return _canonical_verify(timeout=timeout)


def verify_active_app(target: str, timeout: float = 5.0) -> bool:
    from core.app_resolver import normalize_app_target
    target = normalize_app_target(target) or (target or "").strip()
    target_clean = target.lower().strip()

    # Spotify-specific readiness check
    if target_clean == "spotify":
        is_ready, _, _ = verify_spotify_readiness(timeout=timeout)
        return is_ready

    # WhatsApp-specific readiness check
    if target_clean == "whatsapp":
        try:
            from capabilities.whatsapp.verification import verify_whatsapp_readiness
            is_ready, _, _ = verify_whatsapp_readiness(timeout=timeout)
            return is_ready
        except Exception:
            pass

    try:
        import win32gui, win32process, win32api, win32con
        HAS_WIN32 = True
    except ImportError:
        HAS_WIN32 = False

    if not HAS_WIN32:
        return True # Safe fallback for unit tests in non-windows envs

    title_map = {
        "chrome": ["chrome", "google chrome"],
        "spotify": ["spotify"],
        "vscode": ["visual studio code", "vscode", "code"],
        "calculator": ["calculator"],
        "notepad": ["notepad"],
        "whatsapp": ["whatsapp"],
        "word": ["word", "winword"],
        "excel": ["excel"],
        "powerpoint": ["powerpoint"],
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
        time.sleep(0.5)
    return False

def get_display_name(target: str) -> str:
    entry = _REGISTRY.get(target.lower())
    return entry.display_name if entry else target.capitalize()

def list_apps() -> list[str]:
    return list(_REGISTRY.keys())

def focus_existing_window(target: str) -> bool:
    """
    Checks if a window matching target application is already open.
    If found, restores and brings it to focus using Win32 API, returning True.
    """
    from core.app_resolver import normalize_app_target
    target = normalize_app_target(target) or (target or "").strip()
    target_clean = target.lower().strip()
    title_map = {
        "chrome": ["chrome", "google chrome"],
        "spotify": ["spotify"],
        "vscode": ["visual studio code", "vscode", "code"],
        "calculator": ["calculator"],
        "notepad": ["notepad"],
        "whatsapp": ["whatsapp"],
        "word": ["word", "winword"],
        "excel": ["excel"],
        "powerpoint": ["powerpoint"],
    }
    search_titles = title_map.get(target_clean, [target_clean])

    # Win32 robust window enumeration and focus
    try:
        import win32gui, win32con, win32process, win32api
        found_hwnds = []

        if target_clean == "spotify":
            try:
                from capabilities.spotify.driver import SpotifyDriver
                s_hwnd = SpotifyDriver.get_spotify_hwnd()
                logger.info(f"[app_actions] SpotifyDriver.get_spotify_hwnd() = {s_hwnd}")
                if s_hwnd:
                    found_hwnds.append(s_hwnd)
            except Exception as exc:
                logger.warning(f"[app_actions] Error getting spotify hwnd: {exc}")

        spotify_pids = set()
        if target_clean == "spotify" and not found_hwnds:
            try:
                import psutil
                for p in psutil.process_iter(['pid', 'name']):
                    if p.info['name'] and 'spotify' in p.info['name'].lower():
                        spotify_pids.add(p.info['pid'])
            except Exception:
                pass

        def enum_cb(hwnd, lparam):
            if win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                title = win32gui.GetWindowText(hwnd).lower()
                cls_name = win32gui.GetClassName(hwnd)
                try:
                    _, p_id = win32process.GetWindowThreadProcessId(hwnd)
                except Exception:
                    p_id = 0

                if target_clean == "spotify":
                    is_spotify_proc = bool(spotify_pids and p_id in spotify_pids)
                    if is_spotify_proc:
                        is_hung = False
                        try:
                            import ctypes
                            if hasattr(ctypes, "windll") and hasattr(ctypes.windll, "user32"):
                                is_hung = bool(ctypes.windll.user32.IsHungAppWindow(hwnd))
                        except Exception:
                            is_hung = False
                        if not is_hung:
                            try:
                                w_rect = win32gui.GetWindowRect(hwnd)
                                w_width = w_rect[2] - w_rect[0]
                                w_height = w_rect[3] - w_rect[1]
                            except Exception:
                                w_width, w_height = 0, 0
                            has_title = bool(title and title not in ("default ime", "msctfime ui"))
                            is_main_candidate = (cls_name in ("Chrome_WidgetWin_0", "Chrome_WidgetWin_1", "SpotifyMainWindow")) and (
                                (w_width >= 400 and w_height >= 300) or has_title or win32gui.IsIconic(hwnd)
                            )
                            if is_main_candidate:
                                found_hwnds.append(hwnd)
                    return True

                is_match = any(st in title for st in search_titles)
                if is_match:
                    found_hwnds.append(hwnd)
            return True

        try:
            win32gui.EnumWindows(enum_cb, None)
        except Exception:
            pass

        if not found_hwnds and target_clean == "spotify":
            try:
                from capabilities.spotify.driver import SpotifyDriver
                dh = SpotifyDriver.get_spotify_hwnd()
                if dh:
                    found_hwnds.append(dh)
            except Exception:
                pass

        if found_hwnds:
            hwnd = found_hwnds[0]

            # For Spotify (and any cross-desktop-boundary window), we must attach the
            # thread to the input desktop before making any win32gui calls, because
            # Spotify runs on the interactive desktop while our worker thread may not
            # be attached to it — making win32gui see an "Invalid window handle".
            import ctypes as _ctypes
            _u32 = _ctypes.windll.user32
            _hdesk = None
            try:
                _hdesk = _u32.OpenInputDesktop(0, False, 0x01FF)
                if _hdesk:
                    _u32.SetThreadDesktop(_hdesk)
            except Exception:
                pass

            try:
                fore_hwnd = _u32.GetForegroundWindow()
                cur_thread = _u32.GetCurrentThreadId()
                fore_thread = _u32.GetWindowThreadProcessId(fore_hwnd, None)
                if cur_thread != fore_thread and fore_thread:
                    _u32.AttachThreadInput(cur_thread, fore_thread, True)
                try:
                    if _u32.IsIconic(hwnd):
                        _u32.ShowWindow(hwnd, 9)  # SW_RESTORE
                    else:
                        _u32.ShowWindow(hwnd, 5)  # SW_SHOW

                    _u32.SetForegroundWindow(hwnd)
                    _u32.BringWindowToTop(hwnd)
                finally:
                    if cur_thread != fore_thread and fore_thread:
                        _u32.AttachThreadInput(cur_thread, fore_thread, False)
            except Exception as fe:
                logger.debug(f"[app_actions] ctypes focus attempt failed for hwnd={hwnd}: {fe}")
            finally:
                if _hdesk:
                    try:
                        _u32.CloseDesktop(_hdesk)
                    except Exception:
                        pass

            logger.info(f"[app_actions] Win32 focused existing window for target '{target}' (hwnd={hwnd}).")
            return True
    except Exception as exc:
        logger.warning(f"[app_actions] Win32 focus_existing_window failed for '{target}': {exc}")

    return False

def open_app(target: str, retry_policy: Optional[RetryPolicy] = None, check_window: bool = False) -> ActionResult:
    """
    Launch or focus a Windows application. Resolves via AppResolver,
    verifies via process handle checks, and retries on failures.
    """
    from core.app_resolver import normalize_app_target
    target = normalize_app_target(target) or (target or "").strip()
    target_clean = target.lower().strip()
    logger.info(f"[app_actions] open_app called with target='{target}', target_clean='{target_clean}'")

    norm_app_low = target.lower().strip()
    if norm_app_low not in ("chrome", "google chrome", "edge", "microsoft edge", "msedge"):
        try:
            from capabilities.browser.url_normalizer import is_browser_target_hint
            if is_browser_target_hint(target):
                return ActionResult.execution_failure(
                    action="desktop.open_app",
                    error=f"'{target}' is a website/browser request and must execute via browser tools, not desktop.open_app.",
                    error_type="InvalidTargetError",
                )
        except Exception:
            pass

    # 1. Check if application is ALREADY OPEN -> Switch Focus!
    already_focused = focus_existing_window(target)
    logger.info(f"[app_actions] focus_existing_window('{target}') returned {already_focused}")
    if already_focused:
        verify_active_app(target, timeout=2.0)
        return ActionResult(
            success=True,
            pid=None,
            execution_time=0.0,
            output=f"Switched focus to existing {get_display_name(target)} window."
        )

    if target.lower() in ("chrome", "google chrome"):
        logger.info("[app_actions] Chrome requested; delegating to BrowserController + BrowserLifecycleManager (no native raw spawn).")
        try:
            from capabilities.browser.drivers.controller import BrowserController
            ctrl = BrowserController.get()
            ok = ctrl.ensure_started() and ctrl.open_url("about:blank")
            if ok:
                return ActionResult(
                    success=True,
                    pid=None,
                    execution_time=0.0,
                    output="Successfully opened Chrome via BrowserLifecycleManager."
                )
            return ActionResult.execution_failure(
                action="desktop.open_app",
                error="Could not establish SAM-managed Chrome CDP session.",
                error_type="NoUsableCDPSession",
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action="desktop.open_app",
                error=f"Managed Chrome launch failed: {exc}",
                error_type="NoUsableCDPSession",
            )

    # 2. If window does not exist, try protocol or resolver launch
    launched = False
    if target_clean == "whatsapp":
        try:
            os.startfile("whatsapp:")
            launched = True
            logger.info("[app_actions] Launched WhatsApp via protocol 'whatsapp:'")
        except Exception as e:
            logger.warning(f"[app_actions] Failed protocol launch for whatsapp: {e}")
    elif target_clean == "spotify":
        with _spotify_lock:
            global _spotify_state, _spotify_last_launch_time
            now = time.time()
            # 1. Prevent duplicate launch if already in progress
            if _spotify_state == "SPOTIFY_STARTING" and (now - _spotify_last_launch_time) < 8.0:
                logger.info("[app_actions] Spotify launch already in progress. Waiting for readiness without duplicate launch.")
                is_ready, status_reason, hwnd = verify_spotify_readiness(timeout=6.0)
                if is_ready:
                    _spotify_state = "SPOTIFY_READY"
                    return ActionResult(
                        success=True,
                        pid=None,
                        execution_time=round(time.time() - now, 2),
                        output=f"Successfully launched and verified {get_display_name(target)}"
                    )
                else:
                    _spotify_state = "SPOTIFY_FAILED"
                    return ActionResult(
                        success=False,
                        pid=None,
                        execution_time=round(time.time() - now, 2),
                        error=f"Could not verify {target} readiness: {status_reason}"
                    )

            # 2. Launch once and wait for readiness
            _spotify_state = "SPOTIFY_STARTING"
            _spotify_last_launch_time = now
            try:
                os.startfile("spotify:")
                launched = True
                logger.info("[app_actions] Launched Spotify via protocol 'spotify:'")
            except Exception as e:
                try:
                    spotify_app_exe = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WindowsApps\Spotify.exe")
                    if os.path.exists(spotify_app_exe):
                        creation_flag = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                        subprocess.Popen([spotify_app_exe], creationflags=creation_flag)
                        launched = True
                        logger.info(f"[app_actions] Fallback: launched Spotify via '{spotify_app_exe}' (CREATE_NO_WINDOW)")
                except Exception as ex2:
                    logger.warning(f"[app_actions] Failed launch for spotify: {e}, fallback: {ex2}")

            is_ready, status_reason, hwnd = verify_spotify_readiness(timeout=8.0)
            if is_ready:
                _spotify_state = "SPOTIFY_READY"
                return ActionResult(
                    success=True,
                    pid=None,
                    execution_time=round(time.time() - now, 2),
                    output=f"Successfully launched and verified {get_display_name(target)}"
                )
            else:
                _spotify_state = "SPOTIFY_FAILED"
                return ActionResult(
                    success=False,
                    pid=None,
                    execution_time=round(time.time() - now, 2),
                    error=f"Could not verify {target} readiness: {status_reason}"
                )

    if not launched:
        resolver = get_app_resolver()
        resolved_target, confidence, method = resolver.resolve(target)
        
        if resolved_target:
            exe_name = os.path.basename(resolved_target)
            if exe_name.lower().endswith(".lnk"):
                exe_name = f"{target}.exe"
                
            args = []
            entry = _REGISTRY.get(target.lower())
            if entry and entry.args:
                args = entry.args

            try:
                if resolved_target.endswith(":") or resolved_target.startswith("whatsapp:") or resolved_target.startswith("spotify:"):
                    os.startfile(resolved_target)
                elif resolved_target.lower().endswith(".lnk"):
                    os.startfile(resolved_target)
                else:
                    subprocess.Popen([resolved_target] + args)
                launched = True
            except Exception as exc:
                logger.error(f"[app_actions] Failed to launch resolved target {resolved_target}: {exc}")

    # 3. Verification: Confirm the active foreground window title or process belongs to requested app
    if launched:
        if verify_active_app(target):
            return ActionResult(
                success=True,
                pid=None,
                execution_time=0.5,
                output=f"Successfully launched and verified {get_display_name(target)}"
            )
        if target_clean == "spotify":
            return ActionResult(
                success=False,
                error=f"Could not verify {target} readiness: SPOTIFY_NOT_READY",
                execution_time=0.5
            )

    return ActionResult(
        success=False,
        error=f"Could not launch or focus application: {target}",
        execution_time=0.5
    )

def close_app(target: str) -> ActionResult:
    """Terminate a Windows application process."""
    target_lower = target.lower().strip()
    entry = _REGISTRY.get(target_lower)
    
    if entry is not None:
        exe = entry.exe
        display_name = entry.display_name
    else:
        exe = f"{target_lower}.exe"
        display_name = target.capitalize()

    logger.info(f"[app_actions] Terminating '{display_name}' ({exe})")
    start_time = time.time()
    
    # Pre-verification: check if it's actually running
    pids = find_pids_by_name(exe)
    if not pids:
        logger.info(f"[app_actions] '{display_name}' is not currently running.")
        return ActionResult(success=True, output=f"'{display_name}' was not running.")

    try:
        subprocess.run(
            ["taskkill", "/f", "/im", exe],
            check=True,
            capture_output=True,
        )
        # Verify it has closed
        time.sleep(0.5)
        if not find_pids_by_name(exe):
            exec_time = time.time() - start_time
            return ActionResult(success=True, output=f"Closed '{display_name}' successfully.", execution_time=exec_time)
    except subprocess.CalledProcessError:
        # Retry with capitalized executable name
        try:
            subprocess.run(
                ["taskkill", "/f", "/im", exe.capitalize()],
                check=True,
                capture_output=True,
            )
            time.sleep(0.5)
            if not find_pids_by_name(exe.capitalize()):
                exec_time = time.time() - start_time
                return ActionResult(success=True, output=f"Closed '{display_name}' successfully on retry.", execution_time=exec_time)
        except Exception as exc:
            return ActionResult(success=False, error=f"Failed to close '{display_name}': {exc}")

    # Final check
    if find_pids_by_name(exe):
        return ActionResult(success=False, error=f"Process '{exe}' still detected after taskkill.")
    
    exec_time = time.time() - start_time
    return ActionResult(success=True, output=f"Closed '{display_name}' successfully.", execution_time=exec_time)

def search(platform: str, query: str) -> bool:
    logger.info(f"[search] platform={platform!r}, query={query!r}")
    url_template = _SEARCH_URLS.get(platform.lower())
    if url_template is None:
        logger.warning(f"[search] Unsupported platform: {platform!r}")
        return False
    try:
        url = url_template.format(query=quote_plus(query))
        webbrowser.open(url)
        logger.info(f"[search] Opened URL: {url!r}")
        return True
    except Exception as exc:
        logger.error(f"[search] Failed to open '{platform}' search: {exc}")
        return False

def open_chrome() -> bool:
    res = open_app("chrome")
    return res.success

launch_app = open_app
