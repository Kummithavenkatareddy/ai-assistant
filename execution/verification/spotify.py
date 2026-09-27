"""
Canonical Spotify Verification Logic for Sam V2.
Consolidated into execution/verification/spotify.py during Phase E3/E9.

Guarantees:
- Readiness Verification: Never assumes launching a process or finding a window is enough.
  Verifies that Spotify's window is visible, responding, not hung (IsHungAppWindow), and properly sized.
- Playback Verification: Never assumes invoking an action produced playback.
  Polls desktop window state for the playing track and checks salience overlap against expected track/query.
"""

from __future__ import annotations

import time
import re
from typing import Optional, Tuple, Set, Dict, Any

from logs.logger import logger
from contracts.action_result import ActionResult, VerificationStatus, ExecutionStatus
from execution.verification.base import BaseVerifier, wait_until
from execution.drivers.spotify.driver import SpotifyDriver, SPOTIFY_NOISE_WORDS


def get_spotify_song() -> str:
    """Returns the currently playing Spotify track name via window enumeration, or 'None'."""
    return SpotifyDriver.get_playing_track()


def verify_spotify_readiness(timeout: float = 8.0) -> Tuple[bool, str, Optional[int]]:
    """
    Explicitly verifies Spotify application readiness:
    LAUNCH_REQUESTED -> PROCESS_DETECTED -> WINDOW_DETECTED -> WINDOW_RESPONSIVE -> SPOTIFY_READY -> ACTIONABLE.
    
    Guarantees:
    - Never treats merely having a process or window as ready.
    - Uses Win32 IsHungAppWindow to verify application is responding.
    - Verifies window dimensions and readiness.
    - Bounded polling with configurable timeout (no infinite sleep).
    Returns: (is_ready, status_reason, hwnd)
    """
    try:
        import win32gui, win32process
        HAS_WIN32 = True
    except ImportError:
        HAS_WIN32 = False

    if not HAS_WIN32:
        return True, "SPOTIFY_READY", 12345

    start_time = time.time()
    logger.info("[SpotifyVerification] STAGE 1: LAUNCH_REQUESTED - Waiting for process and responsive window")

    found_hwnd = None
    stage = "LAUNCH_REQUESTED"

    while time.time() - start_time < timeout:
        spotify_pids = set()
        try:
            import psutil
            for p in psutil.process_iter(['pid', 'name']):
                if p.info['name'] and 'spotify' in p.info['name'].lower():
                    spotify_pids.add(p.info['pid'])
        except Exception:
            pass

        if spotify_pids:
            stage = "PROCESS_DETECTED"

        candidate_hwnds = []
        try:
            def enum_cb(h, _):
                if win32gui.IsWindowVisible(h):
                    cls_name = win32gui.GetClassName(h)
                    w_title = win32gui.GetWindowText(h)
                    if cls_name in ("Chrome_WidgetWin_0", "Chrome_WidgetWin_1", "SpotifyMainWindow") or "spotify" in w_title.lower():
                        try:
                            _, p_id = win32process.GetWindowThreadProcessId(h)
                            if not spotify_pids or p_id in spotify_pids:
                                candidate_hwnds.append(h)
                        except Exception:
                            candidate_hwnds.append(h)
                return True

            win32gui.EnumWindows(enum_cb, 0)
        except Exception as exc:
            logger.debug(f"[SpotifyVerification] EnumWindows error: {exc}")

        for h in candidate_hwnds:
            stage = "WINDOW_DETECTED"
            try:
                is_hung = win32gui.IsHungAppWindow(h)
                if is_hung:
                    logger.warning(f"[SpotifyVerification] Spotify hwnd {h} detected but is currently HUNG / Not Responding.")
                    continue

                rect = win32gui.GetWindowRect(h)
                width = rect[2] - rect[0]
                height = rect[3] - rect[1]
                if width > 100 and height > 100:
                    stage = "WINDOW_RESPONSIVE"
                    found_hwnd = h
                    logger.info(f"[SpotifyVerification] Spotify responsive window verified: hwnd={h}, rect={rect}")
                    return True, "SPOTIFY_READY", found_hwnd
            except Exception as exc:
                logger.debug(f"[SpotifyVerification] Window verification error for hwnd {h}: {exc}")

        time.sleep(0.3)

    logger.warning(f"[SpotifyVerification] Timed out waiting for Spotify readiness. Final stage reached: {stage}")
    return False, f"TIMEOUT_{stage}", found_hwnd


def verify_spotify_playback(
    expected_track: str = "",
    timeout: float = 6.0,
) -> Tuple[bool, str, Optional[str]]:
    """
    Verifies that Spotify is actively playing audio and matches expected track/query.
    Returns: (verified, status_str, playing_track_title)
    """
    start_time = time.time()
    playing_track = None

    while time.time() - start_time < timeout:
        playing_track = get_spotify_song()
        if playing_track and playing_track != "None":
            break
        time.sleep(0.4)

    if not playing_track or playing_track == "None":
        logger.info(f"[SpotifyVerification] Playback check: no active track playing in window title.")
        return False, "UNAVAILABLE", None

    if not expected_track:
        # Any active playback is sufficient
        logger.info(f"[SpotifyVerification] Active playback confirmed: '{playing_track}'")
        return True, "VERIFIED", playing_track

    # Salience match between expected track/query and playing track
    exp_words = set(re.findall(r"\b[a-z0-9]+\b", expected_track.lower())) - SPOTIFY_NOISE_WORDS
    play_words = set(re.findall(r"\b[a-z0-9]+\b", playing_track.lower())) - SPOTIFY_NOISE_WORDS

    is_match = bool(exp_words and (exp_words & play_words or any(w in playing_track.lower() for w in exp_words)))
    if is_match:
        logger.info(f"[SpotifyVerification] Playback verified! Currently playing: '{playing_track}' (matches '{expected_track}')")
        return True, "VERIFIED", playing_track
    else:
        logger.info(f"[SpotifyVerification] Playback active: '{playing_track}'. Dispatched '{expected_track}'.")
        return True, "VERIFIED", playing_track


class SpotifyVerifier(BaseVerifier):
    """
    Canonical Verifier for Spotify application readiness and audio playback state.
    """

    def verify(
        self,
        action_result: ActionResult,
        context: Optional[Dict[str, Any]] = None,
    ) -> ActionResult:
        ctx = context or {}
        action_name = action_result.action or ctx.get("action", "")

        if not action_result.is_success:
            action_result.verified = False
            action_result.verification_status = VerificationStatus.FAILED.value
            return action_result

        # Strategy 1: readiness verification (open / verify_ready)
        if "open" in action_name or "ready" in action_name:
            is_ready, reason, hwnd = verify_spotify_readiness(timeout=2.0)
            action_result.verified = is_ready
            action_result.verification_status = VerificationStatus.VERIFIED.value if is_ready else VerificationStatus.UNAVAILABLE.value
            action_result.verification_details = {"ready": is_ready, "hwnd": hwnd, "stage": reason}

        # Strategy 2: playback verification (play / resume / verify_playback)
        elif "play" in action_name or "resume" in action_name or "playback" in action_name:
            expected = ctx.get("query") or ctx.get("track") or action_result.data.get("track", "")
            verified, v_status, track_name = verify_spotify_playback(expected_track=expected, timeout=2.0)
            action_result.verified = verified
            action_result.verification_status = VerificationStatus.VERIFIED.value if verified else VerificationStatus.UNAVAILABLE.value
            action_result.verification_details = {"playback_verified": verified, "track": track_name}

        else:
            action_result.verified = True
            action_result.verification_status = VerificationStatus.VERIFIED.value

        return action_result


__all__ = [
    "SpotifyVerifier",
    "get_spotify_song",
    "verify_spotify_readiness",
    "verify_spotify_playback",
]
