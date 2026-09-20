"""
Chrome automation package for Buddy.
Provides structured Chrome state detection, process/window management, profile selection,
and deterministic address-bar navigation.
"""

from services.browser.chrome.chrome_state import (
    ChromeState,
    ChromeWindowState,
    ChromeNavigationState,
)
from services.browser.chrome.chrome_process_manager import ChromeProcessManager
from services.browser.chrome.chrome_window_manager import ChromeWindowManager, ChromeWindowInfo
from services.browser.chrome.chrome_profile_manager import ChromeProfileManager
from services.browser.chrome.chrome_navigation_controller import ChromeNavigationController
from services.browser.chrome.chrome_controller import ChromeController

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
