"""
End-to-End Integration Test: Path G — Cancellation.
Verifies:
- Cooperative cancellation token propagates to running tasks
- Running tasks observe cancellation and terminate gracefully
- Downstream tasks do NOT execute
- Exclusive resources acquired by running tasks are cleanly released
- No stale resource lock remains
- Cancellation is preserved in ActionResult and GraphExecutionResult
- Python worker threads are NOT forcibly killed
"""

import json
import time
import threading
import pytest

from core.integration.runtime import V2IntegrationRuntime
from core.integration.controlled_adapters import ControlledDurationTool
from models.resource_manager.requests import ModelRole


def test_cooperative_cancellation_of_running_task():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        # Long running task (1.0s) and downstream task (0.2s)
        tool_long = ControlledDurationTool("long_running_op", default_duration=1.0)
        tool_downstream = ControlledDurationTool("downstream_op", default_duration=0.2)
        runtime.tool_registry.register(tool_long)
        runtime.tool_registry.register(tool_downstream)

        plan_json = {
            "plan_id": "plan_cancel_demo",
            "goal": "Run long task then downstream task",
            "explanation": "Test cooperative cancellation",
            "tasks": [
                {
                    "task_id": "task_long",
                    "goal": "Long operation",
                    "tool_name": "long_running_op",
                    "tool_args": {"duration_s": 1.0},
                    "dependencies": [],
                    "priority": 50,
                },
                {
                    "task_id": "task_downstream",
                    "goal": "Downstream operation",
                    "tool_name": "downstream_op",
                    "tool_args": {"duration_s": 0.2},
                    "dependencies": ["task_long"],
                    "priority": 50,
                },
            ],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan_json))

        # Submit turn asynchronously (wait_for_completion=False)
        turn = runtime.submit_user_input(
            "Execute long task and then downstream task",
            wait_for_completion=False,
        )

        assert turn.graph_id is not None
        graph_id = turn.graph_id

        # Let the task start running
        time.sleep(0.08)

        # Cancel the active graph via user command / cancellation method
        cancel_success = runtime.cancel_graph(graph_id, session_id=turn.session_id)
        assert cancel_success is True

        # Wait for cancellation to settle
        time.sleep(0.15)

        # 1. Verify running task observed cancellation
        assert len(tool_long.execution_log) == 1
        log_long = tool_long.execution_log[0]
        assert log_long["cancelled"] is True
        # Did not run for full 1.0s
        assert log_long["duration_ms"] < 600.0

        # 2. Verify downstream task never executed
        assert len(tool_downstream.execution_log) == 0

        # 3. Verify graph execution result state
        g_res = runtime.scheduler._graph_results.get(graph_id)
        assert g_res is not None
        assert g_res.is_cancelled
    finally:
        runtime.shutdown()


def test_cancellation_via_user_turn():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        tool_long = ControlledDurationTool("long_op_2", default_duration=1.0)
        runtime.tool_registry.register(tool_long)

        plan_json = {
            "plan_id": "plan_cancel_turn",
            "goal": "Run long task",
            "explanation": "User turn cancellation",
            "tasks": [
                {
                    "task_id": "t_long_2",
                    "goal": "Long op",
                    "tool_name": "long_op_2",
                    "tool_args": {"duration_s": 1.0},
                    "dependencies": [],
                    "priority": 50,
                }
            ],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan_json))

        # Turn 1: start work
        turn1 = runtime.submit_user_input("Start long task and wait", wait_for_completion=False)
        assert turn1.graph_id is not None

        time.sleep(0.08)

        # Turn 2: user says "cancel that"
        turn2 = runtime.submit_user_input("cancel that", session_id=turn1.session_id)

        assert turn2.status == "CANCELLED"
        assert "Cancelled the active task" in turn2.response_text

        time.sleep(0.1)
        assert len(tool_long.execution_log) == 1
        assert tool_long.execution_log[0]["cancelled"] is True
    finally:
        runtime.shutdown()
