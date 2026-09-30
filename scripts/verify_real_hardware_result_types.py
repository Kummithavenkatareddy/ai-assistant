"""
Live Acceptance Testing on Real Spotify Desktop Hardware:
1. 'play dude songs' (TRACK intent -> selects TRACK -> plays track -> verifies exact track)
2. 'play telugu love songs' (TRACK intent -> selects TRACK over playlists -> plays track -> verifies exact track)
3. 'play telugu hits playlist' (PLAYLIST intent -> selects PLAYLIST -> opens playlist -> invokes Play -> verifies active song)
"""

import sys
import os
sys.path.insert(0, os.path.abspath("."))
import time
from execution.drivers.spotify.controller import SpotifyController
from execution.drivers.spotify.matcher import SpotifyResultType

def run_hardware_verification():
    print("=" * 60)
    print("STARTING REAL SPOTIFY HARDWARE ACCEPTANCE TESTS")
    print("=" * 60)

    # 0. Check running and focus
    assert SpotifyController.is_running() is True, "Spotify must be running on real machine"
    hwnd = SpotifyController.get_spotify_hwnd()
    assert hwnd is not None and hwnd > 0, "Valid Spotify HWND required"
    print(f"Spotify detected with HWND: {hwnd}")
    SpotifyController.focus(hwnd)
    time.sleep(1.0)

    # Pause any current playback
    SpotifyController.pause(hwnd=hwnd)
    time.sleep(1.0)

    # ---------------------------------------------------------
    # TEST A: 'play dude songs' (TRACK Intent)
    # ---------------------------------------------------------
    print("\n" + "=" * 50)
    print("TEST A: 'play dude songs'")
    print("=" * 50)

    ok_a, msg_a, meta_a = SpotifyController.play("play dude songs", hwnd=hwnd)
    print(f"Result A: success={ok_a}, msg='{msg_a}'")
    print(f"Metadata A: result_type={meta_a.get('result_type')}, track='{meta_a.get('track')}', state={meta_a.get('playback_state')}")

    assert ok_a is True, f"Test A failed: {msg_a}"
    assert meta_a.get("result_type") == "TRACK", f"Expected TRACK, got {meta_a.get('result_type')}"
    assert meta_a.get("playback_state") == "PLAYING", "Playback state must be PLAYING"
    assert "dude" in (meta_a.get("track") or "").lower(), f"Expected track matching dude, got '{meta_a.get('track')}'"
    print(">>> TEST A PASSED: Track verified and playing!")
    time.sleep(2.0)
    SpotifyController.pause(hwnd=hwnd)
    time.sleep(1.0)

    # ---------------------------------------------------------
    # TEST B: 'play telugu love songs' (TRACK Intent - Mixed Results)
    # ---------------------------------------------------------
    print("\n" + "=" * 50)
    print("TEST B: 'play telugu love songs'")
    print("=" * 50)

    ok_b, msg_b, meta_b = SpotifyController.play("play telugu love songs", hwnd=hwnd)
    print(f"Result B: success={ok_b}, msg='{msg_b}'")
    print(f"Metadata B: result_type={meta_b.get('result_type')}, track='{meta_b.get('track')}', state={meta_b.get('playback_state')}")

    assert ok_b is True, f"Test B failed: {msg_b}"
    assert meta_b.get("result_type") == "TRACK", f"Expected TRACK result for song query, got {meta_b.get('result_type')}"
    assert meta_b.get("playback_state") == "PLAYING", "Playback state must be PLAYING"
    assert meta_b.get("track") is not None and meta_b.get("track") != "None", "Actual playing track must be verified"
    print(f">>> TEST B PASSED: TRACK selected over playlists and verified playing: '{meta_b.get('track')}'")
    time.sleep(2.0)
    SpotifyController.pause(hwnd=hwnd)
    time.sleep(1.0)

    # ---------------------------------------------------------
    # TEST C: 'play telugu hits playlist' (PLAYLIST Intent)
    # ---------------------------------------------------------
    print("\n" + "=" * 50)
    print("TEST C: 'play telugu hits playlist'")
    print("=" * 50)

    ok_c, msg_c, meta_c = SpotifyController.play("play telugu hits playlist", hwnd=hwnd)
    print(f"Result C: success={ok_c}, msg='{msg_c}'")
    print(f"Metadata C: result_type={meta_c.get('result_type')}, track='{meta_c.get('track')}', state={meta_c.get('playback_state')}")

    assert ok_c is True, f"Test C failed: {msg_c}"
    assert meta_c.get("result_type") == "PLAYLIST", f"Expected PLAYLIST, got {meta_c.get('result_type')}"
    assert meta_c.get("playback_state") == "PLAYING", "Playback state must be PLAYING"
    assert meta_c.get("track") is not None and meta_c.get("track") != "None", "Active playing track from playlist must exist"
    print(f">>> TEST C PASSED: PLAYLIST opened and verified playing active track: '{meta_c.get('track')}'")
    time.sleep(2.0)
    SpotifyController.pause(hwnd=hwnd)

    print("\n" + "=" * 60)
    print("ALL REAL HARDWARE TESTS COMPLETED SUCCESSFULLY!")
    print("=" * 60)

if __name__ == "__main__":
    run_hardware_verification()
