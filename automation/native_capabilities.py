import os
import subprocess
import time
import logging
from typing import List, Dict, Any

from automation.desktop_automation_router import (
    AutomationCapability,
    AutomationAction,
    ActionResult,
    AutomationContext,
    AutomationRegistry
)

from automation.window_controller import WindowController
from automation.keyboard_controller import KeyboardController
from browser.browser_controller import BrowserController

logger = logging.getLogger(__name__)

# Try importing Win32 libraries for extra native calls
try:
    import win32gui
    import win32con
    import win32process
    import win32api
    HAS_WIN32 = True
except ImportError:
    HAS_WIN32 = False


class ChromeAutomation(AutomationCapability):
    """Native strategy for controlling Google Chrome via Playwright and CDP."""

    @property
    def priority(self) -> int:
        return 100

    def get_health(self) -> str:
        return "AVAILABLE"

    def supports(self, action: AutomationAction, context: AutomationContext) -> bool:
        supported_types = ("browser_open", "browser_search", "open_url", 
                           "switch_tab", "enumerate_tabs", "read_urls", 
                           "navigate_tabs", "open_new_tab")
        return action.action_type in supported_types

    def confidence(self, action: AutomationAction, context: AutomationContext) -> float:
        return 1.0

    def execute(self, action: AutomationAction, context: AutomationContext) -> ActionResult:
        controller = BrowserController.get()
        atype = action.action_type
        start_time = time.time()
        
        try:
            if atype in ("browser_open", "open_url", "navigate_tabs"):
                url = action.target or action.metadata.get("url", "")
                success = controller.open_url(url)
                verif = f"Navigated to URL: {url}" if success else "Failed to navigate URL"
                
            elif atype == "browser_search":
                engine = action.metadata.get("engine", "google")
                query = action.target or action.metadata.get("query", "")
                success = controller.search(engine, query)
                verif = f"Searched {engine} for: {query}" if success else "Failed to search browser"
                
            elif atype == "switch_tab":
                query = action.target or action.metadata.get("query", "")
                success = controller.switch_to_tab(query)
                verif = f"Switched to tab matching: {query}" if success else "Failed to switch tab"
                
            elif atype in ("enumerate_tabs", "read_urls"):
                pages = controller.get_browser_pages_info()
                success = True
                verif = f"Retrieved {len(pages)} open browser tab(s)."
                action.metadata["pages"] = pages
                
            elif atype == "open_new_tab":
                url = action.target or action.metadata.get("url", "about:blank")
                success = controller.open_new_tab(url)
                verif = f"Opened new tab: {url}" if success else "Failed to open new tab"
                
            else:
                return ActionResult("NOT_SUPPORTED", failure_reason=f"Unsupported Chrome action: {atype}")
                
            duration = round(time.time() - start_time, 3)
            status = "SUCCESS" if success else "FAILED"
            return ActionResult(status, duration, verification_status=verif)
            
        except Exception as e:
            duration = round(time.time() - start_time, 3)
            return ActionResult("FAILED", duration, failure_reason=f"Chrome automation error: {e}")


class VSCodeAutomation(AutomationCapability):
    """Native strategy for controlling Visual Studio Code."""

    @property
    def priority(self) -> int:
        return 100

    def get_health(self) -> str:
        return "AVAILABLE"

    def supports(self, action: AutomationAction, context: AutomationContext) -> bool:
        supported_types = ("open_workspace", "vscode_shortcut", "focus_vscode")
        return action.action_type in supported_types

    def confidence(self, action: AutomationAction, context: AutomationContext) -> float:
        return 1.0

    def execute(self, action: AutomationAction, context: AutomationContext) -> ActionResult:
        atype = action.action_type
        start_time = time.time()
        
        try:
            if atype == "open_workspace":
                workspace_path = action.target or action.metadata.get("path", "")
                if not workspace_path:
                    return ActionResult("FAILED", failure_reason="No workspace path specified.")
                
                # Check for executable code.exe resolver
                from core.app_resolver import get_app_resolver
                code_path = get_app_resolver().get_registry_path("vscode")
                if not code_path:
                    # Fallback to system command
                    code_path = "code"
                
                subprocess.Popen([code_path, workspace_path], shell=True)
                # Verification verification check
                time.sleep(1.0)
                duration = round(time.time() - start_time, 3)
                return ActionResult("SUCCESS", duration, verification_status=f"Launched VS Code workspace: {workspace_path}")
                
            elif atype in ("focus_vscode", "focus_window"):
                hwnd = WindowController.find_window_by_title("Visual Studio Code") or WindowController.find_window_by_title(" - Insiders")
                if hwnd:
                    ok = WindowController.focus_window(hwnd)
                    duration = round(time.time() - start_time, 3)
                    status = "SUCCESS" if ok else "FAILED"
                    return ActionResult(status, duration, verification_status="Focused VS Code window")
                return ActionResult("FAILED", failure_reason="VS Code window not found.")
                
            elif atype == "vscode_shortcut":
                # Ensure VS Code is focused
                hwnd = WindowController.find_window_by_title("Visual Studio Code") or WindowController.find_window_by_title(" - Insiders")
                if hwnd:
                    WindowController.focus_window(hwnd)
                    time.sleep(0.2)
                
                hotkeys = action.metadata.get("hotkeys", [])
                if not hotkeys:
                    return ActionResult("FAILED", failure_reason="No hotkeys list provided.")
                
                KeyboardController().send_shortcut(hotkeys)
                duration = round(time.time() - start_time, 3)
                return ActionResult("SUCCESS", duration, verification_status=f"Sent hotkeys {hotkeys} to VS Code")
                
            else:
                return ActionResult("NOT_SUPPORTED", failure_reason=f"Unsupported VS Code action: {atype}")
                
        except Exception as e:
            duration = round(time.time() - start_time, 3)
            return ActionResult("FAILED", duration, failure_reason=f"VS Code automation error: {e}")


class ExplorerAutomation(AutomationCapability):
    """Native strategy for controlling Windows File Explorer."""

    @property
    def priority(self) -> int:
        return 100

    def get_health(self) -> str:
        return "AVAILABLE"

    def supports(self, action: AutomationAction, context: AutomationContext) -> bool:
        supported_types = ("open_folder", "get_folder_path")
        return action.action_type in supported_types

    def confidence(self, action: AutomationAction, context: AutomationContext) -> float:
        return 1.0

    def execute(self, action: AutomationAction, context: AutomationContext) -> ActionResult:
        atype = action.action_type
        start_time = time.time()
        
        try:
            if atype == "open_folder":
                folder_path = action.target or action.metadata.get("path", "")
                if not folder_path:
                    return ActionResult("FAILED", failure_reason="No folder path specified.")
                
                if not os.path.exists(folder_path):
                    return ActionResult("FAILED", failure_reason=f"Folder path does not exist: {folder_path}")
                
                os.startfile(folder_path)
                duration = round(time.time() - start_time, 3)
                return ActionResult("SUCCESS", duration, verification_status=f"Opened folder path: {folder_path}")
                
            elif atype == "get_folder_path":
                # Extract path of foreground explorer window
                if not HAS_WIN32:
                    return ActionResult("FAILED", failure_reason="Win32 environment not available.")
                
                from core.desktop_context_manager import get_explorer_folder
                path = get_explorer_folder(context.hwnd)
                duration = round(time.time() - start_time, 3)
                if path and path != "None":
                    action.metadata["path"] = path
                    return ActionResult("SUCCESS", duration, verification_status=f"Explorer path: {path}")
                return ActionResult("FAILED", failure_reason="Foreground window is not an Explorer window or folder path could not be queried.")
                
            else:
                return ActionResult("NOT_SUPPORTED", failure_reason=f"Unsupported Explorer action: {atype}")
                
        except Exception as e:
            duration = round(time.time() - start_time, 3)
            return ActionResult("FAILED", duration, failure_reason=f"Explorer automation error: {e}")


class SpotifyAutomation(AutomationCapability):
    """Native strategy for controlling Spotify playback via media session virtual keys."""

    @property
    def priority(self) -> int:
        return 100

    def get_health(self) -> str:
        return "AVAILABLE"

    def supports(self, action: AutomationAction, context: AutomationContext) -> bool:
        supported_types = ("play_pause", "play", "pause", "next_track", "prev_track", "media_control")
        return action.action_type in supported_types


    def confidence(self, action: AutomationAction, context: AutomationContext) -> float:
        return 1.0

    def execute(self, action: AutomationAction, context: AutomationContext) -> ActionResult:
        atype = action.action_type
        target = action.target or action.metadata.get("control", "")
        start_time = time.time()
        
        try:
            # Map action type / target to virtual key inputs
            kb = KeyboardController()
            key_mapped = ""
            
            control_str = target.lower() if target else atype
            if "play" in control_str or "pause" in control_str:
                key_mapped = "playpause"
            elif "next" in control_str:
                key_mapped = "nexttrack"
            elif "prev" in control_str or "back" in control_str:
                key_mapped = "prevtrack"
            elif "stop" in control_str:
                key_mapped = "stop"
                
            if key_mapped:
                kb.press_key(key_mapped)
                duration = round(time.time() - start_time, 3)
                return ActionResult("SUCCESS", duration, verification_status=f"Pressed media key: {key_mapped}")
            else:
                return ActionResult("NOT_SUPPORTED", failure_reason=f"No media key mapping for: {control_str}")
                
        except Exception as e:
            duration = round(time.time() - start_time, 3)
            return ActionResult("FAILED", duration, failure_reason=f"Spotify media control failed: {e}")


class WindowAutomation(AutomationCapability):
    """Native strategy for generic window actions (Maximize, Minimize, Close, Focus)."""

    @property
    def priority(self) -> int:
        return 100

    def get_health(self) -> str:
        return "AVAILABLE"

    def supports(self, action: AutomationAction, context: AutomationContext) -> bool:
        supported_types = ("focus_window", "maximize_window", "minimize_window", "restore_window", "close_window")
        return action.action_type in supported_types

    def confidence(self, action: AutomationAction, context: AutomationContext) -> float:
        # Generically supports window controls with high confidence
        return 0.9

    def execute(self, action: AutomationAction, context: AutomationContext) -> ActionResult:
        atype = action.action_type
        title_query = action.target or action.metadata.get("title", "")
        start_time = time.time()
        
        try:
            # First look for handle
            hwnd = action.metadata.get("hwnd")
            if not hwnd and title_query:
                hwnd = WindowController.find_window_by_title(title_query)
            if not hwnd:
                hwnd = context.hwnd # Fallback to active window if nothing specified
                
            if not hwnd:
                return ActionResult("FAILED", failure_reason="Target window handle or title not found.")
                
            success = False
            verif = ""
            
            if atype == "focus_window":
                success = WindowController.focus_window(hwnd)
                verif = "Focused target window."
            elif atype == "maximize_window":
                success = WindowController.maximize_window(hwnd)
                verif = "Maximized target window."
            elif atype == "minimize_window":
                success = WindowController.minimize_window(hwnd)
                verif = "Minimized target window."
            elif atype == "restore_window":
                success = WindowController.restore_window(hwnd)
                verif = "Restored target window state."
            elif atype == "close_window":
                if HAS_WIN32:
                    # WM_CLOSE = 0x0010
                    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
                    success = True
                else:
                    KeyboardController().send_shortcut(["alt", "f4"])
                    success = True
                verif = "Sent window close command."
                
            duration = round(time.time() - start_time, 3)
            status = "SUCCESS" if success else "FAILED"
            return ActionResult(status, duration, verification_status=verif)
            
        except Exception as e:
            duration = round(time.time() - start_time, 3)
            return ActionResult("FAILED", duration, failure_reason=f"Window controller failed: {e}")


class AppLaunchAutomation(AutomationCapability):
    """Native strategy for launching and focusing applications."""

    @property
    def priority(self) -> int:
        return 100

    def get_health(self) -> str:
        return "AVAILABLE"

    def supports(self, action: AutomationAction, context: AutomationContext) -> bool:
        return action.action_type in ("open_app", "launch_app")

    def confidence(self, action: AutomationAction, context: AutomationContext) -> float:
        return 1.0

    def execute(self, action: AutomationAction, context: AutomationContext) -> ActionResult:
        target = action.target or action.metadata.get("target", "")
        start_time = time.time()
        
        from actions.app_actions import open_app
        res = open_app(target)
        duration = round(time.time() - start_time, 3)
        if res.get("success", False):
            return ActionResult("SUCCESS", duration, verification_status=f"Launched/Focused {target}")
        else:
            return ActionResult("FAILED", duration, failure_reason=res.get("failure_reason", f"Failed to launch/focus {target}"))


# Dynamic registration on import
AutomationRegistry.register(ChromeAutomation())
AutomationRegistry.register(VSCodeAutomation())
AutomationRegistry.register(ExplorerAutomation())
AutomationRegistry.register(SpotifyAutomation())
AutomationRegistry.register(WindowAutomation())
AutomationRegistry.register(AppLaunchAutomation())
