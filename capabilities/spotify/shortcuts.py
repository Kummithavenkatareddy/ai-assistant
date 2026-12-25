"""
Central Spotify Shortcuts and Capability Mapping for Sam V2.

Provides deterministic keyboard shortcuts and media control mechanisms
for Spotify Desktop on Windows with state verification.
"""

from __future__ import annotations

import time
import ctypes
from enum import Enum
from typing import Optional, Dict, Any, Tuple
from logs.logger import logger

try:
    import win32gui
    import win32con
    import win32api
    HAS_WIN32 = True
except ImportError:
    HAS_WIN32 = False


class SpotifyShortcut(str, Enum):
    PLAY_PAUSE = "play_pause"
    PLAY = "play"
    PAUSE = "pause"
    RESUME = "resume"
    NEXT_TRACK = "next_track"
    PREVIOUS_TRACK = "previous_track"
    VOLUME_UP = "volume_up"
    VOLUME_DOWN = "volume_down"
    MUTE = "mute"
    FOCUS_SEARCH = "focus_search"


class SpotifyShortcutsManager:
    """
    Central manager for executing Spotify shortcuts and verifying resulting state.
    """

    # Hotkey combinations for Spotify Desktop
    SHORTCUT_KEYMAP: Dict[SpotifyShortcut, Tuple[str, ...]] = {
        SpotifyShortcut.NEXT_TRACK: ("ctrl", "right"),
        SpotifyShortcut.PREVIOUS_TRACK: ("ctrl", "left"),
        SpotifyShortcut.PLAY_PAUSE: ("space",),
        SpotifyShortcut.PLAY: ("space",),
        SpotifyShortcut.PAUSE: ("space",),
        SpotifyShortcut.RESUME: ("space",),
        SpotifyShortcut.VOLUME_UP: ("ctrl", "up"),
        SpotifyShortcut.VOLUME_DOWN: ("ctrl", "down"),
        SpotifyShortcut.FOCUS_SEARCH: ("ctrl", "k"),
        SpotifyShortcut.MUTE: ("ctrl", "shift", "down"),
    }

    @classmethod
    def get_shortcut_keys(cls, shortcut: SpotifyShortcut | str) -> Tuple[str, ...]:
        sc = SpotifyShortcut(shortcut) if isinstance(shortcut, str) else shortcut
        return cls.SHORTCUT_KEYMAP.get(sc, ())

    @classmethod
    def execute_shortcut(
        cls,
        shortcut: SpotifyShortcut | str,
        hwnd: Optional[int] = None,
        verify: bool = True,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Executes a deterministic Spotify shortcut and optionally verifies the state change.
        Returns: (success, reason, metadata)
        """
        from capabilities.spotify.controller import SpotifyController

        target_hwnd = hwnd or SpotifyController.get_spotify_hwnd()
        if not target_hwnd:
            return False, "Spotify window not found", {}

        SpotifyController.focus(target_hwnd)
        time.sleep(0.15)

        initial_track = SpotifyController.get_playing_track(hwnd=target_hwnd) if verify else None
        sc_str = shortcut.value if isinstance(shortcut, SpotifyShortcut) else str(shortcut).lower()

        try:
            from execution.native_input import dispatch_hotkey, dispatch_press_key
            import pyautogui
            pyautogui.FAILSAFE = False

            if sc_str in ("play_pause", "toggle"):
                dispatch_press_key('space')
                time.sleep(0.4)
                new_track = SpotifyController.get_playing_track(hwnd=target_hwnd) if verify else None
                return True, "Toggled play/pause", {"initial_track": initial_track, "current_track": new_track}

            elif sc_str in ("play", "resume"):
                return SpotifyController.resume(hwnd=target_hwnd)

            elif sc_str == "pause":
                return SpotifyController.pause(hwnd=target_hwnd)

            elif sc_str in ("next_track", "next"):
                return SpotifyController.next(hwnd=target_hwnd)

            elif sc_str in ("previous_track", "prev_track", "previous", "prev"):
                return SpotifyController.previous(hwnd=target_hwnd)

            elif sc_str == "volume_up":
                dispatch_hotkey('ctrl', 'up')
                return True, "Increased Spotify volume", {}

            elif sc_str == "volume_down":
                dispatch_hotkey('ctrl', 'down')
                return True, "Decreased Spotify volume", {}

            elif sc_str == "focus_search":
                dispatch_hotkey('ctrl', 'k')
                time.sleep(0.2)
                return True, "Focused Spotify search bar", {}

            elif sc_str == "mute":
                dispatch_hotkey('ctrl', 'shift', 'down')
                return True, "Muted Spotify", {}

            else:
                return False, f"Unknown Spotify shortcut: {shortcut}", {}

        except Exception as exc:
            logger.error(f"[SpotifyShortcuts] Shortcut execution failed for '{shortcut}': {exc}")
            return False, str(exc), {}


__all__ = ["SpotifyShortcut", "SpotifyShortcutsManager"]


try:
    from capabilities.spotify.controller import SpotifyController as _SC_Reg
    _SC_Reg._shortcut_executor = staticmethod(SpotifyShortcutsManager.execute_shortcut)
except Exception:
    pass
