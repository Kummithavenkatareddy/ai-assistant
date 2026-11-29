"""
Chrome automation state definitions.
Provides structured state detection for Chrome process, window, profile, and navigation.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, Dict, Any


class ChromeWindowState(str, Enum):
    CHROME_NOT_RUNNING = "CHROME_NOT_RUNNING"
    CHROME_PROCESS_RUNNING = "CHROME_PROCESS_RUNNING"
    CHROME_WINDOW_FOUND = "CHROME_WINDOW_FOUND"
    CHROME_WINDOW_FOCUSED = "CHROME_WINDOW_FOCUSED"
    CHROME_PROFILE_CHOOSER_VISIBLE = "CHROME_PROFILE_CHOOSER_VISIBLE"
    CHROME_BROWSER_READY = "CHROME_BROWSER_READY"


class ChromeNavigationState(str, Enum):
    NAVIGATION_REQUESTED = "NAVIGATION_REQUESTED"
    NAVIGATION_STARTED = "NAVIGATION_STARTED"
    NAVIGATION_WAITING = "NAVIGATION_WAITING"
    NAVIGATION_READY = "NAVIGATION_READY"
    NAVIGATION_VERIFIED = "NAVIGATION_VERIFIED"
    NAVIGATION_VERIFICATION_UNAVAILABLE = "NAVIGATION_VERIFICATION_UNAVAILABLE"
    NAVIGATION_FAILED = "NAVIGATION_FAILED"
    NAVIGATION_TIMEOUT = "NAVIGATION_TIMEOUT"


@dataclass
class ChromeState:
    process_running: bool = False
    window_found: bool = False
    focused: bool = False
    profile_chooser: bool = False
    browser_ready: bool = False
    profile_name: Optional[str] = None
    profile_directory: Optional[str] = None
    hwnd: int = 0
    title: str = ""
    pid: int = 0
    state_enum: ChromeWindowState = ChromeWindowState.CHROME_NOT_RUNNING
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "process_running": self.process_running,
            "window_found": self.window_found,
            "focused": self.focused,
            "profile_chooser": self.profile_chooser,
            "browser_ready": self.browser_ready,
            "profile_name": self.profile_name,
            "profile_directory": self.profile_directory,
            "hwnd": self.hwnd,
            "title": self.title,
            "pid": self.pid,
            "state_enum": self.state_enum.value if hasattr(self.state_enum, "value") else str(self.state_enum),
            "metadata": self.metadata,
        }
