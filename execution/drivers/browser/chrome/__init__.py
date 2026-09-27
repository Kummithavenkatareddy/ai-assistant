"""
Chrome automation package for sam.
Provides structured Chrome state detection, process/window management, profile selection,
and deterministic address-bar navigation.
"""

from execution.drivers.browser.chrome.chrome_state import (
    ChromeState,
    ChromeWindowState,
    ChromeNavigationState,
)
from execution.drivers.browser.chrome.chrome_process_manager import ChromeProcessManager
from execution.drivers.browser.chrome.chrome_window_manager import ChromeWindowManager, ChromeWindowInfo
from execution.drivers.browser.chrome.chrome_profile_manager import ChromeProfileManager
from execution.drivers.browser.chrome.chrome_navigation_controller import ChromeNavigationController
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
