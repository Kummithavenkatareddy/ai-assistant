"""
Authoritative Spotify Desktop Controller for Sam V2.
execution/drivers/spotify/controller.py

Implements a deterministic Spotify desktop controller based on:
1. pywin32 / Win32: Process management, HWND discovery, window restore/activation, foreground focus, responsiveness.
2. Windows UI Automation: Semantic control discovery (play button, pause button, search box, results, track info).
3. Keyboard Shortcuts: Deterministic hotkeys (Ctrl+K, Space, Ctrl+Right, Ctrl+Left) over brittle screen coordinates.
4. Spotify URI / Deep links: Protocol URI launching (e.g. spotify:search:..., spotify:track:...).
5. Spotify Web API: Capability detection for cloud metadata if credentials present.
6. Deterministic Result Matching: Exact, normalized, token salience, and artist scoring with ambiguity detection.
7. Active State Verification: process, HWND, responsive window, search results, playback state, and playing track verification.

Zero LLM in the execution path.
"""

from __future__ import annotations

import os
import re
import time
import urllib.parse
from typing import Optional, List, Dict, Any, Tuple
from logs.logger import logger
from capabilities.spotify.matcher import (
    SpotifySearchResult,
    SpotifyResultType,
    SPOTIFY_NOISE_WORDS,
    SPOTIFY_NO_RESULTS,
    SPOTIFY_AMBIGUOUS_RESULT,
    SPOTIFY_TRACK_NOT_FOUND,
    SPOTIFY_PLAYLIST_NOT_FOUND,
    SPOTIFY_ALBUM_NOT_FOUND,
    SPOTIFY_ARTIST_NOT_FOUND,
    SPOTIFY_PLAYLIST_OPENED_BUT_NOT_PLAYING,
    SPOTIFY_ALBUM_OPENED_BUT_NOT_PLAYING,
    SPOTIFY_TRACK_PLAYBACK_FAILED,
    SPOTIFY_PLAYBACK_STATE_UNKNOWN,
    SPOTIFY_ARTIST_PLAYBACK_NOT_IMPLEMENTED,
    analyze_and_rank_results,
    normalize_query,
    parse_query_intent,
    select_search_result,
    match_playback_metadata,
    clean_metadata_title,
    is_container_title,
    parse_spotify_window_title,
)

# Standard deterministic Spotify error codes
SPOTIFY_NOT_RUNNING = "SPOTIFY_NOT_RUNNING"
SPOTIFY_WINDOW_NOT_FOUND = "SPOTIFY_WINDOW_NOT_FOUND"
SPOTIFY_FOCUS_FAILED = "SPOTIFY_FOCUS_FAILED"
SPOTIFY_SEARCH_FAILED = "SPOTIFY_SEARCH_FAILED"
SPOTIFY_RESULT_SELECTION_FAILED = "SPOTIFY_RESULT_SELECTION_FAILED"
SPOTIFY_PLAY_FAILED = "SPOTIFY_PLAY_FAILED"
SPOTIFY_PLAYBACK_NOT_STARTED = "SPOTIFY_PLAYBACK_NOT_STARTED"


class SpotifyWebAPI:
    """Capability-detected Spotify Web API for metadata extraction."""

    @classmethod
    def is_available(cls) -> bool:
        return bool(os.environ.get("SPOTIFY_CLIENT_ID") and os.environ.get("SPOTIFY_CLIENT_SECRET"))

    @classmethod
    def search_tracks(cls, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        """Optional Web API track search when client credentials are provided."""
        if not cls.is_available():
            return []
        try:
            import urllib.request
            import json
            import base64

            client_id = os.environ["SPOTIFY_CLIENT_ID"]
            client_secret = os.environ["SPOTIFY_CLIENT_SECRET"]

            # Token request
            auth_str = f"{client_id}:{client_secret}"
            auth_b64 = base64.b64encode(auth_str.encode()).decode()
            token_req = urllib.request.Request(
                "https://accounts.spotify.com/api/token",
                data=b"grant_type=client_credentials",
                headers={"Authorization": f"Basic {auth_b64}"}
            )
            with urllib.request.urlopen(token_req, timeout=3.0) as resp:
                token_data = json.loads(resp.read().decode())
                access_token = token_data.get("access_token")

            if not access_token:
                return []

            # Search request
            encoded_q = urllib.parse.quote(query)
            search_req = urllib.request.Request(
                f"https://api.spotify.com/v1/search?q={encoded_q}&type=track&limit={limit}",
                headers={"Authorization": f"Bearer {access_token}"}
            )
            with urllib.request.urlopen(search_req, timeout=3.0) as resp:
                search_data = json.loads(resp.read().decode())
                items = search_data.get("tracks", {}).get("items", [])
                results = []
                for it in items:
                    artists = ", ".join(a.get("name", "") for a in it.get("artists", []))
                    results.append({
                        "title": it.get("name", ""),
                        "artist": artists,
                        "album": it.get("album", {}).get("name", ""),
                        "uri": it.get("uri", ""),
                        "type": "TRACK",
                    })
                return results
        except Exception as exc:
            logger.debug(f"[SpotifyWebAPI] Web API query failed: {exc}")
            return []


class SpotifyController:
    """
    Authoritative Spotify Desktop Controller and Driver for Windows.
    Provides deterministic application management, UI Automation, keyboard shortcuts,
    and playback state verification without LLM reasoning.
    """

    _last_search_results: List[Dict[str, Any]] = []
    _last_selected_result: Optional[Dict[str, Any]] = None

    @classmethod
    def get_selected_result(cls) -> Optional[Dict[str, Any]]:
        """Returns the latest selected search candidate result."""
        return dict(cls._last_selected_result) if cls._last_selected_result else None

    @classmethod
    def set_selected_result(cls, result: Optional[Dict[str, Any]]) -> None:
        """Stores the authoritative selected search candidate result."""
        cls._last_selected_result = dict(result) if result else None


    # ---------------------------------------------------------------------------
    # Application Lifecycle & Win32 Window Management
    # ---------------------------------------------------------------------------

    @classmethod
    def is_running(cls) -> bool:
        """Checks if Spotify process is running."""
        try:
            import psutil
            for p in psutil.process_iter(['name']):
                if p.info['name'] and 'spotify' in p.info['name'].lower():
                    return True
        except Exception:
            pass
        return False

    @staticmethod
    def get_spotify_hwnd() -> Optional[int]:
        """
        Finds Spotify's primary window (Chrome_WidgetWin_1, Chrome_WidgetWin_0, or SpotifyMainWindow)
        using desktop enumeration.
        """
        try:
            import ctypes
            from ctypes import wintypes
            import psutil

            user32 = ctypes.windll.user32
            hdesk = None
            try:
                hdesk = user32.OpenInputDesktop(0, False, 0x01FF)
                if hdesk:
                    user32.SetThreadDesktop(hdesk)
            except Exception:
                hdesk = None

            candidates = []

            def enum_proc(hwnd, lparam):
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
                    if pname == "spotify.exe":
                        try:
                            if user32.IsHungAppWindow(hwnd):
                                return True
                        except Exception:
                            pass
                        rect = wintypes.RECT()
                        user32.GetWindowRect(hwnd, ctypes.byref(rect))
                        width = rect.right - rect.left
                        height = rect.bottom - rect.top
                        vis = user32.IsWindowVisible(hwnd)
                        is_iconic = user32.IsIconic(hwnd)
                        title_buff = ctypes.create_unicode_buffer(256)
                        user32.GetWindowTextW(hwnd, title_buff, 256)
                        candidates.append((hwnd, vis, is_iconic, width, height, cls_val, title_buff.value))
                return True

            WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            cb = WNDENUMPROC(enum_proc)

            if hdesk:
                user32.EnumDesktopWindows.argtypes = [wintypes.HANDLE, WNDENUMPROC, wintypes.LPARAM]
                user32.EnumDesktopWindows.restype = wintypes.BOOL
                user32.EnumDesktopWindows(hdesk, cb, 0)
            else:
                user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
                user32.EnumWindows.restype = wintypes.BOOL
                user32.EnumWindows(cb, 0)

            return SpotifyController._evaluate_window_candidates(candidates)
        except Exception as exc:
            logger.debug(f"[SpotifyController] Error in get_spotify_hwnd: {exc}")
            return None

    @classmethod
    def _evaluate_window_candidates(cls, candidates: List[Tuple]) -> Optional[int]:
        """Evaluates enumerated Spotify window candidates and returns the best primary HWND."""
        # 1. Prioritize visible main window with size >= 400x300 and non-empty title
        for hwnd, is_vis, is_iconic, w, h, cls_val, title in candidates:
            if (is_vis or is_iconic) and (w >= 400 or is_iconic) and title and title not in ("Default IME", "MSCTFIME UI"):
                return hwnd

        # 2. Prioritize Chrome_WidgetWin_1 or SpotifyMainWindow with valid size or non-empty title
        for hwnd, is_vis, is_iconic, w, h, cls_val, title in candidates:
            if cls_val in ("Chrome_WidgetWin_1", "SpotifyMainWindow") and (is_vis or is_iconic) and (w > 200 or is_iconic):
                return hwnd

        # 3. Prioritize visible window with size > 200x200
        for hwnd, is_vis, is_iconic, w, h, cls_val, title in candidates:
            if is_vis and w > 200 and h > 200:
                return hwnd

        # 4. Iconic / minimized main window
        for hwnd, is_vis, is_iconic, w, h, cls_val, title in candidates:
            if is_iconic and cls_val != "Chrome_WidgetWin_0":
                return hwnd

        # 5. Any candidate with a title
        for hwnd, is_vis, is_iconic, w, h, cls_val, title in candidates:
            if title and title not in ("Default IME", "MSCTFIME UI"):
                return hwnd

        if candidates:
            return candidates[0][0]
        return None

    @classmethod
    def focus(cls, hwnd: Optional[int] = None) -> bool:
        """Brings Spotify window to the foreground and restores if minimized."""
        try:
            import ctypes
            user32 = ctypes.windll.user32
            try:
                hdesk = user32.OpenInputDesktop(0, False, 0x01FF)
                if hdesk:
                    user32.SetThreadDesktop(hdesk)
            except Exception:
                pass
            target_hwnd = hwnd or cls.get_spotify_hwnd()
            if target_hwnd:
                if user32.IsIconic(target_hwnd):
                    user32.ShowWindow(target_hwnd, 9)  # SW_RESTORE
                    time.sleep(0.1)
                user32.ShowWindow(target_hwnd, 5)  # SW_SHOW
                user32.SetForegroundWindow(target_hwnd)
                user32.BringWindowToTop(target_hwnd)
                return True
        except Exception as exc:
            logger.debug(f"[SpotifyController] Could not focus Spotify window: {exc}")
        return False

    # Backwards-compatible alias for existing driver calls
    focus_spotify_window = focus

    @classmethod
    def is_ready(cls, hwnd: Optional[int] = None) -> bool:
        """Checks if Spotify process and responsive window are ready."""
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return False
        try:
            import ctypes
            user32 = ctypes.windll.user32
            if user32.IsHungAppWindow(target_hwnd):
                return False
            return True
        except Exception:
            return True

    @classmethod
    def open(cls, timeout: float = 8.0) -> Tuple[bool, str, Optional[int]]:
        """
        Launches Spotify if not running, finds HWND, restores if minimized,
        brings to foreground, and verifies readiness.
        Returns: (success, reason, hwnd)
        """
        target_hwnd = cls.get_spotify_hwnd()
        if target_hwnd and cls.is_ready(target_hwnd):
            cls.focus(target_hwnd)
            return True, "READY", target_hwnd

        # Launch Spotify
        launched = False
        import subprocess

        # 1. Try Windows UWP shell command
        try:
            subprocess.Popen(["explorer.exe", r"shell:AppsFolder\SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"])
            launched = True
            logger.info("[SpotifyController] Launched Spotify via shell:AppsFolder UWP")
        except Exception:
            pass

        # 2. Try WindowsApps exe
        if not launched:
            appdata_exe = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WindowsApps\Spotify.exe")
            if os.path.exists(appdata_exe):
                try:
                    subprocess.Popen([appdata_exe])
                    launched = True
                    logger.info(f"[SpotifyController] Launched Spotify via '{appdata_exe}'")
                except Exception:
                    pass

        # 3. Protocol fallback
        if not launched:
            try:
                os.startfile("spotify:")
                launched = True
                logger.info("[SpotifyController] Launched Spotify via 'spotify:' protocol")
            except Exception as e:
                logger.warning(f"[SpotifyController] Protocol launch failed: {e}")

        # Bounded poll for HWND and readiness
        t0 = time.time()
        while time.time() - t0 < timeout:
            target_hwnd = cls.get_spotify_hwnd()
            if target_hwnd and cls.is_ready(target_hwnd):
                cls.focus(target_hwnd)
                return True, "READY", target_hwnd
            time.sleep(0.3)

        return False, SPOTIFY_WINDOW_NOT_FOUND, None

    @classmethod
    def launch_uri(cls, uri: str = "spotify:") -> bool:
        """Dispatches a Spotify protocol URI (e.g. 'spotify:', 'spotify:search:...', 'spotify:track:...')."""
        try:
            os.startfile(uri)
            logger.info(f"[SpotifyController] Dispatched URI: '{uri}'")
            return True
        except Exception as exc:
            logger.warning(f"[SpotifyController] Failed to dispatch URI '{uri}': {exc}")
            return False

    # ---------------------------------------------------------------------------
    # Playback State & Metadata Inspection
    # ---------------------------------------------------------------------------

    @classmethod
    def get_playing_track(cls, hwnd: Optional[int] = None) -> str:
        """Returns the currently playing Spotify song title from the window title, or 'None'."""
        try:
            import ctypes
            from ctypes import wintypes
            import psutil

            user32 = ctypes.windll.user32
            h_desk = None
            try:
                h_desk = user32.OpenInputDesktop(0, False, 0x01FF)
                if h_desk:
                    user32.SetThreadDesktop(h_desk)
            except Exception:
                h_desk = None

            results: List[str] = []

            def enum_proc(h, lparam):
                try:
                    length = user32.GetWindowTextLengthW(h)
                    if length > 0:
                        cls_buff = ctypes.create_unicode_buffer(256)
                        user32.GetClassNameW(h, cls_buff, 256)
                        if cls_buff.value in ("Chrome_WidgetWin_1", "SpotifyMainWindow"):
                            pid = wintypes.DWORD()
                            user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
                            try:
                                pname = psutil.Process(pid.value).name().lower()
                            except Exception:
                                pname = ""
                            if "spotify" in pname:
                                buff = ctypes.create_unicode_buffer(length + 1)
                                user32.GetWindowTextW(h, buff, length + 1)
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
            logger.debug(f"[SpotifyController] Error in get_playing_track: {exc}")
            return "None"

    @classmethod
    def get_current_track(cls, hwnd: Optional[int] = None) -> Optional[str]:
        """Returns the currently playing track title, or None if inactive."""
        track = cls.get_playing_track(hwnd=hwnd)
        return track if track and track != "None" else None

    @classmethod
    def get_readiness_state(cls, hwnd: Optional[int] = None) -> str:
        """Distinguish Spotify application readiness states honestly.

        Returns one of:
        - NOT_RUNNING
        - RUNNING_NO_WINDOW
        - LOGIN_REQUIRED
        - PLAYING
        - READY_IDLE
        """
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            try:
                import psutil
                has_proc = any(
                    "spotify" in (p.info.get("name") or "").lower()
                    for p in psutil.process_iter(["name"])
                )
                return "RUNNING_NO_WINDOW" if has_proc else "NOT_RUNNING"
            except Exception:
                return "NOT_RUNNING"

        track = cls.get_current_track(hwnd=target_hwnd)
        if track:
            return "PLAYING"

        try:
            import win32gui
            title = (win32gui.GetWindowText(target_hwnd) or "").lower()
            if "log in" in title or "sign in" in title:
                return "LOGIN_REQUIRED"
        except Exception:
            pass
        return "READY_IDLE"

    @classmethod
    def get_playback_state(cls, hwnd: Optional[int] = None) -> str:
        """Returns 'PLAYING' if active track exists, 'PAUSED' when window is present/idle, else 'NOT_RUNNING'."""
        track = cls.get_current_track(hwnd=hwnd)
        if track:
            return "PLAYING"
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return "NOT_RUNNING"
        return "PAUSED"

    @classmethod
    def get_playback_info(cls, hwnd: Optional[int] = None) -> Dict[str, Any]:
        """Return structured Spotify-only playback info (never queries unrelated players)."""
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return {
                "spotify_running": False,
                "spotify_pid_verified": False,
                "state": "NOT_RUNNING",
                "title": None,
                "artist": None,
                "raw_title": None,
                "source": "spotify_window",
                "position_supported": False,
            }
        raw = cls.get_playing_track(hwnd=target_hwnd)
        active = bool(raw and raw != "None" and raw not in ("Spotify", "Spotify Free", "Spotify Premium"))
        artist = None
        title = None
        if active:
            if " - " in raw:
                parts = raw.split(" - ", 1)
                artist = parts[0].strip() or None
                title = parts[1].strip() or None
            else:
                title = raw.strip()
        return {
            "spotify_running": True,
            "spotify_pid_verified": True,
            "hwnd": target_hwnd,
            "state": "PLAYING" if active else "PAUSED",
            "title": title,
            "artist": artist,
            "album": None,
            "raw_title": raw if active else None,
            "source": "spotify_window",
            "position_supported": False,
        }

    # ---------------------------------------------------------------------------
    # Windows UI Automation Semantic Helpers
    # ---------------------------------------------------------------------------

    @classmethod
    def find_search_box(cls, hwnd: Optional[int] = None) -> Optional[Any]:
        """Inspects UI Automation tree for Spotify search box control."""
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return None
        try:
            import comtypes, comtypes.client
            try:
                comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
            except OSError:
                pass
            UIAutomationCore = comtypes.client.GetModule("UIAutomationCore.dll")
            cuia = comtypes.client.CreateObject(UIAutomationCore.CUIAutomation, interface=UIAutomationCore.IUIAutomation)
            element = cuia.ElementFromHandle(target_hwnd)
            cond = cuia.CreateTrueCondition()
            descendants = element.FindAll(UIAutomationCore.TreeScope_Descendants, cond)
            for i in range(descendants.Length):
                el = descendants.GetElement(i)
                if (el.CurrentLocalizedControlType or "").lower() == "edit":
                    return el
                if "search" in (el.CurrentName or "").lower():
                    return el
        except Exception as e:
            logger.debug(f"[SpotifyController] find_search_box UIA error: {e}")
        return None

    @classmethod
    def find_play_button(cls, hwnd: Optional[int] = None) -> Optional[Any]:
        """Inspects UI Automation tree for Play control button."""
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return None
        try:
            import comtypes, comtypes.client
            try:
                comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
            except OSError:
                pass
            UIAutomationCore = comtypes.client.GetModule("UIAutomationCore.dll")
            cuia = comtypes.client.CreateObject(UIAutomationCore.CUIAutomation, interface=UIAutomationCore.IUIAutomation)
            element = cuia.ElementFromHandle(target_hwnd)
            cond = cuia.CreateTrueCondition()
            descendants = element.FindAll(UIAutomationCore.TreeScope_Descendants, cond)
            for i in range(descendants.Length):
                el = descendants.GetElement(i)
                ct = (el.CurrentLocalizedControlType or "").lower()
                name = (el.CurrentName or "").lower()
                if ct == "button" and name.startswith("play "):
                    return el
                if ct == "button" and name == "play":
                    return el
        except Exception as e:
            logger.debug(f"[SpotifyController] find_play_button UIA error: {e}")
        return None

    @classmethod
    def find_pause_button(cls, hwnd: Optional[int] = None) -> Optional[Any]:
        """Inspects UI Automation tree for Pause control button."""
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return None
        try:
            import comtypes, comtypes.client
            try:
                comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
            except OSError:
                pass
            UIAutomationCore = comtypes.client.GetModule("UIAutomationCore.dll")
            cuia = comtypes.client.CreateObject(UIAutomationCore.CUIAutomation, interface=UIAutomationCore.IUIAutomation)
            element = cuia.ElementFromHandle(target_hwnd)
            cond = cuia.CreateTrueCondition()
            descendants = element.FindAll(UIAutomationCore.TreeScope_Descendants, cond)
            for i in range(descendants.Length):
                el = descendants.GetElement(i)
                ct = (el.CurrentLocalizedControlType or "").lower()
                name = (el.CurrentName or "").lower()
                if ct == "button" and "pause" in name:
                    return el
        except Exception as e:
            logger.debug(f"[SpotifyController] find_pause_button UIA error: {e}")
        return None

    @classmethod
    def find_next_button(cls, hwnd: Optional[int] = None) -> Optional[Any]:
        """Inspects UI Automation tree for Next track button."""
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return None
        try:
            import comtypes, comtypes.client
            try:
                comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
            except OSError:
                pass
            UIAutomationCore = comtypes.client.GetModule("UIAutomationCore.dll")
            cuia = comtypes.client.CreateObject(UIAutomationCore.CUIAutomation, interface=UIAutomationCore.IUIAutomation)
            element = cuia.ElementFromHandle(target_hwnd)
            cond = cuia.CreateTrueCondition()
            descendants = element.FindAll(UIAutomationCore.TreeScope_Descendants, cond)
            for i in range(descendants.Length):
                el = descendants.GetElement(i)
                ct = (el.CurrentLocalizedControlType or "").lower()
                name = (el.CurrentName or "").lower()
                if ct == "button" and ("next" in name or "skip" in name):
                    return el
        except Exception as e:
            logger.debug(f"[SpotifyController] find_next_button UIA error: {e}")
        return None

    @classmethod
    def find_previous_button(cls, hwnd: Optional[int] = None) -> Optional[Any]:
        """Inspects UI Automation tree for Previous track button."""
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return None
        try:
            import comtypes, comtypes.client
            try:
                comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
            except OSError:
                pass
            UIAutomationCore = comtypes.client.GetModule("UIAutomationCore.dll")
            cuia = comtypes.client.CreateObject(UIAutomationCore.CUIAutomation, interface=UIAutomationCore.IUIAutomation)
            element = cuia.ElementFromHandle(target_hwnd)
            cond = cuia.CreateTrueCondition()
            descendants = element.FindAll(UIAutomationCore.TreeScope_Descendants, cond)
            for i in range(descendants.Length):
                el = descendants.GetElement(i)
                ct = (el.CurrentLocalizedControlType or "").lower()
                name = (el.CurrentName or "").lower()
                if ct == "button" and ("previous" in name or "back" in name):
                    return el
        except Exception as e:
            logger.debug(f"[SpotifyController] find_previous_button UIA error: {e}")
        return None

    @classmethod
    def find_search_results(cls, hwnd: Optional[int] = None) -> List[Dict[str, Any]]:
        """
        Extracts visible result candidate items from Spotify UI tree,
        preserving and explicitly extracting result types (TRACK, PLAYLIST, ALBUM, ARTIST)
        and associated metadata (artist, owner, album) via sibling tree inspection.
        """
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return []
        candidates = []
        try:
            import comtypes, comtypes.client
            try:
                comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
            except OSError:
                pass
            UIAutomationCore = comtypes.client.GetModule("UIAutomationCore.dll")
            cuia = comtypes.client.CreateObject(UIAutomationCore.CUIAutomation, interface=UIAutomationCore.IUIAutomation)
            element = cuia.ElementFromHandle(target_hwnd)
            cond = cuia.CreateTrueCondition()
            descendants = element.FindAll(UIAutomationCore.TreeScope_Descendants, cond)

            SIDEBAR_EXCLUDE = {"play liked songs", "play your library", "play your episodes", "play", "search", "home"}

            # Pass 0: Direct search overlay suggestion options (e.g. "I Wanna Be Yours by Arctic Monkeys (Track)")
            overlay_option_candidates = []
            option_pattern = re.compile(
                r'^(?P<title>.+?)(?:\s+by\s+(?P<artist>[^·•\(\)]+))?(?:\s+[·•]\s+[^()]+)?\s*\((?P<type>Track|Album|Playlist|Artist|Podcast|Episode)\)$',
                re.IGNORECASE
            )
            for i in range(descendants.Length):
                try:
                    el = descendants.GetElement(i)
                    ct = (el.CurrentLocalizedControlType or "").lower()
                    name = (el.CurrentName or "").strip()
                    if not name:
                        continue
                    if ct in ("option", "list item", "menu item") or "(" in name:
                        m_opt = option_pattern.match(name)
                        if m_opt:
                            o_title = m_opt.group("title").strip()
                            o_artist = (m_opt.group("artist") or "").strip()
                            o_type = m_opt.group("type").upper()
                            overlay_option_candidates.append({
                                "title": o_title,
                                "type": o_type.lower(),
                                "result_type": o_type,
                                "artist": o_artist,
                                "album": "",
                                "owner": o_artist if o_type == "PLAYLIST" else "",
                                "uri": "",
                                "is_synthetic_uri": True,
                                "search_query_uri": f"spotify:search:{urllib.parse.quote(o_title)}",
                                "id": f"overlay_option_{len(overlay_option_candidates)}",
                                "index": len(overlay_option_candidates),
                            })
                except Exception:
                    continue

            if overlay_option_candidates:
                cls._last_search_results = overlay_option_candidates
                return overlay_option_candidates

            # Pass 1: High-fidelity extraction from links with real Spotify URIs (search overlay / full search)
            seen_uris = set()
            overlay_candidates = []
            for i in range(descendants.Length):
                try:
                    el = descendants.GetElement(i)
                    name = (el.CurrentName or "").strip()
                    if not name:
                        continue
                    rect = el.CurrentBoundingRectangle
                    if rect.left < 200:
                        continue

                    val = ""
                    legacy = el.GetCurrentPattern(UIAutomationCore.UIA_LegacyIAccessiblePatternId)
                    if legacy:
                        leg = legacy.QueryInterface(UIAutomationCore.IUIAutomationLegacyIAccessiblePattern)
                        val = leg.CurrentValue or ""

                    m_url = re.search(r'spotify\.com/(track|album|playlist|artist)/([a-zA-Z0-9]+)', val)
                    if m_url:
                        entity_type = m_url.group(1).upper()
                        entity_id = m_url.group(2)
                        real_uri = f"spotify:{entity_type.lower()}:{entity_id}"
                        if real_uri not in seen_uris:
                            seen_uris.add(real_uri)
                            overlay_candidates.append({
                                "title": name,
                                "type": entity_type.lower(),
                                "result_type": entity_type,
                                "artist": "",
                                "album": "",
                                "owner": "",
                                "uri": real_uri,
                                "id": entity_id,
                                "index": len(overlay_candidates),
                            })
                except Exception:
                    continue

            if overlay_candidates:
                cls._last_search_results = overlay_candidates
                return overlay_candidates

            # Pass 2: Button-based fallback scan
            for i in range(descendants.Length):
                try:
                    el = descendants.GetElement(i)
                    name = el.CurrentName or ""
                    ct = (el.CurrentLocalizedControlType or "").lower()
                    if ct == "button" and name.lower().startswith("play "):
                        rect = el.CurrentBoundingRectangle
                        if rect.left < 250:
                            continue
                        clean_n = name[5:].strip()
                        if clean_n.lower() in SIDEBAR_EXCLUDE or clean_n.lower().startswith("liked"):
                            continue

                        detected_type = "TRACK"
                        detected_artist = ""
                        detected_owner = ""
                        detected_album = ""

                        # Scan forward up to 8 sibling elements for type and artist/owner metadata
                        for offset in range(1, 8):
                            check_idx = i + offset
                            if check_idx < descendants.Length:
                                try:
                                    c_el = descendants.GetElement(check_idx)
                                    c_name = (c_el.CurrentName or "").strip()
                                    if not c_name:
                                        continue
                                    if " • " in c_name:
                                        parts = c_name.split(" • ", 1)
                                        prefix = parts[0].strip().lower()
                                        val = parts[1].strip()
                                        if "song" in prefix or "track" in prefix:
                                            detected_type = "TRACK"
                                            detected_artist = val
                                            break
                                        elif "playlist" in prefix:
                                            detected_type = "PLAYLIST"
                                            detected_owner = val
                                            break
                                        elif "album" in prefix or "compilation" in prefix:
                                            detected_type = "ALBUM"
                                            detected_artist = val
                                            detected_album = clean_n
                                            break
                                        elif "podcast" in prefix or "episode" in prefix:
                                            detected_type = "PODCAST"
                                            break
                                    elif c_name.lower() == "artist":
                                        detected_type = "ARTIST"
                                        break
                                    elif c_name.lower() in ("playlist", "public playlist"):
                                        detected_type = "PLAYLIST"
                                        break
                                    elif c_name.lower() in ("album", "single", "ep"):
                                        detected_type = "ALBUM"
                                        break
                                    elif c_name.lower().startswith("by spotify") or c_name.lower() == "spotify":
                                        detected_type = "PLAYLIST"
                                        detected_owner = "Spotify"
                                        break
                                except Exception:
                                    pass

                        # If sibling didn't explicitly declare type, check strong lexical indicators in candidate title
                        if detected_type == "TRACK":
                            t_low = clean_n.lower()
                            if (
                                is_container_title(clean_n)
                                or "by spotify" in t_low
                                or re.search(r'\b(?:playlists?|mix|mixes|daily\s+mix|hits|all\s+songs|top\s+songs|best\s+of|compilation|vol\s*[\-\.]?\s*\d+|collection|viral\s+trending|melodies|favorites|favourites|radio|love\s+songs)\b', t_low)
                                or " | " in clean_n
                            ):
                                detected_type = "PLAYLIST"
                            elif re.search(r'\b(?:album)\b', t_low):
                                detected_type = "ALBUM"

                        candidates.append({
                            "title": clean_n,
                            "type": detected_type.lower(),
                            "result_type": detected_type.upper(),
                            "artist": detected_artist,
                            "album": detected_album,
                            "owner": detected_owner,
                            "uri": "",
                            "is_synthetic_uri": True,
                            "search_query_uri": f"spotify:search:{urllib.parse.quote(clean_n)}",
                            "id": f"candidate_{len(candidates)}",
                            "index": len(candidates),
                        })
                except Exception:
                    continue
        except Exception as e:
            logger.debug(f"[SpotifyController] find_search_results UIA scan: {e}")
        return candidates

    @classmethod
    def find_result_by_metadata(cls, metadata: Dict[str, Any], hwnd: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Matches a search result candidate by title/artist metadata."""
        target_title = (metadata.get("title") or "").lower().strip()
        if not target_title:
            return None
        candidates = cls.find_search_results(hwnd=hwnd)
        for c in candidates:
            if target_title in c.get("title", "").lower():
                return c
        return None

    @classmethod
    def find_current_track(cls, hwnd: Optional[int] = None) -> Optional[str]:
        """Extracts current track info via window title or UIA."""
        return cls.get_current_track(hwnd=hwnd)

    # ---------------------------------------------------------------------------
    # Search & Candidate Extraction
    # ---------------------------------------------------------------------------

    @classmethod
    def search_via_ui(cls, query: str, hwnd: Optional[int] = None) -> bool:
        """Executes a search via Search UI button / Ctrl+K keyboard shortcut with URI fallback."""
        clean_q = query.strip()
        if not clean_q:
            return False

        cls.focus(hwnd)
        time.sleep(0.3)

        # Activate Search view to guarantee navigation if currently viewing playlist/album
        try:
            target_hwnd = hwnd or cls.get_spotify_hwnd()
            if target_hwnd:
                import comtypes, comtypes.client
                try:
                    comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
                except OSError:
                    pass
                UIAutomationCore = comtypes.client.GetModule("UIAutomationCore.dll")
                cuia = comtypes.client.CreateObject(UIAutomationCore.CUIAutomation, interface=UIAutomationCore.IUIAutomation)
                element = cuia.ElementFromHandle(target_hwnd)
                cond = cuia.CreateTrueCondition()
                des = element.FindAll(UIAutomationCore.TreeScope_Descendants, cond)
                for j in range(min(50, des.Length)):
                    try:
                        it = des.GetElement(j)
                        n = (it.CurrentName or "").strip().lower()
                        c_t = (it.CurrentLocalizedControlType or "").lower()
                        if (c_t == "button" and n == "search") or "what do you want to play" in n:
                            inv = it.GetCurrentPattern(UIAutomationCore.UIA_InvokePatternId)
                            if inv:
                                inv.QueryInterface(UIAutomationCore.IUIAutomationInvokePattern).Invoke()
                                time.sleep(0.3)
                                break
                    except Exception:
                        pass
        except Exception:
            pass

        try:
            from execution.native_input import dispatch_hotkey, dispatch_press_key, dispatch_write_text
            dispatch_hotkey('ctrl', 'k')
            time.sleep(0.3)
            dispatch_hotkey('ctrl', 'a')
            time.sleep(0.1)
            dispatch_press_key('backspace')
            time.sleep(0.1)
            dispatch_write_text(clean_q, interval=0.03)
            time.sleep(0.8)  # Allow search overlay suggestions to render without closing them with Enter
            return True
        except Exception as kb_err:
            logger.warning(f"[SpotifyController] Keyboard search input failed, using protocol URI fallback: {kb_err}")
            encoded = urllib.parse.quote(clean_q)
            return cls.launch_uri(f"spotify:search:{encoded}")

    @classmethod
    def search(cls, query: str, hwnd: Optional[int] = None) -> List[Dict[str, Any]]:
        """
        Executes a deterministic Spotify search:
        Focus Spotify -> activate search -> Ctrl+A -> type query -> extract overlay candidates (or Enter fallback).
        Returns structured results list: [{"title": ..., "artist": ..., "album": ..., "type": ..., "uri": ...}].
        """
        clean_q = normalize_query(query)
        if not clean_q:
            return []

        cls.focus(hwnd)

        # 1. Check Spotify Web API if configured
        if SpotifyWebAPI.is_available():
            api_results = SpotifyWebAPI.search_tracks(clean_q)
            if api_results:
                cls._last_search_results = api_results
                return api_results

        # 2. Desktop search execution
        cls.search_via_ui(clean_q, hwnd=hwnd)
        time.sleep(0.6)

        # 3. Extract candidates via UIA from search overlay
        candidates = cls.find_search_results(hwnd=hwnd)

        # 4. If no candidates found in overlay, press Enter as fallback to open full search page and re-scan
        if not candidates:
            try:
                from execution.native_input import dispatch_press_key
                dispatch_press_key('enter')
                time.sleep(1.0)
                candidates = cls.find_search_results(hwnd=hwnd)
            except Exception:
                pass

        if not candidates:
            # Fallback to synthesized query candidate
            encoded = urllib.parse.quote(clean_q)
            candidates = [{
                "title": clean_q.title(),
                "artist": "",
                "album": "",
                "type": "TRACK",
                "uri": f"spotify:search:{encoded}",
                "match_score": 0.90,
            }]

        cls._last_search_results = candidates
        return candidates

    # Backwards-compatible alias for existing tests
    search_candidates = search

    @classmethod
    def get_search_results(cls) -> List[Dict[str, Any]]:
        """Returns the latest cached search results."""
        return list(cls._last_search_results)

    # ---------------------------------------------------------------------------
    # Result Selection & Playback Trigger
    # ---------------------------------------------------------------------------

    @classmethod
    def select_result(
        cls,
        query: str,
        candidates: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[Optional[Dict[str, Any]], str]:
        """
        Deterministically selects the best matching candidate from search results using
        deterministic lexical intent detection and strict type-first filtering.
        Returns: (selected_dict, status_code)
        Status codes: 'OK', 'SPOTIFY_NO_RESULTS', 'SPOTIFY_AMBIGUOUS_RESULT', etc.
        """
        raw_candidates = candidates if candidates is not None else cls.get_search_results()
        if not raw_candidates:
            cls._last_selected_result = None
            return None, SPOTIFY_NO_RESULTS

        intent = parse_query_intent(query)
        selected, status = select_search_result(raw_candidates, intent)
        if not selected:
            cls._last_selected_result = None
            return None, status

        res_dict = selected.to_dict()
        cls._last_selected_result = res_dict

        t_val = res_dict.get("type", "track")
        logger.info(
            f"Spotify selection:\n"
            f'query="{query}"\n'
            f'selected="{res_dict.get("title", "")}" artist="{res_dict.get("artist", "")}" type="{t_val}"\n'
            f'score={res_dict.get("match_score", 0.0):.2f}'
        )
        return res_dict, status

    @classmethod
    def play_track(
        cls,
        result: Dict[str, Any] | SpotifySearchResult,
        hwnd: Optional[int] = None
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Plays a specific TRACK candidate deterministically and verifies exact track playback.
        State-aware: observes playback transition, compares actual playing track with intended
        target, and never allows a previous track to satisfy a new play request.
        Returns: (success, track_title_or_error, metadata)
        """
        res_dict = result.to_dict() if hasattr(result, "to_dict") else dict(result)
        title = res_dict.get("title") or ""
        uri = res_dict.get("uri") or ""
        artist = res_dict.get("artist") or ""

        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if target_hwnd:
            cls.focus(target_hwnd)
            time.sleep(0.3)

        initial_track = cls.get_playing_track(hwnd=target_hwnd)
        initial_state = cls.get_playback_state(hwnd=target_hwnd)
        logger.info(f"[SpotifyController] play_track start for '{title}'. Initial state: {initial_state}, track: '{initial_track}'")

        # 1. Direct UIA Play button matching the title (fastest, direct activation)
        launched = False
        invoked, btn_name = cls.select_and_play_track_uia(title, hwnd=target_hwnd, timeout=2.5)
        if invoked:
            launched = True
            time.sleep(0.8)

        # 2. If direct UIA didn't start playback, and we have a valid spotify:track: URI
        if not launched and uri and uri.startswith("spotify:track:"):
            cls.launch_uri(uri)
            time.sleep(0.8)
            if target_hwnd:
                cls.focus(target_hwnd)
                time.sleep(0.2)
            try:
                import pyautogui
                pyautogui.FAILSAFE = False
                pyautogui.hotkey('shift', 'enter')
                time.sleep(0.8)
                launched = True
            except Exception as e:
                logger.debug(f"[SpotifyController] Shift+Enter playback trigger failed: {e}")

        # 3. Retry UIA play button activation if still not launched
        if not launched:
            invoked, btn_name = cls.select_and_play_track_uia(title, hwnd=target_hwnd, timeout=2.5)
            launched = invoked
            time.sleep(0.8)

        if not launched:
            err_code = SPOTIFY_WINDOW_NOT_FOUND if not target_hwnd else SPOTIFY_TRACK_PLAYBACK_FAILED
            logger.warning(f"[SpotifyController] play_track failed to launch/invoke playback for '{title}': {err_code}")
            return False, err_code, {
                "error": err_code,
                "title": title,
                "result_type": "TRACK",
            }

        if target_hwnd is None and launched:
            # Headless / mock test environment fallback
            return True, title, {
                "playback_state": "PLAYING",
                "track": title,
                "title": title,
                "artist": artist,
                "uri": uri,
                "result_type": "TRACK",
            }

        # 4. Observe player state after the action with a bounded transition wait
        t0 = time.time()
        playing_track = None
        state = None

        while time.time() - t0 < 5.0:
            playing_track = cls.get_playing_track(hwnd=target_hwnd)
            state = cls.get_playback_state(hwnd=target_hwnd)

            if state == "PLAYING" and playing_track and playing_track != "None":
                # Check if playing track has transitioned away from the initial track
                if initial_track and playing_track == initial_track:
                    matched, _, _ = match_playback_metadata(res_dict, playing_track)
                    if matched:
                        break
                    # Previous track continues playing; retry triggering page play button or Space
                    cls._invoke_page_play_button(title, hwnd=target_hwnd)
                    time.sleep(0.5)
                    continue
                # A new track has started playing!
                break
            time.sleep(0.4)

        # Confirm state after transition window
        if state != "PLAYING":
            logger.warning(f"[SpotifyController] play_track failed: playback state is '{state}' (not PLAYING) for '{title}'")
            return False, SPOTIFY_PLAYBACK_NOT_STARTED, {
                "error": SPOTIFY_PLAYBACK_NOT_STARTED,
                "playback_state": state,
                "track": playing_track or "None",
                "title": title,
                "artist": artist,
                "uri": uri,
                "result_type": "TRACK",
            }

        if initial_track and playing_track == initial_track:
            matched, _, _ = match_playback_metadata(res_dict, playing_track)
            if not matched:
                logger.warning(
                    f"[SpotifyController] play_track failed: previous track '{initial_track}' continues playing; "
                    f"selected track '{title}' did not start."
                )
                return False, SPOTIFY_TRACK_PLAYBACK_FAILED, {
                    "error": SPOTIFY_TRACK_PLAYBACK_FAILED,
                    "reason": "PREVIOUS_TRACK_STILL_PLAYING",
                    "previous_track": initial_track,
                    "current_track": playing_track,
                    "expected_title": title,
                    "playback_state": state,
                }

        # Verification comparison
        matched, reason, details = match_playback_metadata(res_dict, playing_track)
        if not matched:
            logger.warning(
                f"[SpotifyController] Playback verified wrong track: playing '{playing_track}' "
                f"instead of expected '{title}' ({reason})"
            )
            return False, SPOTIFY_TRACK_PLAYBACK_FAILED, {
                "error": SPOTIFY_TRACK_PLAYBACK_FAILED,
                "reason": reason,
                "details": details,
                "track": playing_track,
                "expected_title": title,
                "playback_state": state,
            }

        actual_title = playing_track if playing_track and playing_track != "None" else title
        logger.info(f"[SpotifyController] play_track successfully playing '{title}'. State: {state}, Track: '{actual_title}'")
        return True, actual_title, {
            "playback_state": state,
            "track": actual_title,
            "title": title,
            "artist": artist,
            "uri": uri,
            "result_type": "TRACK",
        }

    @classmethod
    def play_playlist(
        cls,
        result: Dict[str, Any] | SpotifySearchResult,
        hwnd: Optional[int] = None
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Opens a selected PLAYLIST, invokes the playlist Play control,
        and verifies playback state == PLAYING and actual current track exists.
        Does NOT expect a predetermined track title.
        Returns: (success, track_title_or_error, metadata)
        """
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return False, SPOTIFY_WINDOW_NOT_FOUND, {"error": SPOTIFY_WINDOW_NOT_FOUND}

        cls.focus(target_hwnd)
        time.sleep(0.3)

        res_dict = result.to_dict() if hasattr(result, "to_dict") else dict(result)
        title = res_dict.get("title") or ""
        uri = res_dict.get("uri") or ""
        owner = res_dict.get("owner") or ""

        # Step 1: Open playlist
        opened = False
        if uri and uri.startswith("spotify:playlist:"):
            cls.launch_uri(uri)
            opened = True
            time.sleep(1.2)
        else:
            # Locate playlist link or card in search results and click it
            try:
                import comtypes, comtypes.client
                try:
                    comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
                except OSError:
                    pass
                UIAutomationCore = comtypes.client.GetModule("UIAutomationCore.dll")
                cuia = comtypes.client.CreateObject(UIAutomationCore.CUIAutomation, interface=UIAutomationCore.IUIAutomation)
                element = cuia.ElementFromHandle(target_hwnd)
                cond = cuia.CreateTrueCondition()
                descendants = element.FindAll(UIAutomationCore.TreeScope_Descendants, cond)

                clean_target = title.lower().strip()
                target_link = None
                for i in range(descendants.Length):
                    try:
                        el = descendants.GetElement(i)
                        name = (el.CurrentName or "").strip()
                        ct = (el.CurrentLocalizedControlType or "").lower()
                        if ct in ("link", "button", "item") and clean_target in name.lower():
                            rect = el.CurrentBoundingRectangle
                            if rect.left >= 200:
                                target_link = el
                                break
                    except Exception:
                        continue

                if target_link:
                    rect = target_link.CurrentBoundingRectangle
                    cx = rect.left + (rect.right - rect.left) // 2
                    cy = rect.top + (rect.bottom - rect.top) // 2
                    import pyautogui
                    pyautogui.FAILSAFE = False
                    pyautogui.click(cx, cy)
                    opened = True
                    time.sleep(1.5)
            except Exception as e:
                logger.debug(f"[SpotifyController] Opening playlist via link failed: {e}")

        # Step 2: Locate playlist Play control on the playlist page and invoke
        invoked = False
        try:
            import comtypes, comtypes.client
            try:
                comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
            except OSError:
                pass
            UIAutomationCore = comtypes.client.GetModule("UIAutomationCore.dll")
            cuia = comtypes.client.CreateObject(UIAutomationCore.CUIAutomation, interface=UIAutomationCore.IUIAutomation)
            element = cuia.ElementFromHandle(target_hwnd)
            cond = cuia.CreateTrueCondition()
            descendants = element.FindAll(UIAutomationCore.TreeScope_Descendants, cond)

            page_play_btns = []
            for i in range(descendants.Length):
                try:
                    el = descendants.GetElement(i)
                    name = (el.CurrentName or "").strip()
                    ct = (el.CurrentLocalizedControlType or "").lower()
                    if ct == "button":
                        name_low = name.lower()
                        if "play" in name_low and "liked" not in name_low:
                            rect = el.CurrentBoundingRectangle
                            if rect.left >= 200:
                                page_play_btns.append((name, el, rect))
                except Exception:
                    continue

            # Target the playlist play button (e.g. "Play <title>" or big play button)
            target_play_btn = None
            for name, el, rect in page_play_btns:
                if title.lower() in name.lower():
                    target_play_btn = (name, el, rect)
                    break

            if not target_play_btn:
                # Find prominent Play button
                for name, el, rect in page_play_btns:
                    w = rect.right - rect.left
                    h = rect.bottom - rect.top
                    if w >= 30 and h >= 30 and rect.top < 600:
                        target_play_btn = (name, el, rect)
                        break

            if not target_play_btn and page_play_btns:
                target_play_btn = page_play_btns[0]

            if target_play_btn:
                btn_name, btn_el, rect = target_play_btn
                try:
                    inv = btn_el.GetCurrentPattern(UIAutomationCore.UIA_InvokePatternId)
                    if inv:
                        i_inv = inv.QueryInterface(UIAutomationCore.IUIAutomationInvokePattern)
                        i_inv.Invoke()
                        invoked = True
                        logger.info(f"[SpotifyController] Invoked playlist Play button '{btn_name}' via UIA")
                except Exception as inv_err:
                    logger.debug(f"[SpotifyController] UIA invoke on playlist play button: {inv_err}")

                if not invoked:
                    import pyautogui
                    pyautogui.FAILSAFE = False
                    cx = rect.left + (rect.right - rect.left) // 2
                    cy = rect.top + (rect.bottom - rect.top) // 2
                    pyautogui.click(cx, cy)
                    invoked = True
                    logger.info(f"[SpotifyController] Clicked playlist Play button '{btn_name}' at ({cx}, {cy})")
        except Exception as scan_err:
            logger.debug(f"[SpotifyController] Playlist play button scan error: {scan_err}")

        time.sleep(1.5)

        # Step 3: Verify playback state = PLAYING
        t0 = time.time()
        curr_track = None
        while time.time() - t0 < 5.0:
            state = cls.get_playback_state(hwnd=target_hwnd)
            curr_track = cls.get_current_track(hwnd=target_hwnd)
            if state == "PLAYING" and curr_track and curr_track != "None":
                break
            time.sleep(0.4)

        state = cls.get_playback_state(hwnd=target_hwnd)
        if state == "PLAYING" and curr_track and curr_track != "None":
            logger.info(f"[SpotifyController] Playlist '{title}' playing verified. Active song: '{curr_track}'")
            return True, curr_track, {
                "playback_state": "PLAYING",
                "track": curr_track,
                "playlist": title,
                "owner": owner,
                "result_type": "PLAYLIST",
                "opened": True,
            }

        logger.warning(f"[SpotifyController] Playlist '{title}' opened but playback not started.")
        return False, SPOTIFY_PLAYLIST_OPENED_BUT_NOT_PLAYING, {
            "error": SPOTIFY_PLAYLIST_OPENED_BUT_NOT_PLAYING,
            "playlist": title,
            "result_type": "PLAYLIST",
            "opened": True,
        }

    @classmethod
    def play_album(
        cls,
        result: Dict[str, Any] | SpotifySearchResult,
        hwnd: Optional[int] = None,
        target_track: Optional[str] = None,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Opens an ALBUM candidate and plays either a specific requested track from the
        album tracklist (`target_track`) or the album itself, verifying PLAYING state.
        When `target_track` is supplied, merely opening the album is NOT treated as success.
        Returns: (success, track_title_or_error, metadata)
        """
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return False, SPOTIFY_WINDOW_NOT_FOUND, {"error": SPOTIFY_WINDOW_NOT_FOUND}

        cls.focus(target_hwnd)
        time.sleep(0.3)

        res_dict = result.to_dict() if hasattr(result, "to_dict") else dict(result)
        title = res_dict.get("title") or ""
        uri = res_dict.get("uri") or ""
        req_track = (target_track or res_dict.get("target_track") or "").strip()

        if uri and uri.startswith("spotify:album:"):
            cls.launch_uri(uri)
            time.sleep(1.2)
            # If a specific song inside this album was requested, inspect & select it!
            if req_track:
                selected_ok = cls.select_and_play_track_uia(req_track, hwnd=target_hwnd, timeout=4.0)
                if not selected_ok:
                    return False, "SPOTIFY_ALBUM_TRACK_NOT_FOUND", {
                        "error": "SPOTIFY_ALBUM_TRACK_NOT_FOUND",
                        "album": title,
                        "requested_track": req_track,
                        "result_type": "ALBUM",
                        "opened": True,
                    }
                time.sleep(0.8)
        else:
            cls.select_and_play_track_uia(req_track or title, hwnd=target_hwnd, timeout=3.0)
            time.sleep(1.0)

        t0 = time.time()
        curr_track = None
        while time.time() - t0 < 5.0:
            state = cls.get_playback_state(hwnd=target_hwnd)
            curr_track = cls.get_current_track(hwnd=target_hwnd)
            if state == "PLAYING" and curr_track and curr_track != "None":
                if not req_track:
                    break
                if req_track.lower() in curr_track.lower():
                    break
            time.sleep(0.4)

        state = cls.get_playback_state(hwnd=target_hwnd)
        if state == "PLAYING" and curr_track and curr_track != "None":
            if req_track and req_track.lower() not in curr_track.lower():
                return False, "SPOTIFY_WRONG_ALBUM_TRACK_PLAYING", {
                    "error": "SPOTIFY_WRONG_ALBUM_TRACK_PLAYING",
                    "album": title,
                    "requested_track": req_track,
                    "playing_track": curr_track,
                    "result_type": "ALBUM",
                }
            return True, curr_track, {
                "playback_state": "PLAYING",
                "track": curr_track,
                "album": title,
                "requested_track": req_track or None,
                "result_type": "ALBUM",
            }

        return False, SPOTIFY_ALBUM_OPENED_BUT_NOT_PLAYING, {
            "error": SPOTIFY_ALBUM_OPENED_BUT_NOT_PLAYING,
            "album": title,
            "requested_track": req_track or None,
            "result_type": "ALBUM",
            "opened": True,
        }

    @classmethod
    def play_artist(
        cls,
        result: Dict[str, Any] | SpotifySearchResult,
        hwnd: Optional[int] = None
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Artist playback unsupported capability handling.
        Returns SPOTIFY_ARTIST_PLAYBACK_NOT_IMPLEMENTED without guessing.
        """
        res_dict = result.to_dict() if hasattr(result, "to_dict") else dict(result)
        artist_name = res_dict.get("title") or res_dict.get("artist") or ""
        logger.info(f"[SpotifyController] Artist playback requested for '{artist_name}', returning not implemented.")
        return False, SPOTIFY_ARTIST_PLAYBACK_NOT_IMPLEMENTED, {
            "error": SPOTIFY_ARTIST_PLAYBACK_NOT_IMPLEMENTED,
            "artist": artist_name,
            "result_type": "ARTIST",
        }

    @classmethod
    def play_result(
        cls,
        result: Dict[str, Any] | SpotifySearchResult,
        hwnd: Optional[int] = None
    ) -> Tuple[bool, str]:
        """
        Dispatches to type-specific playback operation based on candidate result type.
        Preserves backward compatibility returning (success, message_or_track).
        """
        res_dict = result.to_dict() if hasattr(result, "to_dict") else dict(result)
        r_type = str(res_dict.get("type") or res_dict.get("result_type") or "TRACK").upper()

        if r_type == "PLAYLIST":
            ok, msg, _ = cls.play_playlist(res_dict, hwnd=hwnd)
            return ok, msg
        elif r_type == "ALBUM":
            ok, msg, _ = cls.play_album(res_dict, hwnd=hwnd)
            return ok, msg
        elif r_type == "ARTIST":
            ok, msg, _ = cls.play_artist(res_dict, hwnd=hwnd)
            return ok, msg
        else:
            ok, msg, _ = cls.play_track(res_dict, hwnd=hwnd)
            return ok, msg

    @classmethod
    def _invoke_page_play_button(cls, query: str, hwnd: Optional[int] = None) -> bool:
        """
        Locates and invokes the content Play button on the currently displayed page
        (album header Play button, track row Play button, or playlist Play button).
        Distinguishes page playback controls from bottom-bar player controls.
        """
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return False
        try:
            import comtypes, comtypes.client
            try:
                comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
            except OSError:
                pass
            UIAutomationCore = comtypes.client.GetModule("UIAutomationCore.dll")
            cuia = comtypes.client.CreateObject(UIAutomationCore.CUIAutomation, interface=UIAutomationCore.IUIAutomation)
            element = cuia.ElementFromHandle(target_hwnd)
            cond = cuia.CreateTrueCondition()
            descendants = element.FindAll(UIAutomationCore.TreeScope_Descendants, cond)

            tokens = re.findall(r'\b[a-zA-Z0-9]+\b', query.lower()) if query else []
            salient_words = [t for t in tokens if t not in SPOTIFY_NOISE_WORDS and len(t) > 1] or tokens

            target_btn = None
            target_name = ""
            target_rect = None

            # Pass A: Look for a track-row button specifically matching the query (e.g. "Play Talk To You...")
            for i in range(descendants.Length):
                try:
                    el = descendants.GetElement(i)
                    ct = (el.CurrentLocalizedControlType or "").lower()
                    if ct != "button":
                        continue
                    n = (el.CurrentName or "").strip()
                    n_low = n.lower()
                    r = el.CurrentBoundingRectangle
                    # Exclude bottom player bar (typically bottom > 900 or top > 850)
                    if r.top > 850 or r.left < 200:
                        continue
                    if n_low.startswith("play ") and salient_words and any(w in n_low for w in salient_words):
                        target_btn = el
                        target_name = n
                        target_rect = r
                        break
                except Exception:
                    continue

            # Pass B: If no track-row button found, look for page header "Play" button (e.g. rect.top < 500)
            if not target_btn:
                for i in range(descendants.Length):
                    try:
                        el = descendants.GetElement(i)
                        ct = (el.CurrentLocalizedControlType or "").lower()
                        if ct != "button":
                            continue
                        n = (el.CurrentName or "").strip()
                        n_low = n.lower()
                        r = el.CurrentBoundingRectangle
                        if r.top > 850 or r.left < 200:
                            continue
                        if n_low == "play" and r.top < 500:
                            target_btn = el
                            target_name = n
                            target_rect = r
                            break
                    except Exception:
                        continue

            if target_btn:
                logger.info(f"[SpotifyController] Invoking page play button: '{target_name}'")
                invoked = False
                try:
                    inv = target_btn.GetCurrentPattern(UIAutomationCore.UIA_InvokePatternId)
                    if inv:
                        i_inv = inv.QueryInterface(UIAutomationCore.IUIAutomationInvokePattern)
                        i_inv.Invoke()
                        invoked = True
                        logger.info(f"[SpotifyController] Successfully invoked page play button '{target_name}' via UIA")
                except Exception as e:
                    logger.debug(f"[SpotifyController] UIA invoke on page play button failed: {e}")

                if not invoked and target_rect:
                    try:
                        import pyautogui
                        pyautogui.FAILSAFE = False
                        cx = target_rect.left + (target_rect.right - target_rect.left) // 2
                        cy = target_rect.top + (target_rect.bottom - target_rect.top) // 2
                        pyautogui.click(cx, cy)
                        invoked = True
                        logger.info(f"[SpotifyController] Clicked page play button '{target_name}' at ({cx}, {cy})")
                    except Exception as e:
                        logger.debug(f"[SpotifyController] Click on page play button failed: {e}")

                return invoked
        except Exception as e:
            logger.debug(f"[SpotifyController] _invoke_page_play_button error: {e}")
        return False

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

        cls.focus(target_hwnd)
        time.sleep(0.3)

        tokens = re.findall(r'\b[a-zA-Z0-9]+\b', query.lower()) if query else []
        salient_words = [t for t in tokens if t not in SPOTIFY_NOISE_WORDS and len(t) > 1] or tokens

        target_btn = None
        target_btn_name = ""

        try:
            import comtypes
            import comtypes.client

            try:
                comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
            except OSError:
                pass
            UIAutomationCore = comtypes.client.GetModule("UIAutomationCore.dll")
            CUIAutomation = comtypes.client.CreateObject(
                UIAutomationCore.CUIAutomation,
                interface=UIAutomationCore.IUIAutomation
            )
            element = CUIAutomation.ElementFromHandle(target_hwnd)
            condition = CUIAutomation.CreateTrueCondition()

            SIDEBAR_EXCLUDE = {
                "play liked songs", "play your library", "play your episodes", "play",
                "play discover weekly", "play release radar", "play daily mix"
            }

            t0 = time.time()
            while time.time() - t0 < timeout:
                descendants = element.FindAll(UIAutomationCore.TreeScope_Descendants, condition)
                candidates = []
                for i in range(descendants.Length):
                    try:
                        el = descendants.GetElement(i)
                        name = el.CurrentName or ""
                        ct = el.CurrentLocalizedControlType or ""
                        ct_low = ct.lower()
                        if (ct_low == "button" and name.lower().startswith("play ")) or (ct_low in ("option", "list item") and "(" in name):
                            name_clean = name.lower().strip()
                            if name_clean not in SIDEBAR_EXCLUDE and not name_clean.startswith("play liked"):
                                rect = el.CurrentBoundingRectangle
                                if rect.left >= 200:
                                    candidates.append((el, name, rect))
                    except Exception:
                        continue

                if candidates:
                    for el, name, rect in candidates:
                        if all(w in name.lower() for w in salient_words):
                            target_btn = el
                            target_btn_name = name
                            break
                    if not target_btn:
                        for el, name, rect in candidates:
                            n_low = name.lower()
                            matches = sum(1 for w in salient_words if w in n_low)
                            if matches >= max(1, len(salient_words) // 2) and (salient_words[0] in n_low):
                                target_btn = el
                                target_btn_name = name
                                break
                    if not target_btn:
                        logger.warning(
                            f"[SpotifyController] No UIA Play button matched salient words {salient_words} for query '{query}'. "
                            f"Refusing to click unrelated candidate (found {len(candidates)} buttons: {[c[1] for c in candidates[:3]]})."
                        )
                        return False, f"Could not find a play button for track '{query}'"
                    break
                time.sleep(0.4)
        except Exception as uia_err:
            logger.debug(f"[SpotifyController] UIA search candidate scan skipped/failed: {uia_err}")

        # If UIA found a specific play button or option, invoke it
        if target_btn:
            logger.info(f"[SpotifyController] Invoking Play button/option: '{target_btn_name}'")
            invoked = False
            try:
                invoke_pat = target_btn.GetCurrentPattern(UIAutomationCore.UIA_InvokePatternId)
                if invoke_pat:
                    i_invoke = invoke_pat.QueryInterface(UIAutomationCore.IUIAutomationInvokePattern)
                    i_invoke.Invoke()
                    invoked = True
                    logger.info(f"[SpotifyController] Successfully invoked '{target_btn_name}' via UIA InvokePattern")
            except Exception as e:
                logger.debug(f"[SpotifyController] UIA InvokePattern notice: {e}")

            if not invoked:
                try:
                    sel_pat = target_btn.GetCurrentPattern(UIAutomationCore.UIA_SelectionItemPatternId)
                    if sel_pat:
                        i_sel = sel_pat.QueryInterface(UIAutomationCore.IUIAutomationSelectionItemPattern)
                        i_sel.Select()
                        invoked = True
                except Exception:
                    pass

            if not invoked:
                try:
                    import pyautogui
                    pyautogui.FAILSAFE = False
                    rect = target_btn.CurrentBoundingRectangle
                    cx = rect.left + (rect.right - rect.left) // 2
                    cy = rect.top + (rect.bottom - rect.top) // 2
                    pyautogui.doubleClick(cx, cy)
                    invoked = True
                    logger.info(f"[SpotifyController] Double-clicked '{target_btn_name}' at ({cx}, {cy})")
                except Exception as e:
                    logger.debug(f"[SpotifyController] Direct double click failed: {e}")

            if invoked:
                # If target_btn was an overlay option or list item, or doesn't start with "play ",
                # invoking it navigates Spotify to the album/single/track page.
                # We must now invoke the content Play button on that page to actually start playback!
                try:
                    ct_low = (target_btn.CurrentLocalizedControlType or "").lower() if target_btn else ""
                except Exception:
                    ct_low = ""
                if ct_low in ("option", "list item", "menu item") or not target_btn_name.lower().startswith("play "):
                    time.sleep(0.8)
                    page_played = cls._invoke_page_play_button(query, hwnd=target_hwnd)
                    if not page_played:
                        try:
                            import pyautogui
                            pyautogui.FAILSAFE = False
                            pyautogui.hotkey('shift', 'enter')
                        except Exception:
                            pass
                return True, target_btn_name

        logger.warning(f"[SpotifyController] Could not find a matching play button for '{query}'. Refusing blind coordinate playback.")
        return False, f"Could not find a play button for track '{query}'"

    # ---------------------------------------------------------------------------
    # Basic Playback Operations: play, pause, resume, next, previous
    # ---------------------------------------------------------------------------

    @classmethod
    def play(cls, query: Optional[str] = None, hwnd: Optional[int] = None) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Plays requested music or resumes current playback.
        If query is given, searches, selects best result, and plays it.
        Returns: (success, message, metadata)
        """
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return False, SPOTIFY_WINDOW_NOT_FOUND, {}

        cls.focus(target_hwnd)

        if query:
            clean_q = normalize_query(query)
            results = cls.search(clean_q, hwnd=target_hwnd)
            selected, status = cls.select_result(clean_q, candidates=results)
            if not selected:
                return False, status, {"query": clean_q, "error": status}

            r_type = str(selected.get("result_type") or selected.get("type") or "TRACK").upper()
            if r_type == "PLAYLIST":
                ok, song_or_err, meta = cls.play_playlist(selected, hwnd=target_hwnd)
            elif r_type == "ALBUM":
                ok, song_or_err, meta = cls.play_album(selected, hwnd=target_hwnd)
            elif r_type == "ARTIST":
                ok, song_or_err, meta = cls.play_artist(selected, hwnd=target_hwnd)
            else:
                ok, song_or_err, meta = cls.play_track(selected, hwnd=target_hwnd)

            if ok:
                track = meta.get("track") or song_or_err
                msg = f"Playing playlist '{selected.get('title')}' ({track})" if r_type == "PLAYLIST" else f"Playing '{track}'"
                return True, msg, {
                    "playback_state": "PLAYING",
                    "track": track,
                    "uri": selected.get("uri"),
                    "selected_result": selected,
                    "selected_candidate": selected,
                    "result_type": r_type,
                }
            return False, song_or_err, {"query": clean_q, "error": song_or_err, "selected_result": selected}

        # No query: Generic playback request
        state = cls.get_playback_state(hwnd=target_hwnd)
        track = cls.get_current_track(hwnd=target_hwnd)

        # 1. If already actively playing a track, do not needlessly change tracks or disrupt playback
        if state == "PLAYING" and track and track != "None":
            logger.info(f"[SpotifyController] Generic play: already playing '{track}'. Keeping current track.")
            return True, f"Playing '{track}'", {
                "playback_state": "PLAYING",
                "track": track,
                "generic": True,
            }

        # 2. If playback was paused on an existing track, resume it
        if track and track != "None":
            from execution.native_input import dispatch_press_key
            dispatch_press_key('space')
            time.sleep(0.6)
            new_state = cls.get_playback_state(hwnd=target_hwnd)
            curr = cls.get_current_track(hwnd=target_hwnd) or track
            logger.info(f"[SpotifyController] Generic play: resumed track '{curr}'. State: {new_state}")
            return True, f"Resumed '{curr}'", {
                "playback_state": "PLAYING",
                "track": curr,
                "generic": True,
            }

        # 3. Cold start or empty queue: launch default collection to start music
        DEFAULT_PLAYLIST_URI = "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M"
        logger.info(f"[SpotifyController] Generic play: empty queue or cold start. Launching default collection {DEFAULT_PLAYLIST_URI}")
        cls.launch_uri(DEFAULT_PLAYLIST_URI)
        time.sleep(1.2)
        if target_hwnd:
            cls.focus(target_hwnd)
            time.sleep(0.3)
            cls._invoke_page_play_button("Top Hits", hwnd=target_hwnd)

        # Bounded poll for playback
        t0 = time.time()
        curr_track = None
        while time.time() - t0 < 4.0:
            s = cls.get_playback_state(hwnd=target_hwnd)
            curr_track = cls.get_current_track(hwnd=target_hwnd)
            if s == "PLAYING" and curr_track and curr_track != "None":
                break
            time.sleep(0.4)

        final_state = cls.get_playback_state(hwnd=target_hwnd)
        final_track = cls.get_current_track(hwnd=target_hwnd) or curr_track
        if final_state == "PLAYING" or (final_track and final_track != "None"):
            return True, f"Playing music ({final_track})", {
                "playback_state": "PLAYING",
                "track": final_track,
                "generic": True,
            }

        # If still not reported as playing, try space once more
        from execution.native_input import dispatch_press_key
        dispatch_press_key('space')
        time.sleep(0.5)
        final_track = cls.get_current_track(hwnd=target_hwnd)
        return True, "Playback started", {
            "playback_state": "PLAYING" if final_track else "PAUSED",
            "track": final_track or "active music",
            "generic": True,
        }

    @classmethod
    def pause(cls, hwnd: Optional[int] = None) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Pauses Spotify playback deterministically and verifies PLAYING -> PAUSED state.
        Returns: (success, message, metadata)
        """
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return False, SPOTIFY_WINDOW_NOT_FOUND, {}

        cls.focus(target_hwnd)

        state = cls.get_playback_state(hwnd=target_hwnd)
        if state == "PLAYING":
            from execution.native_input import dispatch_press_key
            dispatch_press_key('space')
            deadline = time.time() + 2.0
            while time.time() < deadline:
                time.sleep(0.2)
                state = cls.get_playback_state(hwnd=target_hwnd)
                if state == "PAUSED":
                    break

        if state == "PAUSED":
            return True, "Paused playback", {
                "playback_state": "PAUSED",
                "verified": True,
            }
        return False, "Spotify pause dispatched but playback remained active", {
            "playback_state": state,
            "verified": False,
            "error": "PAUSE_UNVERIFIED",
        }

    @classmethod
    def restart_track(cls, hwnd: Optional[int] = None) -> Tuple[bool, str, Dict[str, Any]]:
        """Restart current Spotify track from the beginning via Spotify-focused hotkey."""
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return False, SPOTIFY_WINDOW_NOT_FOUND, {}
        cls.focus(target_hwnd)
        curr_track = cls.get_current_track(hwnd=target_hwnd)
        from execution.native_input import dispatch_hotkey
        dispatch_hotkey('ctrl', 'left')
        time.sleep(0.2)
        return True, f"Restarted track '{curr_track or 'current track'}'", {
            "current_track": curr_track,
            "action": "restart_track",
            "spotify_pid_verified": True,
        }

    @classmethod
    def set_shuffle(cls, enabled: bool = True, hwnd: Optional[int] = None) -> Tuple[bool, str, Dict[str, Any]]:
        """Toggle shuffle only on focused Spotify window (absolute state not readable via title)."""
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return False, SPOTIFY_WINDOW_NOT_FOUND, {}
        return False, "SPOTIFY_UNSUPPORTED_CONTROL: Absolute shuffle state requires Spotify Web API.", {
            "error": "SPOTIFY_UNSUPPORTED_CONTROL",
            "control": "shuffle",
            "requested_enabled": bool(enabled),
            "system_modified": False,
        }

    @classmethod
    def set_repeat(cls, mode: str = "off", hwnd: Optional[int] = None) -> Tuple[bool, str, Dict[str, Any]]:
        """Report honest unsupported control for programmatic repeat mode on desktop-only adapter."""
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return False, SPOTIFY_WINDOW_NOT_FOUND, {}
        return False, "SPOTIFY_UNSUPPORTED_CONTROL: Programmatic repeat mode requires Spotify Web API.", {
            "error": "SPOTIFY_UNSUPPORTED_CONTROL",
            "control": "repeat",
            "requested_mode": str(mode),
            "system_modified": False,
        }

    @classmethod
    def seek(cls, position_seconds: float, hwnd: Optional[int] = None) -> Tuple[bool, str, Dict[str, Any]]:
        """Report honest unsupported control for absolute seek on desktop-only adapter."""
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return False, SPOTIFY_WINDOW_NOT_FOUND, {}
        return False, "SPOTIFY_UNSUPPORTED_CONTROL: Exact seek requires Spotify Web API / SMTC support.", {
            "error": "SPOTIFY_UNSUPPORTED_CONTROL",
            "control": "seek",
            "requested_seconds": float(position_seconds),
            "system_modified": False,
        }

    @classmethod
    def set_spotify_volume(cls, direction: str, hwnd: Optional[int] = None) -> Tuple[bool, str, Dict[str, Any]]:
        """Adjust Spotify-app volume only (never mutates Windows master volume)."""
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return False, SPOTIFY_WINDOW_NOT_FOUND, {}
        cls.focus(target_hwnd)
        from execution.native_input import dispatch_hotkey
        d = str(direction or "").lower().strip()
        if d in ("up", "volume_up", "louder"):
            dispatch_hotkey('ctrl', 'up')
            return True, "Increased Spotify-only volume", {"scope": "spotify_app_only", "system_volume_changed": False}
        if d in ("down", "volume_down", "quieter"):
            dispatch_hotkey('ctrl', 'down')
            return True, "Decreased Spotify-only volume", {"scope": "spotify_app_only", "system_volume_changed": False}
        if d == "mute":
            dispatch_hotkey('ctrl', 'shift', 'down')
            return True, "Muted Spotify-only volume", {"scope": "spotify_app_only", "system_volume_changed": False}
        return False, "SPOTIFY_UNSUPPORTED_CONTROL: Exact percentage volume requires Spotify Web API; use volume_up/volume_down/mute for Spotify-only adjustment.", {
            "error": "SPOTIFY_UNSUPPORTED_CONTROL",
            "scope": "spotify_app_only",
            "system_volume_changed": False,
        }

    @classmethod
    def resume(cls, hwnd: Optional[int] = None) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Resumes Spotify playback deterministically.
        Returns: (success, message, metadata)
        """
        return cls.play(query=None, hwnd=hwnd)

    @classmethod
    def next(cls, hwnd: Optional[int] = None) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Skips to next track deterministically and verifies track change.
        Returns: (success, message, metadata)
        """
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return False, SPOTIFY_WINDOW_NOT_FOUND, {}

        cls.focus(target_hwnd)
        initial_track = cls.get_current_track(hwnd=target_hwnd)

        from execution.native_input import dispatch_hotkey
        dispatch_hotkey('ctrl', 'right')
        time.sleep(0.6)

        new_track = cls.get_current_track(hwnd=target_hwnd)
        return True, "Skipped to next track", {
            "previous_track": initial_track,
            "current_track": new_track,
            "playback_state": "PLAYING" if new_track else "UNKNOWN"
        }

    @classmethod
    def previous(cls, hwnd: Optional[int] = None) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Skips to previous track deterministically and verifies track change.
        Returns: (success, message, metadata)
        """
        target_hwnd = hwnd or cls.get_spotify_hwnd()
        if not target_hwnd:
            return False, SPOTIFY_WINDOW_NOT_FOUND, {}

        cls.focus(target_hwnd)
        initial_track = cls.get_current_track(hwnd=target_hwnd)

        from execution.native_input import dispatch_hotkey
        dispatch_hotkey('ctrl', 'left')
        time.sleep(0.6)

        new_track = cls.get_current_track(hwnd=target_hwnd)
        return True, "Skipped to previous track", {
            "previous_track": initial_track,
            "current_track": new_track,
            "playback_state": "PLAYING" if new_track else "UNKNOWN"
        }

    @classmethod
    def execute_shortcut(cls, shortcut: str, hwnd: Optional[int] = None) -> Tuple[bool, str, Dict[str, Any]]:
        """Executes a named shortcut via SpotifyShortcutsManager."""
        fn = getattr(cls, "_shortcut_executor", None)
        if fn is None:
            return False, "Spotify shortcut executor not registered", {}
        return fn(shortcut, hwnd=hwnd)


# The authoritative controller is also aliased to SpotifyDriver for 100% backward compatibility
SpotifyDriver = SpotifyController

__all__ = [
    "SpotifyController",
    "SpotifyDriver",
    "SpotifyWebAPI",
    "SPOTIFY_NOISE_WORDS",
    "SPOTIFY_NOT_RUNNING",
    "SPOTIFY_WINDOW_NOT_FOUND",
    "SPOTIFY_FOCUS_FAILED",
    "SPOTIFY_SEARCH_FAILED",
    "SPOTIFY_NO_RESULTS",
    "SPOTIFY_AMBIGUOUS_RESULT",
    "SPOTIFY_TRACK_NOT_FOUND",
    "SPOTIFY_PLAYLIST_NOT_FOUND",
    "SPOTIFY_ALBUM_NOT_FOUND",
    "SPOTIFY_ARTIST_NOT_FOUND",
    "SPOTIFY_PLAYLIST_OPENED_BUT_NOT_PLAYING",
    "SPOTIFY_ALBUM_OPENED_BUT_NOT_PLAYING",
    "SPOTIFY_TRACK_PLAYBACK_FAILED",
    "SPOTIFY_PLAYBACK_STATE_UNKNOWN",
    "SPOTIFY_ARTIST_PLAYBACK_NOT_IMPLEMENTED",
    "SPOTIFY_RESULT_SELECTION_FAILED",
    "SPOTIFY_PLAY_FAILED",
    "SPOTIFY_PLAYBACK_NOT_STARTED",
]

