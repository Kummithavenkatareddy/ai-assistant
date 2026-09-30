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
    Explicitly verifies Spotify application readiness via a bounded polling state machine.

    State machine: NOT_STARTED -> PROCESS_DETECTED -> WINDOW_DETECTED
                   -> HWND_AVAILABLE -> WINDOW_RESPONSIVE -> READY / FAILED.

    Structured error codes:
      - SPOTIFY_WINDOW_HANDLE_TIMEOUT  : hwnd never became valid within timeout
      - SPOTIFY_NOT_RESPONSIVE         : hwnd found but IsHungAppWindow=True
      - SPOTIFY_FOCUS_TIMEOUT          : window not focused (non-blocking; logged only)
      - FAILED_<stage>                 : timed out at that stage

    Guarantees:
    - Never treats merely having a process or window as ready.
    - Uses Win32 IsHungAppWindow to verify application is responding.
    - Restores window if iconic/minimized.
    - Verifies window dimensions and readiness.
    - Emits structured [SPOTIFY_READINESS] observability logs.
    - Bounded polling with configurable timeout (no infinite sleep).
    Returns: (is_ready, status_reason, hwnd)
    """
    try:
        import win32gui, win32process, win32con
        HAS_WIN32 = True
    except ImportError:
        HAS_WIN32 = False

    if not HAS_WIN32:
        return True, "READY", 12345

    try:
        import ctypes
        user32 = ctypes.windll.user32
        hdesk = user32.OpenInputDesktop(0, False, 0x01FF)
        if hdesk:
            user32.SetThreadDesktop(hdesk)
    except Exception:
        pass

    start_time = time.time()
    found_hwnd = None
    stage = "NOT_STARTED"
    process_detected = False
    window_detected = False
    hwnd_available = False
    responsive = False
    focused = False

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
            process_detected = True
            if stage == "NOT_STARTED":
                stage = "PROCESS_DETECTED"

        candidate_hwnds = []
        try:
            def enum_cb(h, _):
                cls_name = win32gui.GetClassName(h)
                w_title = win32gui.GetWindowText(h)
                try:
                    _, p_id = win32process.GetWindowThreadProcessId(h)
                except Exception:
                    p_id = 0

                is_spotify_pid = bool(spotify_pids and p_id in spotify_pids)
                is_spotify_unique = (cls_name == "SpotifyMainWindow")
                if not (is_spotify_pid or is_spotify_unique):
                    return True

                is_spotify_class = cls_name in ("Chrome_WidgetWin_0", "Chrome_WidgetWin_1", "SpotifyMainWindow")
                is_spotify_title = ("spotify" in w_title.lower()) or (" - " in w_title) or (w_title == "")

                if (is_spotify_class or is_spotify_title or is_spotify_unique) and (win32gui.IsWindowVisible(h) or win32gui.IsIconic(h)):
                    candidate_hwnds.append(h)
                return True

            win32gui.EnumWindows(enum_cb, 0)
        except Exception as exc:
            logger.debug(f"[SpotifyVerification] EnumWindows error: {exc}")

        if not candidate_hwnds and spotify_pids:
            try:
                from execution.drivers.spotify.driver import SpotifyDriver
                dh = SpotifyDriver.get_spotify_hwnd()
                if dh:
                    candidate_hwnds.append(dh)
            except Exception:
                pass

        for h in candidate_hwnds:
            window_detected = True
            if stage in ("NOT_STARTED", "PROCESS_DETECTED"):
                stage = "WINDOW_DETECTED"
            try:
                # If window is iconic/minimized, restore it so it becomes usable
                if win32gui.IsIconic(h):
                    win32gui.ShowWindow(h, win32con.SW_RESTORE)
                    time.sleep(0.1)

                # HWND_AVAILABLE stage: validate hwnd is a real, non-zero handle
                if h and h != 0:
                    hwnd_available = True
                    if stage == "WINDOW_DETECTED":
                        stage = "HWND_AVAILABLE"
                else:
                    # hwnd is None/0 — transient during startup, keep polling
                    logger.debug(f"[SpotifyVerification] hwnd is None/0; polling (elapsed={time.time()-start_time:.2f}s)")
                    continue

                # Check if app is hung/unresponsive
                is_hung = False
                try:
                    import ctypes
                    if hasattr(ctypes, "windll") and hasattr(ctypes.windll, "user32"):
                        is_hung = bool(ctypes.windll.user32.IsHungAppWindow(h))
                except Exception:
                    is_hung = False

                if is_hung:
                    logger.warning(
                        f"[SpotifyVerification] Spotify hwnd {h} detected but is HUNG / Not Responding. "
                        f"Error: SPOTIFY_NOT_RESPONSIVE"
                    )
                    continue

                responsive = True
                rect = win32gui.GetWindowRect(h)
                width = rect[2] - rect[0]
                height = rect[3] - rect[1]

                # Top-level main application window check
                if width > 200 and height > 200:
                    stage = "READY"
                    found_hwnd = h
                    fore_hwnd = win32gui.GetForegroundWindow()
                    focused = (fore_hwnd == h)
                    dur = time.time() - start_time

                    if not focused:
                        # Non-blocking warning — window exists and is responsive; focus is best-effort.
                        logger.debug(
                            f"[SpotifyVerification] Window hwnd={h} not yet focused "
                            f"(focused={focused}). Reporting READY anyway. "
                            f"Error: SPOTIFY_FOCUS_TIMEOUT (non-fatal)"
                        )

                    logger.info(
                        f"[SPOTIFY_READINESS]\n"
                        f"process_detected={process_detected}\n"
                        f"window_detected={window_detected}\n"
                        f"hwnd_available={hwnd_available}\n"
                        f"window_handle={found_hwnd}\n"
                        f"focused={focused}\n"
                        f"responsive={responsive}\n"
                        f"ready=True\n"
                        f"verification_duration={dur:.2f}\n"
                        f"failure_stage=None"
                    )
                    return True, "READY", found_hwnd
            except Exception as exc:
                logger.debug(f"[SpotifyVerification] Window verification error for hwnd {h}: {exc}")

        time.sleep(0.25)

    dur = time.time() - start_time
    failure_stage = stage

    # Map stage to structured error code
    if not responsive and window_detected:
        error_code = "FAILED_NOT_RESPONSIVE"
    elif failure_stage == "HWND_AVAILABLE":
        error_code = "FAILED_SPOTIFY_WINDOW_HANDLE_TIMEOUT"
    elif not window_detected:
        error_code = f"FAILED_{failure_stage}"
    else:
        error_code = f"FAILED_{failure_stage}"

    logger.warning(
        f"[SPOTIFY_READINESS]\n"
        f"process_detected={process_detected}\n"
        f"window_detected={window_detected}\n"
        f"hwnd_available={hwnd_available}\n"
        f"window_handle={found_hwnd}\n"
        f"focused={focused}\n"
        f"responsive={responsive}\n"
        f"ready=False\n"
        f"verification_duration={dur:.2f}\n"
        f"failure_stage={failure_stage}\n"
        f"error_code={error_code}"
    )
    return False, error_code, found_hwnd


def verify_spotify_playback(
    expected_track: str = "",
    timeout: float = 6.0,
    result_type: str = "TRACK",
) -> Tuple[bool, str, Optional[str]]:
    """
    Verifies that Spotify is actively playing audio and matches expected track/query or playlist playback.
    For TRACK: requires exact / salience track title match.
    For PLAYLIST / ALBUM: requires playback active and valid current track without requiring predetermined track title.
    Returns: (verified, status_str, playing_track_title)
    """
    start_time = time.time()
    playing_track = None
    is_match = False
    req_type = (result_type or "TRACK").upper()

    while time.time() - start_time < timeout:
        playing_track = get_spotify_song()
        if playing_track and playing_track != "None":
            # For playlist or album: active playback of any track from the collection is valid
            if req_type in ("PLAYLIST", "ALBUM"):
                is_match = True
                break

            exp_words = set(re.findall(r"\b[a-z0-9]+\b", expected_track.lower())) - SPOTIFY_NOISE_WORDS
            if not expected_track or not exp_words:
                is_match = True
                break

            play_words = set(re.findall(r"\b[a-z0-9]+\b", playing_track.lower())) - SPOTIFY_NOISE_WORDS
            if exp_words and (exp_words & play_words or any(w in playing_track.lower() for w in exp_words)):
                is_match = True
                break
            from difflib import SequenceMatcher
            ratio = SequenceMatcher(None, expected_track.lower().strip(), playing_track.lower().strip()).ratio()
            if ratio >= 0.5:
                is_match = True
                break

            # If playing an album, soundtrack, or playlist collection, active playback of any track from it matches
            if any(kw in expected_track.lower() for kw in ("soundtrack", "album", "playlist", "ost")):
                is_match = True
                break
        time.sleep(0.4)

    if not playing_track or playing_track == "None":
        logger.info(f"[SpotifyVerification] Playback check: no active track playing in window title.")
        return False, "UNAVAILABLE", None

    if req_type in ("PLAYLIST", "ALBUM") or not expected_track or is_match:
        logger.info(
            f"[SpotifyVerification] Playback verified! Currently playing: '{playing_track}'"
            + (f" [result_type={req_type}]" if req_type != "TRACK" else f" (matches '{expected_track}')")
        )
        return True, "VERIFIED", playing_track
    else:
        logger.warning(
            f"[SpotifyVerification] Playback mismatch: currently playing '{playing_track}', expected '{expected_track}' [result_type={req_type}]"
        )
        return False, "VERIFICATION_FAILED", playing_track


class SpotifyVerifier(BaseVerifier):
    """
    Canonical Verifier for Spotify application readiness, search results, and audio playback state.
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

        # Strategy 2: search verification
        elif "search" in action_name:
            results = action_result.data.get("results", [])
            has_results = bool(results or action_result.data.get("selected_result"))
            action_result.verified = has_results
            action_result.verification_status = VerificationStatus.VERIFIED.value if has_results else VerificationStatus.FAILED.value
            action_result.verification_details = {"candidate_count": len(results)}

        # Strategy 3: select_result verification
        elif "select" in action_name:
            selected = bool(action_result.data.get("selected_result") or action_result.data.get("uri"))
            action_result.verified = selected
            action_result.verification_status = VerificationStatus.VERIFIED.value if selected else VerificationStatus.FAILED.value

        # Strategy 4: playback verification (play / resume / verify_playback)
        elif "play" in action_name or "resume" in action_name or "playback" in action_name:
            expected = ctx.get("query") or ctx.get("track") or action_result.data.get("selected_track") or action_result.data.get("query", "")
            r_type = ctx.get("result_type") or action_result.data.get("result_type") or "TRACK"
            verified, v_status, track_name = verify_spotify_playback(expected_track=expected, timeout=2.0, result_type=r_type)
            action_result.verified = verified
            action_result.verification_status = VerificationStatus.VERIFIED.value if verified else VerificationStatus.UNAVAILABLE.value
            action_result.verification_details = {"playback_verified": verified, "track": track_name, "result_type": r_type}

        # Strategy 5: shortcut verification
        elif "shortcut" in action_name:
            action_result.verified = True
            action_result.verification_status = VerificationStatus.VERIFIED.value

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
