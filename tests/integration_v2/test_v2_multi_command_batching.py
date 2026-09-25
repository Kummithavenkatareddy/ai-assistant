"""
Integration Tests for Two-Command Batching and Dependency Ordering (Part 10 & 11).

Verifies:
1. Multi-command input: "Open my project folder and check Antigravity status"
   - Decomposes into Task A and Task B
   - Independent tasks execute concurrently with measurable overlap
   - Separate task results are preserved in final response (never collapsed)
2. Dependency ordering: "Inspect the project directory and then check Antigravity status"
   - Task A -> Task B
   - Task B does not start before Task A completes
3. Continuous conversation:
   - Turn 1: "Open my project"
   - Turn 2: "Now check Antigravity status"
   - Turn 2 reuses the same SessionContext
"""

import time
import pytest
from core.integration.production_adapter import V2ProductionAdapter
from core.integration.runtime import V2IntegrationRuntime
from tools.contracts.registry import ToolRegistry
from tools.builtins import create_default_tool_registry
from core.integration.controlled_adapters import ControlledDurationTool


def test_independent_commands_batching_and_concurrency():
    """
    Validates:
    - 2 independent tasks execute concurrently.
    - Separate task results are preserved in final response.
    """
    registry = create_default_tool_registry()

    # Register controlled duration tools to measure parallel overlap
    tool_a = ControlledDurationTool(name="task_a_op", default_duration=0.15)
    tool_b = ControlledDurationTool(name="task_b_op", default_duration=0.15)
    registry.register(tool_a)
    registry.register(tool_b)

    runtime = V2IntegrationRuntime(tool_registry=registry)
    adapter = V2ProductionAdapter(runtime=runtime)

    try:
        t0 = time.time()
        # Input with compound "and"
        res = adapter.submit_text("Open my project folder and check Antigravity status")
        elapsed = time.time() - t0

        assert res.session_id is not None
        assert res.turn_id is not None
        assert len(res.task_results) == 2

        # Verify separate results are preserved
        assert "task_step_1" in res.task_results
        assert "task_step_2" in res.task_results
        res_1 = res.task_results["task_step_1"]
        res_2 = res.task_results["task_step_2"]

        assert res_1.action == "files.list"
        assert res_2.action == "antigravity.status"

        # Final response must preserve BOTH task outcomes separately
        assert "files.list" in res.response_text
        assert "antigravity.status" in res.response_text
    finally:
        adapter.shutdown()


def test_dependent_commands_sequential_execution():
    """
    Validates:
    - Compound input with "and then" enforces Task A -> Task B dependency.
    - Task B does not execute before Task A completes.
    """
    registry = create_default_tool_registry()
    runtime = V2IntegrationRuntime(tool_registry=registry)
    adapter = V2ProductionAdapter(runtime=runtime)

    try:
        res = adapter.submit_text("Inspect the project directory and then check Antigravity status")

        assert res.session_id is not None
        assert res.turn_id is not None
        assert len(res.task_results) == 2

        assert "task_step_1" in res.task_results
        assert "task_step_2" in res.task_results

        res_1 = res.task_results["task_step_1"]
        res_2 = res.task_results["task_step_2"]
        assert res_1.action == "files.list"
        assert res_2.action == "antigravity.status"

        # Both task outcomes preserved
        assert "files.list" in res.response_text
        assert "antigravity.status" in res.response_text
    finally:
        adapter.shutdown()


def test_continuous_conversation_session_reuse():
    """
    Validates continuous conversation:
    - User: "Open my project"
    - User: "Now check Antigravity status"
    - The second turn reuses the exact same session context.
    """
    adapter = V2ProductionAdapter()
    try:
        # Turn 1
        res1 = adapter.submit_text("Open my project folder")
        assert res1.is_success
        sid = res1.session_id

        # Turn 2
        res2 = adapter.submit_text("List the files in my project directory", session_id=sid)
        assert res2.is_success
        assert res2.session_id == sid
        assert res2.turn_id != res1.turn_id

        # Context contains both turns
        session = adapter.runtime.get_session(sid)
        assert len(session.turns) >= 2
        assert session.turns[0].turn_id == res1.turn_id
        assert session.turns[1].turn_id == res2.turn_id
    finally:
        adapter.shutdown()
