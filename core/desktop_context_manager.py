import os
import time
import ctypes
import threading
from datetime import datetime
from typing import Dict, Any, List, Optional, Callable
import win32gui
import win32process
import win32api
import win32con
from logs.logger import logger
from core.vision_interfaces import ContextPlugin

# Native structures for Power Status
class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ('ACLineStatus', ctypes.c_byte),
        ('BatteryFlag', ctypes.c_byte),
        ('BatteryLifePercent', ctypes.c_byte),
        ('Reserved1', ctypes.c_byte),
        ('BatteryLifeTime', ctypes.c_ulong),
        ('BatteryFullLifeTime', ctypes.c_ulong),
    ]

# Native structures for Memory Status
class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ('dwLength', ctypes.c_ulong),
        ('dwMemoryLoad', ctypes.c_ulong),
        ('ullTotalPhys', ctypes.c_ulonglong),
        ('ullAvailPhys', ctypes.c_ulonglong),
        ('ullTotalPageFile', ctypes.c_ulonglong),
        ('ullAvailPageFile', ctypes.c_ulonglong),
        ('ullTotalVirtual', ctypes.c_ulonglong),
        ('ullAvailVirtual', ctypes.c_ulonglong),
        ('ullAvailExtendedVirtual', ctypes.c_ulonglong),
    ]

# Native structures for CPU Times
class FILETIME(ctypes.Structure):
    _fields_ = [
        ('dwLowDateTime', ctypes.c_ulong),
        ('dwHighDateTime', ctypes.c_ulong),
    ]


def get_system_times():
    idle = FILETIME()
    kernel = FILETIME()
    user = FILETIME()
    if ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        def to_int(ft):
            return (ft.dwHighDateTime << 32) + ft.dwLowDateTime
        return to_int(idle), to_int(kernel), to_int(user)
    return 0, 0, 0


class CPUCalculator:
    def __init__(self):
        self.last_idle = 0
        self.last_kernel = 0
        self.last_user = 0
        self.initialized = False

    def get_cpu_usage(self) -> float:
        idle, kernel, user = get_system_times()
        if not self.initialized:
            self.last_idle = idle
            self.last_kernel = kernel
            self.last_user = user
            self.initialized = True
            return 0.0
            
        idle_diff = idle - self.last_idle
        kernel_diff = kernel - self.last_kernel
        user_diff = user - self.last_user
        
        self.last_idle = idle
        self.last_kernel = kernel
        self.last_user = user
        
        system_diff = kernel_diff + user_diff
        if system_diff <= 0:
            return 0.0
            
        cpu = ((system_diff - idle_diff) / system_diff) * 100.0
        return round(max(0.0, min(100.0, cpu)), 1)


def get_battery_info() -> str:
    status = SYSTEM_POWER_STATUS()
    if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        percent = status.BatteryLifePercent
        if percent == 255:
            return "100% (AC Power)"
        charging_str = "Charging" if status.ACLineStatus == 1 else "Discharging"
        return f"{percent}% ({charging_str})"
    return "100% (AC Power)"


def get_ram_usage() -> float:
    stat = MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(stat)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
        return float(stat.dwMemoryLoad)
    return 0.0


def get_network_status() -> str:
    flags = ctypes.c_ulong()
    if ctypes.windll.wininet.InternetGetConnectedState(ctypes.byref(flags), 0):
        return "Connected"
    return "Disconnected"


def get_browser_details(hwnd, exe_name: str):
    browser = "unknown"
    browser_url = "None"
    browser_title = "None"
    
    exe_lower = exe_name.lower()
    if "chrome" in exe_lower:
        browser = "Chrome"
    elif "edge" in exe_lower:
        browser = "Edge"
    elif "firefox" in exe_lower:
        browser = "Firefox"
    elif "brave" in exe_lower:
        browser = "Brave"
    else:
        return browser, browser_url, browser_title

    try:
        title = win32gui.GetWindowText(hwnd)
        if title:
            browser_title = title
    except Exception:
        pass

    # UI Automation to fetch URL
    try:
        import comtypes.client
        clsid = "{ff48dba4-ae3c-4f71-947b-965025990d76}"
        uia = comtypes.client.CreateObject(clsid)
        element = uia.ElementFromHandle(hwnd)
        if element:
            # address_box covers Chrome/Edge/Brave, urlbar-input covers Firefox
            for auto_id in ["address_box", "urlbar-input"]:
                condition = uia.CreatePropertyCondition(30011, auto_id) # UIA_AutomationIdPropertyId = 30011
                addr_element = element.FindFirst(4, condition) # TreeScope_Descendants = 4
                if addr_element:
                    val = addr_element.GetCurrentPropertyValue(30045) # UIA_ValueValuePropertyId = 30045
                    if val:
                        browser_url = str(val)
                        break
    except Exception as e:
        logger.debug(f"[DesktopContextManager] Failed to get browser URL via UIA: {e}")
        
    if browser_url == "None" and "chrome" in exe_lower:
        try:
            from services.automation.browser_controller import find_existing_browser_target
            info = find_existing_browser_target("")
            if info.get("tab_url"):
                browser_url = info["tab_url"]
        except Exception:
            pass

    return browser, browser_url, browser_title


def get_vscode_details(window_title: str):
    workspace = "unknown"
    active_file = "None"
    
    if window_title:
        title_clean = window_title.replace(" - Visual Studio Code", "").replace(" - Insiders", "")
        parts = title_clean.split(" - ")
        if len(parts) >= 2:
            active_file = parts[0].lstrip("● ").strip()
            workspace = parts[1].strip()
        elif len(parts) == 1 and parts[0] != "Visual Studio Code":
            workspace = parts[0].strip()
            active_file = "None"
            
    return workspace, active_file


def get_explorer_folder(hwnd) -> str:
    try:
        import comtypes.client
        shell = comtypes.client.CreateObject("Shell.Application")
        windows = shell.Windows()
        for i in range(windows.Count):
            window = windows.Item(i)
            if window and getattr(window, "HWND", 0) == hwnd:
                path = window.Document.Folder.Self.Path
                return str(path)
    except Exception:
        pass
    return "None"


def get_spotify_song() -> str:
    """Returns the currently playing Spotify song title via window enumeration, or 'None'."""
    try:
        import ctypes
        from ctypes import wintypes
        import psutil

        user32 = ctypes.windll.user32
        h_desk = user32.OpenDesktopW("default", 0, False, 0x01FF)
        if h_desk:
            user32.SetThreadDesktop(h_desk)

        results = []

        def enum_proc(hwnd, lparam):
            try:
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    cls_buff = ctypes.create_unicode_buffer(256)
                    user32.GetClassNameW(hwnd, cls_buff, 256)
                    if cls_buff.value == "Chrome_WidgetWin_1":
                        pid = wintypes.DWORD()
                        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                        try:
                            pname = psutil.Process(pid.value).name().lower()
                        except Exception:
                            pname = ""
                        if "spotify" in pname:
                            buff = ctypes.create_unicode_buffer(length + 1)
                            user32.GetWindowTextW(hwnd, buff, length + 1)
                            title = buff.value.strip()
                            if title and title not in ("Spotify", "Spotify Free", "Spotify Premium"):
                                results.append(title)
            except Exception:
                pass
            return True

        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumDesktopWindows.argtypes = [wintypes.HANDLE, WNDENUMPROC, wintypes.LPARAM]
        user32.EnumDesktopWindows.restype = wintypes.BOOL

        cb = WNDENUMPROC(enum_proc)
        if h_desk:
            user32.EnumDesktopWindows(h_desk, cb, 0)
        else:
            user32.EnumWindows(cb, 0)

        for r in results:
            if r and r not in ["Spotify", "Spotify Free", "Spotify Premium"]:
                return r
    except Exception as exc:
        logger.debug(f"[DesktopContextManager] Error checking Spotify song: {exc}")

    return "None"


class DesktopContextManager:
    """Monitors active windows, browsers, VS Code, and system specs in a background thread."""

    def __init__(self, poll_interval_ms: int = 1000) -> None:
        self.poll_interval_ms: int = poll_interval_ms
        self.context: Dict[str, Any] = {}
        self.subscribers: List[Callable[[Dict[str, Any]], None]] = []
        
        self._thread: Optional[threading.Thread] = None
        self._running: bool = False
        self._lock: threading.Lock = threading.Lock()
        self.plugins: List[ContextPlugin] = []

    def register_plugin(self, plugin: ContextPlugin) -> None:
        """Registers a context plugin (e.g. OCR/Vision context)."""
        with self._lock:
            if plugin not in self.plugins:
                self.plugins.append(plugin)
                logger.info(f"[DesktopContextManager] Registered context plugin: {plugin.__class__.__name__}")

    def start(self) -> None:
        """Starts background context polling thread."""
        with self._lock:
            if self._running:
                return
            self._running = True
            self._thread = threading.Thread(
                target=self._poll_loop,
                daemon=True,
                name="DesktopContextPollingThread"
            )
            self._thread.start()
            logger.info("[DesktopContextManager] Subsystem started.")

    def stop(self) -> None:
        """Stops background context polling thread."""
        with self._lock:
            if not self._running:
                return
            self._running = False
            
        if self._thread:
            self._thread.join(timeout=2.0)
            if self._thread.is_alive():
                logger.warning("[DesktopContextManager] Polling thread did not terminate within timeout on stop().")
        logger.info("[DesktopContextManager] Subsystem stopped.")

    def subscribe(self, callback: Callable[[Dict[str, Any]], None]) -> None:
        """Subscribes callback to changes in desktop context."""
        with self._lock:
            if callback not in self.subscribers:
                self.subscribers.append(callback)

    def on_context_changed(self) -> None:
        """Invokes all subscribed callbacks when state changes."""
        # Copy subscribers and context under lock to prevent concurrent modification
        with self._lock:
            callbacks = list(self.subscribers)
            ctx_snapshot = dict(self.context)
        for cb in callbacks:
            try:
                cb(ctx_snapshot)
            except Exception as e:
                logger.error(f"[DesktopContextManager] Callback error: {e}")

    # ── Vision-aware context properties ───────────────────────────────────

    @property
    def current_screen_summary(self) -> Optional[str]:
        """Returns cached screen summary from VisionManager, or None."""
        try:
            from core.vision_manager import get_vision_manager
            scene = get_vision_manager().cache.cached_scene
            return scene.summary if scene else None
        except Exception:
            return None

    @property
    def visible_objects(self) -> list:
        """Returns cached DetectedElement list from VisionManager, or empty list."""
        try:
            from core.vision_manager import get_vision_manager
            scene = get_vision_manager().cache.cached_scene
            return scene.elements if scene else []
        except Exception:
            return []

    @property
    def visible_text(self) -> list:
        """Returns cached OCR text fragments from VisionManager, or empty list."""
        try:
            from core.vision_manager import get_vision_manager
            scene = get_vision_manager().cache.cached_scene
            if scene and scene.ocr_text:
                return [t.strip() for t in scene.ocr_text.split("|") if t.strip()]
            return []
        except Exception:
            return []

    def get_desktop_context(self) -> Dict[str, Any]:
        """Returns the current desktop context dict (thread-safe copy)."""
        with self._lock:
            return dict(self.context)

    def refresh_context(self) -> Dict[str, Any]:
        """Synchronously captures the latest foreground window, browser info, etc. and updates self.context."""
        try:
            hwnd = win32gui.GetForegroundWindow()
            foreground_app = "unknown"
            window_title = "None"
            
            if hwnd:
                try:
                    window_title = win32gui.GetWindowText(hwnd)
                except Exception:
                    pass
                    
                try:
                    _, pid = win32process.GetWindowThreadProcessId(hwnd)
                    handle = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                    exe = win32process.GetModuleFileNameEx(handle, 0)
                    foreground_app = os.path.basename(exe)
                except Exception:
                    pass
            
            browser = "None"
            browser_url = "None"
            browser_title = "None"
            workspace = "None"
            active_file = "None"
            
            app_lower = foreground_app.lower()
            if any(b in app_lower for b in ["chrome", "msedge", "firefox", "brave"]):
                browser, browser_url, browser_title = get_browser_details(hwnd, foreground_app)
            elif "code" in app_lower:
                workspace, active_file = get_vscode_details(window_title)
            elif "explorer" in app_lower:
                folder = get_explorer_folder(hwnd)
                if folder != "None":
                    workspace = folder
                    window_title = f"Explorer: {folder}"
            
            music = get_spotify_song()
            battery = get_battery_info()
            cpu = 0.0
            ram = get_ram_usage()
            network = get_network_status()
            
            new_context = {
                "foreground_app": foreground_app,
                "window_title": window_title,
                "browser": browser,
                "browser_url": browser_url,
                "browser_title": browser_title,
                "workspace": workspace,
                "active_file": active_file,
                "music": music,
                "battery": battery,
                "cpu": cpu,
                "ram": ram,
                "network": network,
                "last_changed": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
            
            with self._lock:
                state_changed = False
                if not self.context:
                    state_changed = True
                else:
                    check_fields = [
                        "foreground_app", "window_title", "browser_url",
                        "workspace", "active_file", "music", "network"
                    ]
                    for f in check_fields:
                        if self.context.get(f) != new_context.get(f):
                            state_changed = True
                            break
                self.context = new_context
                
            if state_changed:
                try:
                    from core.vision_manager import get_vision_manager
                    get_vision_manager().invalidate_cache()
                except Exception:
                    pass
                self.on_context_changed()
                
            return new_context
        except Exception as e:
            logger.error(f"[DesktopContextManager] Synchronous refresh error: {e}", exc_info=True)
            return self.get_desktop_context()

    def _poll_loop(self) -> None:
        try:
            ctypes.windll.ole32.CoInitialize(None)
        except Exception:
            pass
            
        cpu_calc = CPUCalculator()
        
        while self._running:
            try:
                hwnd = win32gui.GetForegroundWindow()
                
                foreground_app = "unknown"
                window_title = "None"
                
                if hwnd:
                    try:
                        window_title = win32gui.GetWindowText(hwnd)
                    except Exception:
                        pass
                        
                    try:
                        _, pid = win32process.GetWindowThreadProcessId(hwnd)
                        handle = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                        exe = win32process.GetModuleFileNameEx(handle, 0)
                        foreground_app = os.path.basename(exe)
                    except Exception:
                        pass
                
                browser = "None"
                browser_url = "None"
                browser_title = "None"
                workspace = "None"
                active_file = "None"
                
                app_lower = foreground_app.lower()
                
                if any(b in app_lower for b in ["chrome", "msedge", "firefox", "brave"]):
                    browser, browser_url, browser_title = get_browser_details(hwnd, foreground_app)
                elif "code" in app_lower:
                    workspace, active_file = get_vscode_details(window_title)
                elif "explorer" in app_lower:
                    folder = get_explorer_folder(hwnd)
                    if folder != "None":
                        workspace = folder
                        window_title = f"Explorer: {folder}"
                
                music = get_spotify_song()
                battery = get_battery_info()
                cpu = cpu_calc.get_cpu_usage()
                ram = get_ram_usage()
                network = get_network_status()
                
                new_context = {
                    "foreground_app": foreground_app,
                    "window_title": window_title,
                    "browser": browser,
                    "browser_url": browser_url,
                    "browser_title": browser_title,
                    "workspace": workspace,
                    "active_file": active_file,
                    "music": music,
                    "battery": battery,
                    "cpu": cpu,
                    "ram": ram,
                    "network": network,
                    "last_changed": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                }
                
                with self._lock:
                    plugins_snapshot = list(self.plugins)
                for plugin in plugins_snapshot:
                    try:
                        plugin.on_poll(new_context)
                    except Exception as pe:
                        logger.error(f"[DesktopContextManager] Plugin error in {plugin.__class__.__name__}: {pe}")
                
                # Compare and swap context under lock
                with self._lock:
                    state_changed = False
                    if not self.context:
                        state_changed = True
                    else:
                        check_fields = [
                            "foreground_app", "window_title", "browser_url",
                            "workspace", "active_file", "music", "network"
                        ]
                        for f in check_fields:
                            if self.context.get(f) != new_context.get(f):
                                state_changed = True
                                break
                    self.context = new_context
                
                if state_changed:
                    logger.debug(f"[DesktopContextManager] State changed: {new_context.get('foreground_app')} | {new_context.get('window_title')}")
                    # Invalidate vision cache on context change
                    try:
                        from core.vision_manager import get_vision_manager
                        get_vision_manager().invalidate_cache()
                    except Exception:
                        pass
                    self.on_context_changed()
                    
            except Exception as e:
                logger.error(f"[DesktopContextManager] Polling error: {e}", exc_info=True)
                
            time.sleep(self.poll_interval_ms / 1000.0)
            
        try:
            ctypes.windll.ole32.CoUninitialize()
        except Exception:
            pass


_instance: Optional[DesktopContextManager] = None
_instance_lock = threading.Lock()

def get_desktop_context_manager() -> DesktopContextManager:
    global _instance
    if _instance is None:
        with _instance_lock:
            if _instance is None:
                _instance = DesktopContextManager()
    return _instance
