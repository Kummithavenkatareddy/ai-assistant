"""
End-to-End Real Hardware Smoke Test for Spotify Execution & Verification.
Validates:
1. 'play dude songs'
2. 'play songs on spotify'
Exercises full chain:
TASK -> READY_TO_EXECUTE -> TOOL_REQUESTED -> TOOL_INVOKED -> EXECUTION_STARTED -> DRIVER_STARTED -> actual Spotify op -> DRIVER_COMPLETED -> VERIFICATION_STARTED -> actual state verification -> VERIFICATION_COMPLETED -> TASK_COMPLETED
And GoalResult verification + final authoritative response generation.
"""

import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.event_bus import get_event_bus
from core.executive_agent import get_executive_agent
from core.conversation_manager import get_conversation_manager
from execution.drivers.spotify.driver import SpotifyDriver

def run_hardware_smoke():
    print("=" * 70)
    print("STARTING REAL HARDWARE SMOKE TEST")
    print("=" * 70)

    # Track emitted events
    emitted_events = []
    def record_event(event_type, payload):
        emitted_events.append((event_type, payload))
        if event_type in ("DRIVER_STARTED", "DRIVER_COMPLETED", "VERIFICATION_STARTED", "VERIFICATION_COMPLETED", "STATE_CHANGE"):
            print(f"  [EVENT] {event_type}: {payload}")

    bus = get_event_bus()
    for ev in ["DRIVER_STARTED", "DRIVER_COMPLETED", "VERIFICATION_STARTED", "VERIFICATION_COMPLETED", "TASK_COMPLETED", "GOAL_COMPLETED", "STATE_CHANGE"]:
        bus.subscribe(ev, record_event)

    agent = get_executive_agent()
    conv_mgr = get_conversation_manager()

    # --- TEST 1: 'play dude songs' ---
    print("\n--- TEST 1: 'play dude songs' ---")
    plan1 = [
        {"action": "open_app", "target": "spotify", "parameters": {"target": "spotify"}},
        {"action": "spotify_search", "query": "dude songs", "parameters": {"query": "dude songs"}},
        {"action": "spotify_play", "query": "dude songs", "parameters": {"query": "dude songs"}}
    ]

    goal1 = agent.set_goal(
        "Play dude songs",
        plan=plan1,
        intent="spotify_compound_play",
        requested_query="dude songs"
    )

    print(f"Goal created: {goal1.goal_id}, intent={goal1.intent}, query={goal1.requested_query}")

    completed1 = goal1.completion_event.wait(timeout=35.0)
    print(f"Goal 1 Completed Event: {completed1}, status: {goal1.status}")
    goal_res1 = goal1.build_goal_result()
    resp1 = conv_mgr.generate_execution_response(
        original_command="play dude songs",
        execution_results=goal1.execution_results,
        goal_status=goal1.status,
        goal_result=goal_res1
    )

    print(f"Goal 1 Status: {goal_res1.status}")
    print(f"Goal 1 Verification Milestones: {goal_res1.verification}")
    print(f"Goal 1 Artifacts: {goal_res1.artifacts}")
    print(f"Goal 1 Final Response: '{resp1}'")

    driver_started_events = [p for e, p in emitted_events if e == "DRIVER_STARTED" or (e == "STATE_CHANGE" and p.get("state") == "DRIVER_STARTED")]
    driver_completed_events = [p for e, p in emitted_events if e == "DRIVER_COMPLETED" or (e == "STATE_CHANGE" and p.get("state") == "DRIVER_COMPLETED")]

    print(f"\nDriver Started Count: {len(driver_started_events)}")
    print(f"Driver Completed Count: {len(driver_completed_events)}")

    assert completed1 is True, "Goal 1 timed out"
    assert goal_res1.status == "VERIFIED", f"Goal 1 status not VERIFIED: {goal_res1.status}"
    assert goal_res1.verification.get("spotify_ready") is True
    assert goal_res1.verification.get("search_verified") is True
    assert goal_res1.verification.get("playback_verified") is True
    assert "dude songs" in resp1.lower() or "dude" in resp1.lower() or "playing" in resp1.lower()
    assert "playing" in resp1.lower()
    assert resp1 != "App opened."

    # --- TEST 2: 'play songs on spotify' ---
    print("\n--- TEST 2: 'play songs on spotify' ---")
    plan2 = [
        {"action": "open_app", "target": "spotify", "parameters": {"target": "spotify"}},
        {"action": "spotify_search", "query": "songs", "parameters": {"query": "songs"}},
        {"action": "spotify_play", "query": "songs", "parameters": {"query": "songs"}}
    ]

    goal2 = agent.set_goal(
        "Play songs on spotify",
        plan=plan2,
        intent="spotify_compound_play",
        requested_query="songs"
    )

    completed2 = goal2.completion_event.wait(timeout=20.0)
    print(f"Goal 2 Completed Event: {completed2}, status: {goal2.status}")
    goal_res2 = goal2.build_goal_result()
    resp2 = conv_mgr.generate_execution_response(
        original_command="play songs on spotify",
        execution_results=goal2.execution_results,
        goal_status=goal2.status,
        goal_result=goal_res2
    )

    print(f"Goal 2 Status: {goal_res2.status}")
    print(f"Goal 2 Verification Milestones: {goal_res2.verification}")
    print(f"Goal 2 Artifacts: {goal_res2.artifacts}")
    print(f"Goal 2 Final Response: '{resp2}'")

    assert completed2 is True, "Goal 2 timed out"
    assert goal_res2.status == "VERIFIED", f"Goal 2 status not VERIFIED: {goal_res2.status}"
    assert goal_res2.verification.get("spotify_ready") is True
    assert goal_res2.verification.get("search_verified") is True
    assert goal_res2.verification.get("playback_verified") is True
    assert "playing" in resp2.lower()
    assert resp2 != "App opened."

    print("\n" + "=" * 70)
    print("ALL REAL HARDWARE SMOKE TESTS PASSED WITH 100% VERIFICATION!")
    print("=" * 70)

if __name__ == "__main__":
    run_hardware_smoke()
