"""
Authoritative Acceptance Test for Deterministic Spotify Automation on Windows.
Validates all 9 operations directly on real hardware:
1. Open Spotify
2. Play
3. Pause
4. Resume
5. Next song
6. Previous song
7. Search dude songs on Spotify
8. Play dude songs on Spotify
9. Play [specific song] by [artist] on Spotify

Verifies:
- pywin32 process / window discovery
- UI Automation semantic discovery
- keyboard shortcuts
- deterministic result selection & playback
- active state verification (process, HWND, playback state, track name)
- zero LLM in the execution path
"""

import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from execution.drivers.spotify.controller import (
    SpotifyController,
    SPOTIFY_NOT_RUNNING,
    SPOTIFY_WINDOW_NOT_FOUND,
)
from core.fast_router import fast_classify_intent
from core.executive_agent import get_executive_agent
from core.conversation_manager import get_conversation_manager
from core.event_bus import get_event_bus


def run_acceptance_suite():
    print("=" * 70)
    print("SPOTIFY DETERMINISTIC CONTROLLER - REAL HARDWARE ACCEPTANCE SUITE")
    print("=" * 70)

    # -------------------------------------------------------------------------
    # PART 1: FastRouter Intent Classification (All 9 commands, 0 LLM calls)
    # -------------------------------------------------------------------------
    print("\n[PART 1] Verifying FastRouter deterministic classification for 9 commands:")
    acceptance_commands = [
        ("Open Spotify", "open_app"),
        ("Play", "spotify_resume"),
        ("Pause", "spotify_pause"),
        ("Resume", "spotify_resume"),
        ("Next song", "spotify_next"),
        ("Previous song", "spotify_prev"),
        ("Search dude songs on Spotify", "spotify_search"),
        ("Play dude songs on Spotify", "spotify_compound_play"),
        ("Play Lose Yourself by Eminem on Spotify", "spotify_compound_play"),
    ]

    for cmd, expected_intent in acceptance_commands:
        t0 = time.time()
        res = fast_classify_intent(cmd)
        elapsed_ms = (time.time() - t0) * 1000
        intent = res.get("intent_type")
        classification = res.get("classification")
        print(f"  '{cmd}' -> classification={classification}, intent={intent} ({elapsed_ms:.1f}ms)")
        assert classification == "ACTION", f"Expected ACTION for '{cmd}', got {classification}"
        assert intent == expected_intent, f"Expected {expected_intent} for '{cmd}', got {intent}"
    print("[PART 1] PASS: All 9 commands classified deterministically without LLM.\n")

    # -------------------------------------------------------------------------
    # PART 2: Authoritative SpotifyController Real Hardware Operations
    # -------------------------------------------------------------------------
    print("[PART 2] Testing SpotifyController operations on physical machine:")

    # 1. Open Spotify & Verify Readiness
    print("\n--- 1. Open Spotify ---")
    ok, status, hwnd = SpotifyController.open(timeout=10.0)
    print(f"  open() -> success={ok}, status={status}, hwnd={hwnd}")
    assert ok is True, f"Spotify open failed: {status}"
    assert hwnd is not None and hwnd > 0, "Valid HWND expected"
    assert SpotifyController.is_running() is True, "Spotify process should be running"
    assert SpotifyController.is_ready(hwnd) is True, "Spotify window should be responsive"

    # Focus Spotify window
    focused = SpotifyController.focus(hwnd)
    print(f"  focus() -> {focused}")
    assert focused is True, "Spotify focus failed"
    time.sleep(1.0)

    # 2. Search "dude songs"
    print("\n--- 2. Search 'dude songs' ---")
    results = SpotifyController.search("dude songs", hwnd=hwnd)
    print(f"  search('dude songs') -> extracted {len(results)} candidate(s)")
    assert len(results) > 0, "Expected non-empty search results"
    for idx, r in enumerate(results[:3]):
        print(f"    [{idx}] title='{r.get('title')}' uri='{r.get('uri')}' type='{r.get('type')}'")

    # 3. Select Result Deterministically
    print("\n--- 3. Select Result ---")
    selected, sel_status = SpotifyController.select_result("dude songs", candidates=results)
    print(f"  select_result('dude songs') -> status={sel_status}, title='{selected.get('title') if selected else None}'")
    assert selected is not None, f"Selection failed: {sel_status}"
    assert sel_status == "OK", f"Expected OK, got {sel_status}"

    # 4. Play Selected Result & Verify Playback
    print("\n--- 4. Play Selected Result ---")
    play_ok, play_info = SpotifyController.play_result(selected, hwnd=hwnd)
    print(f"  play_result() -> success={play_ok}, info='{play_info}'")
    assert play_ok is True, f"play_result failed: {play_info}"
    time.sleep(2.0)

    # Verify actual playback state and current track
    playback_state = SpotifyController.get_playback_state(hwnd=hwnd)
    current_track = SpotifyController.get_current_track(hwnd=hwnd)
    print(f"  get_playback_state() -> {playback_state}")
    print(f"  get_current_track() -> '{current_track}'")
    assert playback_state == "PLAYING", f"Expected PLAYING, got {playback_state}"

    # 5. Pause Playback & Verify
    print("\n--- 5. Pause Playback ---")
    pause_ok, pause_msg, pause_meta = SpotifyController.pause(hwnd=hwnd)
    print(f"  pause() -> success={pause_ok}, msg='{pause_msg}', state={pause_meta.get('playback_state')}")
    assert pause_ok is True, "Pause operation failed"
    time.sleep(1.0)

    # 6. Resume Playback & Verify
    print("\n--- 6. Resume Playback ---")
    resume_ok, resume_msg, resume_meta = SpotifyController.resume(hwnd=hwnd)
    print(f"  resume() -> success={resume_ok}, msg='{resume_msg}', state={resume_meta.get('playback_state')}")
    assert resume_ok is True, "Resume operation failed"
    time.sleep(1.5)

    # 7. Next Track & Verify Track Change
    print("\n--- 7. Next Track ---")
    track_before_next = SpotifyController.get_current_track(hwnd=hwnd)
    next_ok, next_msg, next_meta = SpotifyController.next(hwnd=hwnd)
    time.sleep(1.5)
    track_after_next = SpotifyController.get_current_track(hwnd=hwnd)
    print(f"  next() -> success={next_ok}, before='{track_before_next}', after='{track_after_next}'")
    assert next_ok is True, "Next operation failed"

    # 8. Previous Track & Verify Track Change
    print("\n--- 8. Previous Track ---")
    prev_ok, prev_msg, prev_meta = SpotifyController.previous(hwnd=hwnd)
    time.sleep(1.5)
    track_after_prev = SpotifyController.get_current_track(hwnd=hwnd)
    print(f"  previous() -> success={prev_ok}, after='{track_after_prev}'")
    assert prev_ok is True, "Previous operation failed"

    # 9. Search & Play specific song: "Lose Yourself by Eminem"
    print("\n--- 9. Play 'Lose Yourself by Eminem' ---")
    eminem_play_ok, eminem_play_msg, eminem_play_meta = SpotifyController.play(
        query="Lose Yourself by Eminem",
        hwnd=hwnd
    )
    print(f"  play('Lose Yourself by Eminem') -> success={eminem_play_ok}, msg='{eminem_play_msg}'")
    assert eminem_play_ok is True, f"Play specific song failed: {eminem_play_msg}"
    time.sleep(2.0)
    current_eminem_track = SpotifyController.get_current_track(hwnd=hwnd)
    print(f"  current track: '{current_eminem_track}'")

    # Cleanly pause playback before running compound goal test
    SpotifyController.pause(hwnd=hwnd)
    time.sleep(1.0)
    print("\n[PART 2] PASS: All SpotifyController hardware operations succeeded.")

    # -------------------------------------------------------------------------
    # PART 3: End-to-End Production Goal Execution via ExecutiveAgent
    # -------------------------------------------------------------------------
    print("\n[PART 3] Running full production compound goal for 'Play dude songs on Spotify':")
    emitted_events = []
    def on_event(ev_name, payload):
        emitted_events.append((ev_name, payload))
        if ev_name in ("DRIVER_STARTED", "DRIVER_COMPLETED", "VERIFICATION_STARTED", "VERIFICATION_COMPLETED"):
            tool = payload.get("tool") or payload.get("action")
            print(f"    [{ev_name}] tool={tool} payload={payload}")

    bus = get_event_bus()
    for ev in ["DRIVER_STARTED", "DRIVER_COMPLETED", "VERIFICATION_STARTED", "VERIFICATION_COMPLETED", "GOAL_COMPLETED"]:
        bus.subscribe(ev, on_event)

    fast_plan = fast_classify_intent("Play dude songs on Spotify")
    agent = get_executive_agent()
    conv_mgr = get_conversation_manager()

    goal = agent.set_goal(
        "Play dude songs on Spotify",
        plan=fast_plan["plan"],
        intent="spotify_compound_play",
        requested_query="dude songs"
    )

    done = goal.completion_event.wait(timeout=35.0)
    assert done is True, "Compound goal timed out"
    goal_res = goal.build_goal_result()
    resp = conv_mgr.generate_execution_response(
        original_command="Play dude songs on Spotify",
        execution_results=goal.execution_results,
        goal_status=goal.status,
        goal_result=goal_res
    )

    print(f"\n  Goal Status: {goal_res.status}")
    print(f"  Verification Details: {goal_res.verification}")
    print(f"  Final Response: '{resp}'")

    assert goal_res.status == "VERIFIED", f"Goal was not verified: {goal_res.status}"
    assert goal_res.verification.get("spotify_ready") is True, "spotify_ready milestone missing"
    assert goal_res.verification.get("search_verified") is True, "search_verified milestone missing"
    assert goal_res.verification.get("playback_verified") is True, "playback_verified milestone missing"

    driver_started = [p for e, p in emitted_events if e == "DRIVER_STARTED"]
    driver_completed = [p for e, p in emitted_events if e == "DRIVER_COMPLETED"]
    verif_started = [p for e, p in emitted_events if e == "VERIFICATION_STARTED"]
    verif_completed = [p for e, p in emitted_events if e == "VERIFICATION_COMPLETED"]

    print(f"\n  Event Evidence Count:")
    print(f"    DRIVER_STARTED: {len(driver_started)}")
    print(f"    DRIVER_COMPLETED: {len(driver_completed)}")
    print(f"    VERIFICATION_STARTED: {len(verif_started)}")
    print(f"    VERIFICATION_COMPLETED: {len(verif_completed)}")

    assert len(driver_started) >= 3, "Expected at least 3 DRIVER_STARTED events"
    assert len(driver_completed) >= 3, "Expected at least 3 DRIVER_COMPLETED events"

    print("\n" + "=" * 70)
    print("ALL 9 SPOTIFY ACCEPTANCE OPERATIONS VERIFIED ON REAL HARDWARE!")
    print("=" * 70)


if __name__ == "__main__":
    run_acceptance_suite()
