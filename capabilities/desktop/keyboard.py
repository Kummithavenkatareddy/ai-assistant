"""
Canonical Keyboard Controller module for Sam V2.
Migrated to execution/drivers/desktop/keyboard.py during Phase E6.
Types inputs with variable human delays, supports shortcuts, hold/release controls, and clipboard copy/paste.
"""

import time
import random
from typing import List
import logging
import pyautogui

logger = logging.getLogger(__name__)


class KeyboardController:
    """Human-like keyboard interaction controller."""

    def __init__(self, typing_speed_multiplier: float = 1.0):
        self.speed_multiplier = typing_speed_multiplier

    def type_text(self, text: str) -> None:
        """Types text with variable delay between keystrokes to simulate a human."""
        from execution.native_input import dispatch_write_text
        for char in text:
            try:
                dispatch_write_text(char, interval=0.0)
            except Exception as e:
                logger.warning(f"[KeyboardController] write char '{char}' failed: {e}")

            # Base typing delay (randomized between 0.05 and 0.15 seconds)
            delay = random.uniform(0.04, 0.12) / self.speed_multiplier
            # Simulate natural pauses on punctuation and spaces
            if char in (" ", "\t"):
                delay += random.uniform(0.05, 0.12)
            elif char in (".", ",", "?", "!", "\n"):
                delay += random.uniform(0.15, 0.3)

            time.sleep(delay)

    def press_key(self, key: str) -> None:
        """Simulates single key press and release."""
        try:
            from execution.native_input import dispatch_press_key
            dispatch_press_key(key)
        except Exception as e:
            logger.warning(f"[KeyboardController] press key '{key}' failed: {e}")
        time.sleep(random.uniform(0.05, 0.1))

    def hold_key(self, key: str) -> None:
        """Holds a key down without releasing."""
        try:
            from execution.native_input import dispatch_hold_key
            dispatch_hold_key(key)
        except Exception as e:
            logger.warning(f"[KeyboardController] keyDown '{key}' failed: {e}")
        time.sleep(random.uniform(0.02, 0.05))

    def release_key(self, key: str) -> None:
        """Releases a held key."""
        try:
            from execution.native_input import dispatch_release_key
            dispatch_release_key(key)
        except Exception as e:
            logger.warning(f"[KeyboardController] keyUp '{key}' failed: {e}")
        time.sleep(random.uniform(0.02, 0.05))

    def send_shortcut(self, hotkeys: List[str]) -> None:
        """Simulates composite hotkey shortcut execution (e.g. ['ctrl', 'c'])."""
        try:
            from execution.native_input import dispatch_hotkey
            dispatch_hotkey(*hotkeys)
        except Exception as e:
            logger.warning(f"[KeyboardController] hotkey {hotkeys} failed: {e}")
        time.sleep(random.uniform(0.08, 0.15))

    def paste_text(self, text: str) -> None:
        """Copies text to system clipboard and simulates pasting via Ctrl+V shortcut."""
        import ctypes

        # Set clipboard text natively using ctypes to avoid external dependency issues
        try:
            ctypes.windll.user32.OpenClipboard(0)
            ctypes.windll.user32.EmptyClipboard()

            # Convert text to wide string bytes for global memory allocation
            text_bytes = text.encode('utf-16le') + b'\x00\x00'
            hMem = ctypes.windll.kernel32.GlobalAlloc(0x0042, len(text_bytes))  # GMEM_MOVEABLE=0x0002 | GMEM_ZEROINIT=0x0040
            pMem = ctypes.windll.kernel32.GlobalLock(hMem)
            ctypes.memmove(pMem, text_bytes, len(text_bytes))
            ctypes.windll.kernel32.GlobalUnlock(hMem)

            # CF_UNICODETEXT = 13
            ctypes.windll.user32.SetClipboardData(13, hMem)
            ctypes.windll.user32.CloseClipboard()

            # Simulate paste shortcut
            self.send_shortcut(["ctrl", "v"])
        except Exception as e:
            logger.warning(f"[KeyboardController] Clipboard paste failed: {e}. Falling back to normal typing.")
            self.type_text(text)


__all__ = ["KeyboardController"]
