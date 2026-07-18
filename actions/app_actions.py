import os
import json
import shutil
import subprocess
import webbrowser
import time
import ctypes
from dataclasses import dataclass
from typing import Optional, List, Tuple
from urllib.parse import quote_plus
from logs.logger import logger
from core.models import ActionResult, RetryPolicy
from core.app_resolver import get_app_resolver

try:
    import pygetwindow
    HAS_PYGETWINDOW = True
except ImportError:
    HAS_PYGETWINDOW = False

# ---------------------------------------------------------------------------
# Registry loading
# ---------------------------------------------------------------------------
_APPS_JSON = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "config", "apps.json",
)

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
# Public API Action functions
# ---------------------------------------------------------------------------
def get_display_name(target: str) -> str:
    entry = _REGISTRY.get(target.lower())
    return entry.display_name if entry else target.capitalize()

def list_apps() -> list[str]:
    return list(_REGISTRY.keys())

def open_app(target: str, retry_policy: Optional[RetryPolicy] = None, check_window: bool = False) -> ActionResult:
    """
    Launch a Windows application. Resolves via AppResolver,
    verifies via process handle checks, and retries on failures.
    """
    if target.lower() == "chrome":
        logger.info("[app_actions] Special case: Chrome requested, delegating to browser_controller.")
        from browser import browser_controller
        ok = browser_controller.open_url("about:blank")
        return ActionResult(
            success=ok,
            pid=None,
            execution_time=0.0,
            output="Successfully opened Chrome via browser controller." if ok else "Failed to open Chrome."
        )

    if retry_policy is None:
        # Default retry policy
        retry_policy = RetryPolicy(max_retries=1, backoff_factor=1.0)
        
    resolver = get_app_resolver()
    resolved_target, confidence, method = resolver.resolve(target)
    
    if not resolved_target:
        return ActionResult(success=False, error=f"Could not resolve application path for: '{target}'")
        
    exe_name = os.path.basename(resolved_target)
    if exe_name.lower().endswith(".lnk"):
        # Map link key to standard exe
        exe_name = f"{target}.exe"
        
    args = []
    entry = _REGISTRY.get(target.lower())
    if entry and entry.args:
        args = entry.args

    attempt = 0
    max_attempts = retry_policy.max_retries + 1
    backoff = retry_policy.backoff_factor

    start_exec = time.time()
    last_err = None

    while attempt < max_attempts:
        attempt += 1
        logger.info(f"[app_actions] Launch attempt {attempt}/{max_attempts} for '{target}' (resolved via '{method}' to '{resolved_target}')")
        
        proc = None
        pid = None
        
        try:
            if resolved_target.endswith(":") or resolved_target.startswith("whatsapp:"):
                # Protocol launch
                os.startfile(resolved_target)
            elif resolved_target.lower().endswith(".lnk"):
                # Shortcut launch
                os.startfile(resolved_target)
            else:
                # Executable file launch
                proc = subprocess.Popen([resolved_target] + args)
                pid = proc.pid
                
            # Verification loop
            verified, active_pid = verify_launch(exe_name, pid, check_window=check_window)
            if verified:
                exec_time = time.time() - start_exec
                return ActionResult(
                    success=True,
                    pid=active_pid,
                    execution_time=exec_time,
                    output=f"Successfully opened {get_display_name(target)}"
                )
            else:
                last_err = "Verification failed: Process or window not detected within timeout."
                logger.warning(f"[app_actions] Launch verification failed for '{target}' (attempt {attempt})")
                
        except Exception as exc:
            last_err = str(exc)
            logger.error(f"[app_actions] Failed to launch '{target}' on attempt {attempt}: {exc}")
            
        if attempt < max_attempts:
            time.sleep(backoff)
            backoff *= 1.5
            
    exec_time = time.time() - start_exec
    return ActionResult(
        success=False,
        error=f"Failed to launch '{target}'. {last_err}",
        execution_time=exec_time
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
