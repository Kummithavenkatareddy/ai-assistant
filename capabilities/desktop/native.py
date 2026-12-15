"""
Canonical Native Desktop Driver for Sam V2.
Physically migrated into execution/drivers/desktop/native.py during Phase E6.

Responsibility:
- Win32 window operations (focus, maximize, minimize, restore, close)
- Application launch via AppResolver
- File-system open operations (open_folder, get_folder_path)
- Keyboard media key control (play/pause/next/prev/stop)
- Chrome/browser native actions (delegates to capabilities.browser.drivers)
- VS Code actions (focus, shortcut, workspace open)

Does NOT:
- Own tasks or task lifecycle
- Call Orchestrator or TaskScheduler
- Call LLM
- Create resource locks
"""

from __future__ import annotations

import os
import subprocess
import time
import logging
from typing import Any, Dict

from contracts.action_result import ActionResult
from capabilities.desktop.router import (
    AutomationCapability,
    AutomationAction,
    AutomationContext,
    AutomationRegistry,
)
from capabilities.desktop.window import WindowController
from capabilities.desktop.keyboard import KeyboardController

logger = logging.getLogger(__name__)

try:
    import win32gui
    import win32con
    HAS_WIN32 = True
except ImportError:
    HAS_WIN32 = False


# ---------------------------------------------------------------------------
# ChromeAutomation
# ---------------------------------------------------------------------------

class ChromeAutomation(AutomationCapability):
    """Native strategy for controlling Google Chrome via Playwright/CDP."""

    @property
    def priority(self) -> int:
        return 100

    def get_health(self) -> str:
        return "AVAILABLE"

    def supports(self, action: AutomationAction, context: AutomationContext) -> bool:
        return action.action_type in (
            "browser_open", "browser_search", "open_url",
            "switch_tab", "enumerate_tabs", "read_urls",
            "navigate_tabs", "open_new_tab",
        )

    def confidence(self, action: AutomationAction, context: AutomationContext) -> float:
        return 1.0

    def execute(self, action: AutomationAction, context: AutomationContext) -> ActionResult:
        from capabilities.browser.drivers.controller import BrowserController
        controller = BrowserController.get()
        atype = action.action_type
        start_time = time.time()

        try:
            if atype in ("browser_open", "open_url", "navigate_tabs"):
                url = action.target or action.metadata.get("url", "")
                success = controller.open_url(url)
                msg = f"Navigated to URL: {url}" if success else "Failed to navigate URL"
            elif atype == "browser_search":
                engine = action.metadata.get("engine", "google")
                query = action.target or action.metadata.get("query", "")
                success = controller.search(engine, query)
                msg = f"Searched {engine} for: {query}" if success else "Failed to search browser"
            elif atype == "switch_tab":
                query = action.target or action.metadata.get("query", "")
                success = controller.switch_to_tab(query)
                msg = f"Switched to tab matching: {query}" if success else "Failed to switch tab"
            elif atype in ("enumerate_tabs", "read_urls"):
                pages = controller.get_browser_pages_info()
                action.metadata["pages"] = pages
                success = True
                msg = f"Retrieved {len(pages)} open browser tab(s)."
            elif atype == "open_new_tab":
                url = action.target or action.metadata.get("url", "about:blank")
                success = controller.open_new_tab(url)
                msg = f"Opened new tab: {url}" if success else "Failed to open new tab"
            else:
                return ActionResult.execution_failure(
                    action=atype, error=f"Unsupported Chrome action: {atype}",
                    error_type="NotSupportedError",
                )

            duration = round(time.time() - start_time, 3)
            if success:
                return ActionResult.execution_success(
                    action=atype, message=msg,
                    data={"duration_s": duration, "verification_status": msg},
                )
            else:
                return ActionResult.execution_failure(
                    action=atype, error=msg, error_type="BrowserActionError",
                )

        except Exception as exc:
            return ActionResult.execution_failure(
                action=atype, error=f"Chrome automation error: {exc}",
                error_type=type(exc).__name__,
            )


# ---------------------------------------------------------------------------
# VSCodeAutomation
# ---------------------------------------------------------------------------

class VSCodeAutomation(AutomationCapability):
    """Native strategy for controlling Visual Studio Code."""

    @property
    def priority(self) -> int:
        return 100

    def get_health(self) -> str:
        return "AVAILABLE"

    def supports(self, action: AutomationAction, context: AutomationContext) -> bool:
        return action.action_type in ("open_workspace", "vscode_shortcut", "focus_vscode")

    def confidence(self, action: AutomationAction, context: AutomationContext) -> float:
        return 1.0

    def execute(self, action: AutomationAction, context: AutomationContext) -> ActionResult:
        atype = action.action_type
        start_time = time.time()

        try:
            if atype == "open_workspace":
                workspace_path = action.target or action.metadata.get("path", "")
                if not workspace_path:
                    return ActionResult.execution_failure(
                        action=atype, error="No workspace path specified.",
                        error_type="InvalidArgumentsError",
                    )
                from core.app_resolver import get_app_resolver
                code_path = get_app_resolver().get_registry_path("vscode") or "code"
                subprocess.Popen([code_path, workspace_path], shell=True)
                time.sleep(1.0)
                return ActionResult.execution_success(
                    action=atype,
                    message=f"Launched VS Code workspace: {workspace_path}",
                )

            elif atype in ("focus_vscode", "focus_window"):
                hwnd = (
                    WindowController.find_window_by_title("Visual Studio Code")
                    or WindowController.find_window_by_title(" - Insiders")
                )
                if hwnd:
                    ok = WindowController.focus_window(hwnd)
                    if ok:
                        return ActionResult.execution_success(
                            action=atype, message="Focused VS Code window",
                        )
                return ActionResult.execution_failure(
                    action=atype, error="VS Code window not found.",
                    error_type="WindowNotFoundError",
                )

            elif atype == "vscode_shortcut":
                hwnd = (
                    WindowController.find_window_by_title("Visual Studio Code")
                    or WindowController.find_window_by_title(" - Insiders")
                )
                if hwnd:
                    WindowController.focus_window(hwnd)
                    time.sleep(0.2)
                hotkeys = action.metadata.get("hotkeys", [])
                if not hotkeys:
                    return ActionResult.execution_failure(
                        action=atype, error="No hotkeys list provided.",
                        error_type="InvalidArgumentsError",
                    )
                KeyboardController().send_shortcut(hotkeys)
                return ActionResult.execution_success(
                    action=atype, message=f"Sent hotkeys {hotkeys} to VS Code",
                )

            return ActionResult.execution_failure(
                action=atype, error=f"Unsupported VS Code action: {atype}",
                error_type="NotSupportedError",
            )

        except Exception as exc:
            return ActionResult.execution_failure(
                action=atype, error=f"VS Code automation error: {exc}",
                error_type=type(exc).__name__,
            )


# ---------------------------------------------------------------------------
# ExplorerAutomation
# ---------------------------------------------------------------------------

class ExplorerAutomation(AutomationCapability):
    """Native strategy for controlling Windows File Explorer."""

    @property
    def priority(self) -> int:
        return 100

    def get_health(self) -> str:
        return "AVAILABLE"

    def supports(self, action: AutomationAction, context: AutomationContext) -> bool:
        return action.action_type in ("open_folder", "get_folder_path")

    def confidence(self, action: AutomationAction, context: AutomationContext) -> float:
        return 1.0

    def execute(self, action: AutomationAction, context: AutomationContext) -> ActionResult:
        atype = action.action_type
        start_time = time.time()

        try:
            if atype == "open_folder":
                folder_path = action.target or action.metadata.get("path", "")
                if not folder_path:
                    return ActionResult.execution_failure(
                        action=atype, error="No folder path specified.",
                        error_type="InvalidArgumentsError",
                    )
                if not os.path.exists(folder_path):
                    return ActionResult.execution_failure(
                        action=atype,
                        error=f"Folder path does not exist: {folder_path}",
                        error_type="PathNotFoundError",
                    )
                os.startfile(folder_path)
                return ActionResult.execution_success(
                    action=atype, message=f"Opened folder path: {folder_path}",
                )

            elif atype == "get_folder_path":
                if not HAS_WIN32:
                    return ActionResult.execution_failure(
                        action=atype, error="Win32 environment not available.",
                        error_type="EnvironmentError",
                    )
                from core.desktop_context_manager import get_explorer_folder
                path = get_explorer_folder(context.hwnd)
                if path and path != "None":
                    action.metadata["path"] = path
                    return ActionResult.execution_success(
                        action=atype, message=f"Explorer path: {path}",
                        data={"path": path},
                    )
                return ActionResult.execution_failure(
                    action=atype,
                    error="Foreground window is not an Explorer window or path could not be queried.",
                    error_type="ExplorerQueryError",
                )

            return ActionResult.execution_failure(
                action=atype, error=f"Unsupported Explorer action: {atype}",
                error_type="NotSupportedError",
            )

        except Exception as exc:
            return ActionResult.execution_failure(
                action=atype, error=f"Explorer automation error: {exc}",
                error_type=type(exc).__name__,
            )


# ---------------------------------------------------------------------------
# SpotifyAutomation (media key control only — not Spotify API)
# ---------------------------------------------------------------------------

class SpotifyAutomation(AutomationCapability):
    """Native media key control for Spotify playback."""

    @property
    def priority(self) -> int:
        return 100

    def get_health(self) -> str:
        return "AVAILABLE"

    def supports(self, action: AutomationAction, context: AutomationContext) -> bool:
        return action.action_type in (
            "play_pause", "play", "pause", "next_track", "prev_track", "media_control"
        )

    def confidence(self, action: AutomationAction, context: AutomationContext) -> float:
        return 1.0

    def execute(self, action: AutomationAction, context: AutomationContext) -> ActionResult:
        atype = action.action_type
        target = action.target or action.metadata.get("control", "")
        kb = KeyboardController()
        control_str = (target.lower() if target else atype)

        key_mapped = ""
        if "play" in control_str or "pause" in control_str:
            key_mapped = "playpause"
        elif "next" in control_str:
            key_mapped = "nexttrack"
        elif "prev" in control_str or "back" in control_str:
            key_mapped = "prevtrack"
        elif "stop" in control_str:
            key_mapped = "stop"

        if key_mapped:
            try:
                kb.press_key(key_mapped)
                return ActionResult.execution_success(
                    action=atype, message=f"Pressed media key: {key_mapped}",
                    data={"key": key_mapped},
                )
            except Exception as exc:
                return ActionResult.execution_failure(
                    action=atype, error=f"Spotify media control failed: {exc}",
                    error_type=type(exc).__name__,
                )

        return ActionResult.execution_failure(
            action=atype,
            error=f"No media key mapping for: {control_str}",
            error_type="NotSupportedError",
        )


# ---------------------------------------------------------------------------
# WindowAutomation
# ---------------------------------------------------------------------------

class WindowAutomation(AutomationCapability):
    """Native strategy for generic window actions (focus, maximize, minimize, restore, close)."""

    @property
    def priority(self) -> int:
        return 100

    def get_health(self) -> str:
        return "AVAILABLE"

    def supports(self, action: AutomationAction, context: AutomationContext) -> bool:
        return action.action_type in (
            "focus_window", "maximize_window", "minimize_window",
            "restore_window", "close_window",
        )

    def confidence(self, action: AutomationAction, context: AutomationContext) -> float:
        return 0.9

    def execute(self, action: AutomationAction, context: AutomationContext) -> ActionResult:
        atype = action.action_type
        title_query = action.target or action.metadata.get("title", "")

        hwnd = action.metadata.get("hwnd")
        if not hwnd and title_query:
            hwnd = WindowController.find_window_by_title(title_query)
        if not hwnd:
            hwnd = context.hwnd

        if not hwnd:
            return ActionResult.execution_failure(
                action=atype, error="Target window handle or title not found.",
                error_type="WindowNotFoundError",
            )

        try:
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
                    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
                    success = True
                else:
                    KeyboardController().send_shortcut(["alt", "f4"])
                    success = True
                verif = "Sent window close command."

            if success:
                return ActionResult.execution_success(
                    action=atype, message=verif,
                    data={"hwnd": hwnd, "verification_status": verif},
                )
            return ActionResult.execution_failure(
                action=atype, error=f"Window operation failed: {atype}",
                error_type="WindowOperationError",
            )

        except Exception as exc:
            return ActionResult.execution_failure(
                action=atype, error=f"Window controller failed: {exc}",
                error_type=type(exc).__name__,
            )


# ---------------------------------------------------------------------------
# AppLaunchAutomation
# ---------------------------------------------------------------------------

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
        from capabilities.desktop.app_actions import open_app
        res = open_app(target)
        if res.get("success", False):
            return ActionResult.execution_success(
                action=action.action_type,
                message=f"Launched/Focused {target}",
                data={"target": target},
            )
        err_msg = res.get("error") or res.get("failure_reason") or f"Failed to launch/focus {target}"
        err_type = res.get("error_type") or "AppLaunchError"
        return ActionResult.execution_failure(
            action=action.action_type,
            error=err_msg,
            error_type=err_type,
            retryable=bool(res.get("retryable", False)) if "Invalid" not in str(err_type) else False,
        )


# Aliases for backward compatibility
WindowControlCapability = WindowAutomation
AppLaunchCapability = AppLaunchAutomation
KeyboardMediaCapability = SpotifyAutomation

AutomationRegistry.register(ChromeAutomation())
AutomationRegistry.register(VSCodeAutomation())
AutomationRegistry.register(ExplorerAutomation())
AutomationRegistry.register(SpotifyAutomation())
AutomationRegistry.register(WindowAutomation())
AutomationRegistry.register(AppLaunchAutomation())


__all__ = [
    "ChromeAutomation",
    "VSCodeAutomation",
    "ExplorerAutomation",
    "SpotifyAutomation",
    "WindowAutomation",
    "AppLaunchAutomation",
    "WindowControlCapability",
    "AppLaunchCapability",
    "KeyboardMediaCapability",
]

