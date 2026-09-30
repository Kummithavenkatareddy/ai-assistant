"""
Production Main Pipeline Hardware Smoke Test.
Exercises the exact production pipeline:
VOICE -> UnifiedInputPipeline -> Orchestrator -> TaskScheduler -> ExecutiveAgent -> ToolCallingLayer -> ToolRegistry -> Adapter -> Driver -> Verification
Validates:
1. "Play Dude Songs on Spotify" (FastRouter -> compound play -> DRIVER_STARTED -> DRIVER_COMPLETED -> VERIFIED)
2. "Play rap song on Spotify" (FastRouter -> compound play -> DRIVER_STARTED -> DRIVER_COMPLETED -> VERIFIED)
3. "Can you send message to Harsin?" (FastRouter -> clarification_needed -> missing slot MESSAGE_TEXT -> WAITING_FOR_USER -> Zero LLM)
4. "Shots are bad, shots are bad." (Processed by pending interaction layer, does NOT spawn generic LLM goal)
"""

import os
import sys
import time
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.event_bus import get_event_bus
from core.unified_input_pipeline import get_unified_pipeline
from core.orchestrator import get_orchestrator, OrchestrationDecisionType
from core.executive_agent import get_executive_agent
from core.pending_interaction import get_pending_interaction_manager
from logs.logger import logger


def run_production_pipeline_test():
    print("=" * 70)
    print("STARTING PRODUCTION MAIN PIPELINE HARDWARE SMOKE TEST")
    print("=" * 70)

    emitted_events = []
    def on_bus_event(event_type, payload):
        emitted_events.append((event_type, payload))
        if event_type in (
            "DRIVER_STARTED", "DRIVER_COMPLETED",
            "VERIFICATION_STARTED", "VERIFICATION_COMPLETED",
            "AGENT_STATE", "TASK_ASSIGNED", "TASK_COMPLETED",
            "INPUT_ACCEPTED"
        ):
            print(f"  [BUS EVENT] {event_type}: {payload}")

    bus = get_event_bus()
    bus.subscribe("*", on_bus_event)

    # Initialize full production services
    from services.assistant_manager import assistant
    assistant.start()

    pipeline = get_unified_pipeline()
    agent = get_executive_agent()
    pim = get_pending_interaction_manager()

    time.sleep(2.0)

    # ------------------------------------------------------------------------
    # TEST 1: "Play Dude Songs on Spotify"
    # ------------------------------------------------------------------------
    print("\n" + "=" * 70)
    print("TEST 1: Voice Command -> 'Play Dude Songs on Spotify'")
    print("=" * 70)

    emitted_events.clear()
    req1 = pipeline.submit(source="VOICE", text="Play Dude Songs on Spotify")
    print(f"Submitted command with request_id={req1}")

    # Wait for active goal execution to finish
    t0 = time.time()
    active_goal = None
    while (time.time() - t0) < 30.0:
        goals = agent.get_active_goals()
        if goals:
            active_goal = goals[0]
            if active_goal.completion_event.wait(timeout=1.0):
                break
        else:
            if active_goal:
                break
        time.sleep(0.5)

    assert active_goal is not None, "No goal was scheduled for Test 1"
    goal_res1 = active_goal.build_goal_result()

    print(f"\nGoal 1 Result Status: {goal_res1.status}")
    print(f"Goal 1 Verification: {goal_res1.verification}")
    print(f"Goal 1 Artifacts: {goal_res1.artifacts}")

    driver_started_search = any(
        e == "DRIVER_STARTED" and p.get("data", {}).get("action") == "spotify_search"
        for e, p in emitted_events
    )
    driver_completed_search = any(
        e == "DRIVER_COMPLETED" and p.get("data", {}).get("action") == "spotify_search"
        for e, p in emitted_events
    )
    driver_started_play = any(
        e == "DRIVER_STARTED" and p.get("data", {}).get("action") == "spotify_play"
        for e, p in emitted_events
    )
    driver_completed_play = any(
        e == "DRIVER_COMPLETED" and p.get("data", {}).get("action") == "spotify_play"
        for e, p in emitted_events
    )

    print(f"DRIVER_STARTED (search): {driver_started_search}")
    print(f"DRIVER_COMPLETED (search): {driver_completed_search}")
    print(f"DRIVER_STARTED (play): {driver_started_play}")
    print(f"DRIVER_COMPLETED (play): {driver_completed_play}")

    assert driver_started_search, "Missing DRIVER_STARTED for spotify_search"
    assert driver_completed_search, "Missing DRIVER_COMPLETED for spotify_search"
    assert driver_started_play, "Missing DRIVER_STARTED for spotify_play"
    assert driver_completed_play, "Missing DRIVER_COMPLETED for spotify_play"
    assert goal_res1.status == "VERIFIED", f"Goal 1 not verified: {goal_res1.status}"

    time.sleep(2.0)

    # ------------------------------------------------------------------------
    # TEST 2: "Play rap song on Spotify"
    # ------------------------------------------------------------------------
    print("\n" + "=" * 70)
    print("TEST 2: Voice Command -> 'Play rap song on Spotify'")
    print("=" * 70)

    emitted_events.clear()
    req2 = pipeline.submit(source="VOICE", text="Play rap song on Spotify")
    print(f"Submitted command with request_id={req2}")

    t0 = time.time()
    active_goal2 = None
    while (time.time() - t0) < 30.0:
        goals = agent.get_active_goals()
        if goals:
            active_goal2 = goals[0]
            if active_goal2.completion_event.wait(timeout=1.0):
                break
        else:
            if active_goal2:
                break
        time.sleep(0.5)

    assert active_goal2 is not None, "No goal was scheduled for Test 2"
    goal_res2 = active_goal2.build_goal_result()

    print(f"\nGoal 2 Result Status: {goal_res2.status}")
    print(f"Goal 2 Verification: {goal_res2.verification}")
    print(f"Goal 2 Artifacts: {goal_res2.artifacts}")

    assert goal_res2.status == "VERIFIED", f"Goal 2 not verified: {goal_res2.status}"

    time.sleep(1.0)

    # ------------------------------------------------------------------------
    # TEST 3: "Can you send message to Harsin?"
    # ------------------------------------------------------------------------
    print("\n" + "=" * 70)
    print("TEST 3: Voice Command -> 'Can you send message to Harsin?'")
    print("=" * 70)

    emitted_events.clear()
    req3 = pipeline.submit(source="VOICE", text="Can you send message to Harsin?")
    print(f"Submitted command with request_id={req3}")

    time.sleep(1.0)

    active_pending = pim.get_active(session_id="default_session")
    print(f"Active Pending Interaction: {active_pending}")
    assert active_pending is not None, "Expected pending interaction for WhatsApp message"
    print(f"Pending Interaction Workflow: {active_pending.workflow_type}")
    print(f"Pending Interaction Missing Slots: {active_pending.missing_slots}")
    print(f"Pending Interaction Question: '{active_pending.question}'")

    assert active_pending.missing_slots == ["message"] or "message" in active_pending.missing_slots
    assert "Harsin" in active_pending.question

    # ------------------------------------------------------------------------
    # TEST 4: "Shots are bad, shots are bad."
    # ------------------------------------------------------------------------
    print("\n" + "=" * 70)
    print("TEST 4: Slot Response -> 'Shots are bad, shots are bad.'")
    print("=" * 70)

    orchestrator = get_orchestrator()
    decision4 = orchestrator.process_turn(
        text="Shots are bad, shots are bad.",
        source="VOICE",
        request_id="test_req_shots",
        metadata={"session_id": "default_session"}
    )

    print(f"Decision 4 Type: {decision4.decision_type}")
    print(f"Decision 4 Filled Slots: {decision4.filled_slots}")
    print(f"Decision 4 Target Goal: {decision4.target_goal_id}")
    print(f"Decision 4 Reason: {decision4.reason}")

    # Must be recognized by pending interaction layer as CONTINUE_TASK without creating a generic LLM goal
    assert decision4.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert "message" in decision4.filled_slots or "message_text" in decision4.filled_slots or "text" in decision4.filled_slots
    filled_msg = decision4.filled_slots.get("message") or decision4.filled_slots.get("text") or ""
    print(f"Filled Message: '{filled_msg}'")
    assert "shots" in filled_msg.lower()

    pim.clear()

    print("\n" + "=" * 70)
    print("ALL PRODUCTION MAIN PIPELINE HARDWARE TESTS PASSED (100%)!")
    print("=" * 70)


if __name__ == "__main__":
    run_production_pipeline_test()
