"""
Canonical Spotify Desktop Automation Driver for Sam.
Consolidated into execution/drivers/spotify/ during Phase E3.

Handles:
- Process & window detection (Win32 / ctypes)
- Application launch & Spotify URI protocol dispatch
- Window foreground activation
- Search input (keyboard hotkeys with URI fallback)
- UIA Play button discovery and invocation
- Current playing song detection via desktop window enumeration

CRITICAL INVARIANT:
This driver contains only low-level application automation and interaction.
It does NOT import Orchestrator, TaskScheduler, ExecutiveAgent, LLMs, or UI.
"""

from __future__ import annotations

import os
import re
import time
import urllib.parse
from typing import Optional, Tuple, List, Dict, Any, Set

from logs.logger import logger

# Noise words to discard during track salience matching
SPOTIFY_NOISE_WORDS: Set[str] = {
    "play", "by", "on", "the", "a", "an", "and", "in", "of", "for", "to",
    "spotify", "song", "songs", "music", "track", "tracks"
}


class SpotifyDriver:
    """
    Low-level driver for interacting with Spotify Desktop on Windows.
    """

    @staticmethod
    def get_spotify_hwnd() -> Optional[int]:
        """
        Finds Spotify's primary window (Chrome_WidgetWin_0, Chrome_WidgetWin_1, or SpotifyMainWindow)
        using desktop enumeration.
        """
        try:
            import ctypes
            from ctypes import wintypes
            import psutil

            user32 = ctypes.windll.user32
            h_desk = user32.OpenDesktopW("default", 0, False, 0x01FF)
            if h_desk:
                user32.SetThreadDesktop(h_desk)

            found_hwnd = None

            def enum_proc(hwnd, lparam):
                nonlocal found_hwnd
                cls_buff = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(hwnd, cls_buff, 256)
                cls_val = cls_buff.value
                if cls_val in ("Chrome_WidgetWin_0", "Chrome_WidgetWin_1", "SpotifyMainWindow"):
                    pid = wintypes.DWORD()
                    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    try:
                        pname = psutil.Process(pid.value).name().lower()
                    except Exception:
                        pname = ""
                    if "spotify" in pname:
                        try:
                            if user32.IsHungAppWindow(hwnd):
                                return True
                        except Exception:
                            pass
                        found_hwnd = hwnd
                        return False
                return True

            WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            user32.EnumDesktopWindows.argtypes = [wintypes.HANDLE, WNDENUMPROC, wintypes.LPARAM]
            user32.EnumDesktopWindows.restype = wintypes.BOOL

            cb = WNDENUMPROC(enum_proc)
            if h_desk:
                user32.EnumDesktopWindows(h_desk, cb, 0)
            else:
                user32.EnumWindows(cb, 0)

            return found_hwnd
        except Exception as exc:
            logger.debug(f"[SpotifyDriver] Error in get_spotify_hwnd: {exc}")
            return None

    @classmethod
    def focus_spotify_window(cls, hwnd: Optional[int] = None) -> bool:
        """Brings Spotify window to the foreground if present."""
        try:
            import ctypes
            user32 = ctypes.windll.user32
            target_hwnd = hwnd or cls.get_spotify_hwnd()
            if target_hwnd:
                user32.ShowWindow(target_hwnd, 9)  # SW_RESTORE
                user32.SetForegroundWindow(target_hwnd)
                return True
        except Exception as exc:
            logger.debug(f"[SpotifyDriver] Could not focus Spotify window: {exc}")
        return False

    @classmethod
    def launch_uri(cls, uri: str = "spotify:") -> bool:
        """Dispatches a Spotify protocol URI (e.g. 'spotify:', 'spotify:search:...')."""
        try:
            os.startfile(uri)
            logger.info(f"[SpotifyDriver] Dispatched URI: '{uri}'")
            return True
        except Exception as exc:
            logger.warning(f"[SpotifyDriver] Failed to dispatch URI '{uri}': {exc}")
            return False

    @classmethod
    def get_playing_track(cls) -> str:
        """Returns the currently playing Spotify song title from the window title, or 'None'."""
        try:
            import ctypes
            from ctypes import wintypes
            import psutil

            user32 = ctypes.windll.user32
            h_desk = user32.OpenDesktopW("default", 0, False, 0x01FF)
            if h_desk:
                user32.SetThreadDesktop(h_desk)

            results: List[str] = []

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

            return results[0] if results else "None"
        except Exception as exc:
            logger.debug(f"[SpotifyDriver] Error in get_playing_track: {exc}")
            return "None"

    @classmethod
    def search_via_ui(cls, query: str, hwnd: Optional[int] = None) -> bool:
        """Executes a search via Ctrl+K keyboard shortcut with URI fallback."""
        clean_q = query.strip()
        if not clean_q:
            return False

        cls.focus_spotify_window(hwnd)
        time.sleep(0.3)

        try:
            import pyautogui
            pyautogui.FAILSAFE = False
            pyautogui.hotkey('ctrl', 'k')
            time.sleep(0.3)
            pyautogui.hotkey('ctrl', 'a')
            time.sleep(0.1)
            pyautogui.press('backspace')
            time.sleep(0.1)
            pyautogui.write(clean_q, interval=0.03)
            time.sleep(0.2)
            pyautogui.press('enter')
            time.sleep(1.0)
            return True
        except Exception as kb_err:
            logger.warning(f"[SpotifyDriver] Keyboard search input failed, using protocol URI fallback: {kb_err}")
            encoded = urllib.parse.quote(clean_q)
            return cls.launch_uri(f"spotify:search:{encoded}")

    @classmethod
    def select_and_play_track_uia(
        cls,
        query: str,
        hwnd: Optional[int] = None,
        timeout: float = 5.0,
    ) -> Tuple[bool, str]:
        """
        Scans UIA descendants for a matching play button and invokes it.
        Guarantees: Never blindly selects unrelated tracks.
        Returns: (success, target_button_name)
        """
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return False, "Spotify window not found"

        cls.focus_spotify_window(target_hwnd)
        time.sleep(0.3)

        tokens = re.findall(r'\b[a-zA-Z0-9]+\b', query.lower()) if query else []
        salient_words = [t for t in tokens if t not in SPOTIFY_NOISE_WORDS and len(t) > 1] or tokens

        target_btn = None
        target_btn_name = ""

        try:
            import comtypes
            import comtypes.client

            comtypes.CoInitialize()
            UIAutomationCore = comtypes.client.GetModule("UIAutomationCore.dll")
            CUIAutomation = comtypes.client.CreateObject(
                UIAutomationCore.CUIAutomation,
                interface=UIAutomationCore.IUIAutomation
            )
            element = CUIAutomation.ElementFromHandle(target_hwnd)
            condition = CUIAutomation.CreateTrueCondition()

            SIDEBAR_EXCLUDE = {"play liked songs", "play your library", "play your episodes", "play"}

            t0 = time.time()
            while time.time() - t0 < timeout:
                descendants = element.FindAll(UIAutomationCore.TreeScope_Descendants, condition)
                candidates = []
                for i in range(descendants.Length):
                    try:
                        el = descendants.GetElement(i)
                        name = el.CurrentName or ""
                        ct = el.CurrentLocalizedControlType or ""
                        if ct == "button" and name.lower().startswith("play "):
                            name_clean = name.lower().strip()
                            if name_clean not in SIDEBAR_EXCLUDE and not name_clean.startswith("play liked"):
                                rect = el.CurrentBoundingRectangle
                                if rect.left >= 250:
                                    candidates.append((el, name, rect))
                    except Exception:
                        continue

                if candidates:
                    # 1. Match all salient words
                    for el, name, rect in candidates:
                        if all(w in name.lower() for w in salient_words):
                            target_btn = el
                            target_btn_name = name
                            break
                    # 2. Match any salient word
                    if not target_btn:
                        for el, name, rect in candidates:
                            if any(w in name.lower() for w in salient_words):
                                target_btn = el
                                target_btn_name = name
                                break
                    if not target_btn:
                        cand_names = [n for _, n, _ in candidates[:5]]
                        logger.warning(
                            f"[SpotifyDriver] No candidate matched query '{query}'. Available: {cand_names}"
                        )
                    break
                time.sleep(0.4)
        except Exception as uia_err:
            logger.warning(f"[SpotifyDriver] UIA search candidate scan error: {uia_err}")

        if not target_btn:
            return False, f"Could not find playable search result for '{query}'"

        # Invoke Play button
        logger.info(f"[SpotifyDriver] Invoking Play button: '{target_btn_name}'")
        invoked = False
        try:
            invoke_pat = target_btn.GetCurrentPattern(UIAutomationCore.UIA_InvokePatternId)
            if invoke_pat:
                i_invoke = invoke_pat.QueryInterface(UIAutomationCore.IUIAutomationInvokePattern)
                i_invoke.Invoke()
                invoked = True
        except Exception as e:
            logger.debug(f"[SpotifyDriver] UIA InvokePattern failed: {e}")

        if not invoked:
            try:
                legacy_pat = target_btn.GetCurrentPattern(UIAutomationCore.UIA_LegacyIAccessiblePatternId)
                if legacy_pat:
                    i_legacy = legacy_pat.QueryInterface(UIAutomationCore.IUIAutomationLegacyIAccessiblePattern)
                    i_legacy.DoDefaultAction()
                    invoked = True
            except Exception as e:
                logger.debug(f"[SpotifyDriver] UIA LegacyIAccessible failed: {e}")

        if not invoked:
            try:
                import pyautogui
                pyautogui.FAILSAFE = False
                rect = target_btn.CurrentBoundingRectangle
                cx = rect.left + (rect.right - rect.left) // 2
                cy = rect.top + (rect.bottom - rect.top) // 2
                pyautogui.click(cx, cy)
                invoked = True
            except Exception as e:
                logger.debug(f"[SpotifyDriver] Click fallback failed: {e}")

        if not invoked:
            return False, f"Failed to activate play button for '{target_btn_name}'"

        return True, target_btn_name


__all__ = ["SpotifyDriver", "SPOTIFY_NOISE_WORDS"]
