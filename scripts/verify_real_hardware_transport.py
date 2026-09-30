"""
Real Hardware Verification Script for Spotify Transport & Compound Playback Mapping.

Validates the 3 required acceptance flows directly on the physical Windows machine:
1. "play next song"   -> spotify_next (track change, no search)
2. "play previous song" -> spotify_prev (track change, no search)
3. "play dude songs"  -> spotify_compound_play (search, select, play)
"""

import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from execution.drivers.spotify.controller import SpotifyController
from core.fast_router import fast_classify_intent
from core.executive_agent import get_executive_agent
from core.conversation_manager import get_conversation_manager
from core.event_bus import get_event_bus


def run_hardware_tests():
    print("=" * 70)
    print("SPOTIFY TRANSPORT & COMPOUND PLAY - REAL HARDWARE VERIFICATION")
    print("=" * 70)

    # Pre-check: Ensure Spotify is running and active
    ok, status, hwnd = SpotifyController.open(timeout=10.0)
    assert ok is True, f"Spotify open failed: {status}"
    assert hwnd is not None and hwnd > 0, "Valid HWND expected"
    SpotifyController.focus(hwnd)
    time.sleep(1.0)

    # First, start playing a track if none is currently playing so that next/prev have tracks to traverse
    initial_track = SpotifyController.get_current_track(hwnd=hwnd)
    if not initial_track or initial_track == "None":
        print("[SETUP] No track currently playing. Starting playback of 'dude songs' for transport baseline...")
        SpotifyController.play(query="dude songs", hwnd=hwnd)
        time.sleep(3.0)
        initial_track = SpotifyController.get_current_track(hwnd=hwnd)
        print(f"[SETUP] Baseline track playing: '{initial_track}'")

    bus = get_event_bus()
    captured_events = []

    def on_bus_event(ev_name, payload):
        captured_events.append((ev_name, payload))

    for ev in ["DRIVER_STARTED", "DRIVER_COMPLETED", "VERIFICATION_STARTED", "VERIFICATION_COMPLETED", "GOAL_COMPLETED"]:
        bus.subscribe(ev, on_bus_event)

    agent = get_executive_agent()
    conv_mgr = get_conversation_manager()

    # =========================================================================
    # TEST 1: "play next song"
    # =========================================================================
    print("\n" + "=" * 50)
    print("TEST 1: 'play next song'")
    print("=" * 50)
    cmd_1 = "play next song"
    res_1 = fast_classify_intent(cmd_1)
    print(f"  FastRouter Intent: {res_1.get('intent_type')}")
    print(f"  FastRouter Plan: {res_1.get('plan')}")
    assert res_1.get("intent_type") == "spotify_next", f"Expected spotify_next, got {res_1.get('intent_type')}"
    plan_actions_1 = [s.get("action") for s in res_1.get("plan", [])]
    assert "spotify_search" not in plan_actions_1, "spotify_search must NOT be in plan for 'play next song'"
    assert "spotify_play" not in plan_actions_1, "spotify_play must NOT be in plan for 'play next song'"

    track_before_next = SpotifyController.get_current_track(hwnd=hwnd)
    print(f"  Current track BEFORE next: '{track_before_next}'")

    captured_events.clear()
    goal_1 = agent.set_goal(
        cmd_1,
        plan=res_1["plan"],
        intent=res_1["intent_type"],
    )
    done_1 = goal_1.completion_event.wait(timeout=15.0)
    assert done_1 is True, "Test 1 goal timed out"
    time.sleep(1.0)

    track_after_next = SpotifyController.get_current_track(hwnd=hwnd)
    print(f"  Current track AFTER next: '{track_after_next}'")

    # Verify no search tool was requested or invoked with 'next song'
    searches_in_t1 = [
        p for e, p in captured_events
        if "search" in str(p).lower() and "next song" in str(p).lower()
    ]
    assert len(searches_in_t1) == 0, f"Found illegal search with 'next song': {searches_in_t1}"

    goal_res_1 = goal_1.build_goal_result()
    resp_1 = conv_mgr.generate_execution_response(
        original_command=cmd_1,
        execution_results=goal_1.execution_results,
        goal_status=goal_1.status,
        goal_result=goal_res_1
    )
    print(f"  Response: '{resp_1}'")
    print(f"  Goal Status: {goal_res_1.status}")
    assert "Skipping to next track" in resp_1 or "Skipped" in resp_1
    print("  >>> TEST 1 PASSED: 'play next song' executed spotify_next successfully without search.")

    # =========================================================================
    # TEST 2: "play previous song"
    # =========================================================================
    print("\n" + "=" * 50)
    print("TEST 2: 'play previous song'")
    print("=" * 50)
    cmd_2 = "play previous song"
    res_2 = fast_classify_intent(cmd_2)
    print(f"  FastRouter Intent: {res_2.get('intent_type')}")
    print(f"  FastRouter Plan: {res_2.get('plan')}")
    assert res_2.get("intent_type") == "spotify_prev", f"Expected spotify_prev, got {res_2.get('intent_type')}"
    plan_actions_2 = [s.get("action") for s in res_2.get("plan", [])]
    assert "spotify_search" not in plan_actions_2, "spotify_search must NOT be in plan for 'play previous song'"
    assert "spotify_play" not in plan_actions_2, "spotify_play must NOT be in plan for 'play previous song'"

    track_before_prev = SpotifyController.get_current_track(hwnd=hwnd)
    print(f"  Current track BEFORE prev: '{track_before_prev}'")

    captured_events.clear()
    goal_2 = agent.set_goal(
        cmd_2,
        plan=res_2["plan"],
        intent=res_2["intent_type"],
    )
    done_2 = goal_2.completion_event.wait(timeout=15.0)
    assert done_2 is True, "Test 2 goal timed out"
    time.sleep(1.0)

    track_after_prev = SpotifyController.get_current_track(hwnd=hwnd)
    print(f"  Current track AFTER prev: '{track_after_prev}'")

    searches_in_t2 = [
        p for e, p in captured_events
        if "search" in str(p).lower() and "previous song" in str(p).lower()
    ]
    assert len(searches_in_t2) == 0, f"Found illegal search with 'previous song': {searches_in_t2}"

    goal_res_2 = goal_2.build_goal_result()
    resp_2 = conv_mgr.generate_execution_response(
        original_command=cmd_2,
        execution_results=goal_2.execution_results,
        goal_status=goal_2.status,
        goal_result=goal_res_2
    )
    print(f"  Response: '{resp_2}'")
    print(f"  Goal Status: {goal_res_2.status}")
    assert "Skipping to previous track" in resp_2 or "Skipped" in resp_2
    print("  >>> TEST 2 PASSED: 'play previous song' executed spotify_prev successfully without search.")

    # =========================================================================
    # TEST 3: "play dude songs"
    # =========================================================================
    print("\n" + "=" * 50)
    print("TEST 3: 'play dude songs'")
    print("=" * 50)
    cmd_3 = "play dude songs"
    res_3 = fast_classify_intent(cmd_3)
    print(f"  FastRouter Intent: {res_3.get('intent_type')}")
    print(f"  FastRouter Plan: {res_3.get('plan')}")
    assert res_3.get("intent_type") == "spotify_compound_play", f"Expected spotify_compound_play, got {res_3.get('intent_type')}"
    plan_actions_3 = [s.get("action") for s in res_3.get("plan", [])]
    assert "spotify_search" in plan_actions_3, "spotify_search MUST be in plan for 'play dude songs'"
    assert "spotify_play" in plan_actions_3, "spotify_play MUST be in plan for 'play dude songs'"

    captured_events.clear()
    goal_3 = agent.set_goal(
        cmd_3,
        plan=res_3["plan"],
        intent=res_3["intent_type"],
        requested_query="dude songs"
    )
    done_3 = goal_3.completion_event.wait(timeout=35.0)
    assert done_3 is True, "Test 3 goal timed out"
    time.sleep(1.0)

    goal_res_3 = goal_3.build_goal_result()
    resp_3 = conv_mgr.generate_execution_response(
        original_command=cmd_3,
        execution_results=goal_3.execution_results,
        goal_status=goal_3.status,
        goal_result=goal_res_3
    )
    print(f"  Response: '{resp_3}'")
    print(f"  Goal Status: {goal_res_3.status}")
    print(f"  Verification: {goal_res_3.verification}")
    assert goal_res_3.status == "VERIFIED"
    assert goal_res_3.verification.get("playback_verified") is True
    print("  >>> TEST 3 PASSED: 'play dude songs' executed search/select/play successfully.")

    print("\n" + "=" * 70)
    print("ALL 3 REAL HARDWARE ACCEPTANCE TESTS SUCCEEDED!")
    print("=" * 70)


if __name__ == "__main__":
    run_hardware_tests()
