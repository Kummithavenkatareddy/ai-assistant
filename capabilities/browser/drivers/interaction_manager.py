"""
Browser Interaction Manager for sam Phase 2.
Provides deterministic element interaction primitives (focus, type, press key, click, wait)
using Windows UI Automation and keystroke emulation, with vision as fallback.
Prohibits arbitrary coordinate clicking as the primary mechanism.
"""

from __future__ import annotations

import time
from typing import Optional, Dict, Any, Callable, Tuple
from logs.logger import logger
from capabilities.browser.state import BrowserVerificationStatus
from capabilities.browser.drivers.chrome_session import ChromeSessionManager


class BrowserInteractionManager:
    """Coordinates deterministic element interactions within active browser windows."""

    _instance: Optional["BrowserInteractionManager"] = None

    def __init__(self) -> None:
        self.session_manager = ChromeSessionManager.get()

    @classmethod
    def get(cls) -> "BrowserInteractionManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def press_key(self, key_name: str, hwnd: Optional[int] = None) -> bool:
        """
        Sends a deterministic key event to Chrome.
        Supports: 'enter', 'tab', 'escape', 'slash' ('/'), 'down', 'up'.
        """
        import ctypes
        u32 = ctypes.windll.user32
        KEYEVENTF_KEYUP = 0x0002

        key_map = {
            "enter": 0x0D,
            "return": 0x0D,
            "tab": 0x09,
            "escape": 0x1B,
            "esc": 0x1B,
            "slash": 0xBF,
            "/": 0xBF,
            "down": 0x28,
            "up": 0x26,
            "space": 0x20,
        }

        vk = key_map.get(key_name.lower())
        if not vk:
            logger.warning(f"[BROWSER][INTERACTION] Unsupported key: '{key_name}'")
            return False

        if hwnd:
            self.session_manager.focus_browser(hwnd)
            time.sleep(0.04)

        logger.info(f"[BROWSER][INTERACTION] Pressing key '{key_name}' (VK=0x{vk:02X})")
        from execution.native_input import tagged_keybd_event
        tagged_keybd_event(vk, key_up=False)
        time.sleep(0.04)
        tagged_keybd_event(vk, key_up=True)
        time.sleep(0.08)
        return True

    def type_text(self, text: str, hwnd: Optional[int] = None, submit: bool = False) -> bool:
        """
        Types or pastes text deterministically into the currently focused element.
        Optionally presses Enter after typing.
        """
        if not text:
            return False

        if hwnd:
            self.session_manager.focus_browser(hwnd)
            time.sleep(0.04)

        logger.info(f"[BROWSER][INTERACTION] Typing text: '{text}' (submit={submit})")

        # Paste via clipboard for instantaneous and exact text entry
        try:
            import win32clipboard
            import win32con
            win32clipboard.OpenClipboard()
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(text, win32con.CF_UNICODETEXT)
            win32clipboard.CloseClipboard()

            from execution.native_input import tagged_keybd_event
            VK_CONTROL = 0x11
            VK_V = 0x56

            tagged_keybd_event(VK_CONTROL, key_up=False)
            time.sleep(0.02)
            tagged_keybd_event(VK_V, key_up=False)
            time.sleep(0.04)
            tagged_keybd_event(VK_V, key_up=True)
            time.sleep(0.02)
            tagged_keybd_event(VK_CONTROL, key_up=True)
            time.sleep(0.08)
        except Exception as exc:
            logger.debug(f"[BROWSER][INTERACTION] Clipboard paste failed, falling back to keystrokes: {exc}")
            from execution.native_input import dispatch_write_text
            dispatch_write_text(text, interval=0.01)

        if submit:
            self.press_key("enter", hwnd=hwnd)

        return True

    def wait_for_condition(
        self,
        predicate: Callable[[], bool],
        timeout: float = 5.0,
        interval: float = 0.25,
        description: str = "condition"
    ) -> bool:
        """
        Bounded, non-blocking polling for a state condition.
        Never blocks indefinitely.
        """
        deadline = time.time() + timeout
        logger.debug(f"[BROWSER][WAIT] Waiting up to {timeout}s for {description}...")
        while time.time() < deadline:
            try:
                if predicate():
                    logger.info(f"[BROWSER][WAIT] {description} satisfied.")
                    return True
            except Exception as exc:
                logger.debug(f"[BROWSER][WAIT] Exception while checking {description}: {exc}")
            time.sleep(interval)

        logger.warning(f"[BROWSER][WAIT] Timeout ({timeout}s) waiting for {description}.")
        return False
