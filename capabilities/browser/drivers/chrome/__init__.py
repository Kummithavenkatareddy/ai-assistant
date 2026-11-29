"""
Chrome automation package for sam.
Provides structured Chrome state detection, process/window management, profile selection,
and deterministic address-bar navigation.
"""

from capabilities.browser.drivers.chrome.chrome_state import (
    ChromeState,
    ChromeWindowState,
    ChromeNavigationState,
)
from capabilities.browser.drivers.chrome.chrome_process_manager import ChromeProcessManager
from capabilities.browser.drivers.chrome.chrome_window_manager import ChromeWindowManager, ChromeWindowInfo
from capabilities.browser.drivers.chrome.chrome_profile_manager import ChromeProfileManager
from capabilities.browser.drivers.chrome.chrome_navigation_controller import ChromeNavigationController
# ChromeController is now canonical at execution/drivers/browser/chrome_window.py
# Import lazily to avoid circular import with chrome_window.py


__all__ = [
    "ChromeState",
    "ChromeWindowState",
    "ChromeNavigationState",
    "ChromeProcessManager",
    "ChromeWindowManager",
    "ChromeWindowInfo",
    "ChromeProfileManager",
    "ChromeNavigationController",
    "ChromeController",
]


def __getattr__(name: str):
    if name == "ChromeController":
        from capabilities.browser.drivers.chrome_window import ChromeController
        return ChromeController
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
