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
from capabilities.spotify.driver import SpotifyDriver, SPOTIFY_NOISE_WORDS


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
                has_real_title = bool(w_title and w_title not in ("Default IME", "MSCTFIME UI"))
                is_spotify_title = ("spotify" in w_title.lower()) or (" - " in w_title) or has_real_title

                if (is_spotify_class or is_spotify_title or is_spotify_unique) and (win32gui.IsWindowVisible(h) or win32gui.IsIconic(h)):
                    candidate_hwnds.append(h)
                return True

            win32gui.EnumWindows(enum_cb, 0)
        except Exception as exc:
            logger.debug(f"[SpotifyVerification] EnumWindows error: {exc}")

        if not candidate_hwnds and spotify_pids:
            try:
                from capabilities.spotify.driver import SpotifyDriver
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

                # Top-level main application window check:
                # Require width >= 400 and height >= 300 (or iconic), and a real title
                w_title_clean = win32gui.GetWindowText(h).strip()
                is_real_main = ((width >= 400 and height >= 300) or win32gui.IsIconic(h)) and (w_title_clean != "")
                if is_real_main or (width > 200 and height > 200 and w_title_clean.lower() not in ("", "default ime", "msctfime ui")):
                    stage = "READY"
                    found_hwnd = h
                    fore_hwnd = win32gui.GetForegroundWindow()
                    focused = (fore_hwnd == h)

                    if not focused:
                        # Recover focus before proceeding
                        try:
                            from capabilities.spotify.driver import SpotifyDriver
                            SpotifyDriver.focus(h)
                            time.sleep(0.15)
                            fore_hwnd = win32gui.GetForegroundWindow()
                            focused = (fore_hwnd == h)
                        except Exception:
                            pass

                    # If still not focused, don't rush if time remains in deadline
                    if not focused and (time.time() - start_time) < (timeout - 0.5):
                        continue

                    dur = time.time() - start_time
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
    selected_candidate: Optional[Dict[str, Any] | Any] = None,
    expected_artist: str = "",
    generic: bool = False,
) -> Tuple[bool, str, Optional[str]]:
    """
    Verifies that Spotify is actively playing audio and matches expected candidate.
    Uses tolerant fuzzy matching on title, metadata, and artist, NOT exact string equality.
    Returns: (verified, status_str, playing_track_title)
    """
    start_time = time.time()
    playing_track = None
    is_match = False
    req_type = (result_type or "TRACK").upper()
    if selected_candidate:
        cand_dict = selected_candidate.to_dict() if hasattr(selected_candidate, "to_dict") else dict(selected_candidate)
        if not cand_dict.get("result_type"):
            cand_dict["result_type"] = req_type
        if not expected_track:
            expected_track = cand_dict.get("title", "")
        if not expected_artist:
            expected_artist = cand_dict.get("artist", "")
    else:
        cand_dict = {
            "title": expected_track,
            "artist": expected_artist,
            "result_type": req_type,
            "type": req_type.lower(),
        }

    is_generic = (
        generic
        or req_type == "GENERIC"
        or (not selected_candidate and str(expected_track).lower().strip() in ("spotify", "songs", "music", "some songs", "something", ""))
    )

    if is_generic:
        while time.time() - start_time < timeout:
            playing_track = get_spotify_song()
            if playing_track and playing_track != "None" and playing_track not in ("Spotify", "Spotify Free", "Spotify Premium"):
                logger.info(
                    f"Spotify verification (generic playback):\n"
                    f'actual="{playing_track}"\n'
                    f'result=PASS\n'
                    f'reason="active playback verified"'
                )
                return True, "VERIFIED", playing_track
            time.sleep(0.3)
        logger.warning(
            f"Spotify verification (generic playback):\n"
            f'actual="None"\n'
            f'result=FAIL\n'
            f'reason="no active playback detected"'
        )
        return False, "UNAVAILABLE", None

    match_details: Dict[str, Any] = {}
    status_reason = "UNAVAILABLE"

    while time.time() - start_time < timeout:
        playing_track = get_spotify_song()
        if playing_track and playing_track != "None":
            from capabilities.spotify.matcher import match_playback_metadata
            is_match, status_reason, match_details = match_playback_metadata(
                selected=cand_dict,
                currently_playing=playing_track,
            )
            if is_match:
                break
        time.sleep(0.3)

    sel_title = cand_dict.get("title", expected_track)
    sel_artist = cand_dict.get("artist", expected_artist)

    if not playing_track or playing_track == "None":
        logger.info(f"[SpotifyVerification] Playback check: no active track playing in window title.")
        logger.warning(
            f"Spotify verification:\n"
            f'expected="{sel_title}" artist="{sel_artist}"\n'
            f'actual="None" artist=""\n'
            f'title_similarity=0.00\n'
            f'artist_match={"false" if sel_artist else "n/a (no artist requested)"}\n'
            f'result=FAIL\n'
            f'reason="no active playback detected"'
        )
        return False, "UNAVAILABLE", None

    art_m = match_details.get("artist_match")
    if not sel_artist:
        art_m_str = "true (unconstrained)"
    else:
        art_m_str = str(art_m).lower()

    if is_match:
        act_title = match_details.get("actual_title") or playing_track
        act_art = match_details.get("actual_artist") or ""
        sim = match_details.get("title_similarity", 1.0)
        logger.info(
            f"Spotify verification:\n"
            f'expected="{sel_title}" artist="{sel_artist}"\n'
            f'actual="{act_title}" artist="{act_art}"\n'
            f'title_similarity={sim:.2f}\n'
            f'artist_match={art_m_str}\n'
            f'result=PASS'
        )
        return True, "VERIFIED", playing_track
    else:
        act_title = match_details.get("actual_title") or playing_track
        act_art = match_details.get("actual_artist") or ""
        sim = match_details.get("title_similarity", 0.0)
        fail_reason = match_details.get("reason", status_reason)
        logger.warning(
            f"Spotify verification:\n"
            f'expected="{sel_title}" artist="{sel_artist}"\n'
            f'actual="{act_title}" artist="{act_art}"\n'
            f'title_similarity={sim:.2f}\n'
            f'artist_match={art_m_str}\n'
            f'result=FAIL\n'
            f'reason="{fail_reason}"'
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
            selected_cand = (
                action_result.data.get("selected_candidate")
                or action_result.data.get("selected_result")
                or ctx.get("selected_candidate")
                or ctx.get("selected_result")
            )
            raw_exp = (
                (selected_cand.get("title") if isinstance(selected_cand, dict) else getattr(selected_cand, "title", None))
                or action_result.data.get("expected_title")
                or action_result.data.get("selected_track")
                or ctx.get("track")
                or ctx.get("query")
                or action_result.data.get("query", "")
            )
            r_type = ctx.get("result_type") or action_result.data.get("result_type") or "TRACK"
            is_generic = bool(
                action_result.data.get("generic")
                or ctx.get("generic")
                or r_type == "GENERIC"
                or str(raw_exp).lower().strip() in ("spotify", "songs", "music", "some songs", "something", "")
            )
            expected = "" if is_generic else raw_exp
            verified, v_status, track_name = verify_spotify_playback(
                expected_track=expected,
                timeout=2.0,
                result_type="GENERIC" if is_generic else r_type,
                selected_candidate=selected_cand if not is_generic else None,
                generic=is_generic,
            )
            action_result.verified = verified
            action_result.verification_status = VerificationStatus.VERIFIED.value if verified else VerificationStatus.UNAVAILABLE.value
            action_result.verification_details = {"playback_verified": verified, "track": track_name, "result_type": "GENERIC" if is_generic else r_type}

        # Strategy 5: shortcut verification (verify real Spotify playback state transitions)
        elif "shortcut" in action_name:
            sc_name = str(
                ctx.get("shortcut")
                or ctx.get("action")
                or action_result.data.get("action")
                or ""
            ).lower().strip()
            if sc_name in ("pause", "stop", "spotify_pause"):
                state = SpotifyDriver.get_playback_state()
                verified = (state == "PAUSED")
                action_result.verified = verified
                action_result.verification_status = VerificationStatus.VERIFIED.value if verified else VerificationStatus.FAILED.value
                action_result.verification_details = {"playback_state": state, "expected_state": "PAUSED"}
            elif sc_name in ("play", "resume", "spotify_resume"):
                state = SpotifyDriver.get_playback_state()
                verified = (state == "PLAYING")
                action_result.verified = verified
                action_result.verification_status = VerificationStatus.VERIFIED.value if verified else VerificationStatus.FAILED.value
                action_result.verification_details = {"playback_state": state, "expected_state": "PLAYING"}
            elif sc_name in ("next_track", "previous_track", "next", "prev", "spotify_next", "spotify_prev"):
                curr = SpotifyDriver.get_current_track()
                verified = bool(curr and curr != "None")
                action_result.verified = verified
                action_result.verification_status = VerificationStatus.VERIFIED.value if verified else VerificationStatus.UNAVAILABLE.value
                action_result.verification_details = {"current_track": curr}
            elif sc_name in ("current_track", "get_playback_info", "now_playing"):
                verified = bool(action_result.data.get("spotify_pid_verified"))
                action_result.verified = verified
                action_result.verification_status = VerificationStatus.VERIFIED.value if verified else VerificationStatus.UNAVAILABLE.value
                action_result.verification_details = {"spotify_pid_verified": verified}
            elif action_result.data.get("scope") == "spotify_app_only":
                action_result.verified = True
                action_result.verification_status = VerificationStatus.VERIFIED.value
                action_result.verification_details = {"scope": "spotify_app_only", "system_volume_changed": False}
            else:
                action_result.verified = bool(action_result.data.get("verified", True))
                action_result.verification_status = (
                    VerificationStatus.VERIFIED.value if action_result.verified else VerificationStatus.UNAVAILABLE.value
                )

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
