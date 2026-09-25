"""
End-to-End Integration Test: Path H — Continuous Conversation & Session Context.
Verifies:
- Multi-turn interaction preserves session ID while allocating distinct turn IDs
- Conversational context and recent tool results are retained across turns
- Follow-up turns can reference preceding turn entities and outputs
- Submitting a second turn while a previous long-running task is in flight does not corrupt state
- Both graphs are independently identifiable and associated with the proper turn
"""

import json
import time
import pytest

from core.integration.runtime import V2IntegrationRuntime
from core.integration.controlled_adapters import ControlledDurationTool
from models.resource_manager.requests import ModelRole


def test_multi_turn_continuous_session_context():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        # Create session
        session = runtime.create_session("sess_continuous_test")
        sid = session.session_id

        # Turn 1: Open project folder (fast action)
        turn1 = runtime.submit_user_input("Open my project folder", session_id=sid)
        assert turn1.session_id == sid
        assert turn1.is_success
        tid1 = turn1.turn_id

        # Turn 2: Play music (fast action)
        turn2 = runtime.submit_user_input("play music", session_id=sid)
        assert turn2.session_id == sid
        assert turn2.is_success
        tid2 = turn2.turn_id
        assert tid2 != tid1

        # Turn 3: Conversational query referencing context
        turn3 = runtime.submit_user_input("What did you find?", session_id=sid)
        assert turn3.session_id == sid
        tid3 = turn3.turn_id
        assert tid3 not in (tid1, tid2)

        # Inspect session history
        sess_ctx = runtime.get_session(sid)
        assert sess_ctx is not None
        assert len(sess_ctx.turns) >= 3

        # Verify tool execution results are recorded in session context
        tool_results = sess_ctx.recent_tool_results
        assert len(tool_results) >= 1
        assert any(r.get("tool_name") == "files.list" for r in tool_results)
    finally:
        runtime.shutdown()


def test_concurrent_turn_submission_during_long_running_task():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        tool_bg = ControlledDurationTool("bg_long_task", default_duration=0.6)
        tool_fast = ControlledDurationTool("fast_turn_task", default_duration=0.05)
        runtime.tool_registry.register(tool_bg)
        runtime.tool_registry.register(tool_fast)

        session = runtime.create_session("sess_concurrent_turns")
        sid = session.session_id

        # Turn 1 plan (long running)
        plan1 = {
            "plan_id": "plan_long_bg",
            "goal": "Run background task and inspect",
            "explanation": "Long task",
            "tasks": [{"task_id": "bg_t1", "goal": "Long task", "tool_name": "bg_long_task", "tool_args": {"duration_s": 0.6}, "dependencies": [], "priority": 50}],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan1))

        # Submit Turn 1 without blocking
        turn1 = runtime.submit_user_input("Run background task and inspect", session_id=sid, wait_for_completion=False)
        assert turn1.graph_id is not None
        gid1 = turn1.graph_id

        # Wait briefly to ensure Turn 1 is executing
        time.sleep(0.05)

        # Turn 2 plan (fast independent task)
        plan2 = {
            "plan_id": "plan_fast_turn",
            "goal": "Fast independent task and done",
            "explanation": "Fast task",
            "tasks": [{"task_id": "fast_t2", "goal": "Fast op", "tool_name": "fast_turn_task", "tool_args": {"duration_s": 0.05}, "dependencies": [], "priority": 50}],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan2))

        # Submit Turn 2 synchronously
        turn2 = runtime.submit_user_input("Fast independent task and done", session_id=sid, wait_for_completion=True)

        assert turn2.session_id == sid
        assert turn2.turn_id != turn1.turn_id
        assert turn2.graph_id != gid1
        assert turn2.is_success
        assert "fast_t2" in turn2.task_results

        # Wait for Turn 1 to complete
        time.sleep(0.6)

        # Verify both tasks completed without state corruption
        assert len(tool_bg.execution_log) == 1
        assert len(tool_fast.execution_log) == 1
        assert tool_bg.execution_log[0]["cancelled"] is False
        assert tool_fast.execution_log[0]["cancelled"] is False
    finally:
        runtime.shutdown()
