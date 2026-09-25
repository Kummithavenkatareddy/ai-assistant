r"""
End-to-End Integration Test: Path D — Dependency DAG.
Verifies:
- Sequential dependency chain: A -> B -> C
  * Strict execution ordering: A finishes before B starts, B finishes before C starts
- Branch and merge DAG:
       A
      / \
     B   C
      \ /
       D
  * B and C execute concurrently with measured overlap
  * D executes only after both B and C complete
- Blocked dependency when upstream fails:
  * If upstream fails, downstream task is NOT scheduled (stays WAITING_FOR_DEPENDENCY or BLOCKED)
r"""

import json
import time
import pytest

from core.integration.runtime import V2IntegrationRuntime
from core.integration.controlled_adapters import ControlledDurationTool, ControlledFailingTool
from models.resource_manager.requests import ModelRole


def test_sequential_dependency_chain():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        tool_a = ControlledDurationTool("step_a", default_duration=0.08)
        tool_b = ControlledDurationTool("step_b", default_duration=0.08)
        tool_c = ControlledDurationTool("step_c", default_duration=0.08)
        for t in (tool_a, tool_b, tool_c):
            runtime.tool_registry.register(t)

        plan_json = {
            "plan_id": "plan_seq_chain",
            "goal": "Execute step A then B then C",
            "explanation": "Strict sequential chain",
            "tasks": [
                {"task_id": "t_a", "goal": "Step A", "tool_name": "step_a", "tool_args": {}, "dependencies": [], "priority": 50},
                {"task_id": "t_b", "goal": "Step B", "tool_name": "step_b", "tool_args": {}, "dependencies": ["t_a"], "priority": 50},
                {"task_id": "t_c", "goal": "Step C", "tool_name": "step_c", "tool_args": {}, "dependencies": ["t_b"], "priority": 50},
            ],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan_json))

        result = runtime.submit_user_input("First do step A, then step B, and after that step C")

        assert result.is_success
        assert len(result.task_results) == 3

        # Verify exact non-overlapping ordering
        log_a = tool_a.execution_log[0]
        log_b = tool_b.execution_log[0]
        log_c = tool_c.execution_log[0]

        end_a = log_a["end_time"]
        start_b = log_b["start_time"]
        end_b = log_b["end_time"]
        start_c = log_c["start_time"]

        assert start_b >= end_a - 0.005, f"Step B started ({start_b}) before Step A ended ({end_a})"
        assert start_c >= end_b - 0.005, f"Step C started ({start_c}) before Step B ended ({end_b})"
    finally:
        runtime.shutdown()


def test_branch_and_merge_dag():
    r"""
       A
      / \
     B   C
      \ /
       D
    r"""
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        tool_a = ControlledDurationTool("bm_a", default_duration=0.06)
        tool_b = ControlledDurationTool("bm_b", default_duration=0.12)
        tool_c = ControlledDurationTool("bm_c", default_duration=0.12)
        tool_d = ControlledDurationTool("bm_d", default_duration=0.06)
        for t in (tool_a, tool_b, tool_c, tool_d):
            runtime.tool_registry.register(t)

        plan_json = {
            "plan_id": "plan_branch_merge",
            "goal": "Execute branch and merge",
            "explanation": "A -> (B, C) -> D",
            "tasks": [
                {"task_id": "node_a", "goal": "A", "tool_name": "bm_a", "tool_args": {}, "dependencies": [], "priority": 50},
                {"task_id": "node_b", "goal": "B", "tool_name": "bm_b", "tool_args": {}, "dependencies": ["node_a"], "priority": 50},
                {"task_id": "node_c", "goal": "C", "tool_name": "bm_c", "tool_args": {}, "dependencies": ["node_a"], "priority": 50},
                {"task_id": "node_d", "goal": "D", "tool_name": "bm_d", "tool_args": {}, "dependencies": ["node_b", "node_c"], "priority": 50},
            ],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan_json))

        result = runtime.submit_user_input("Run branch and merge with A then B and C and then D")

        assert result.is_success
        assert len(result.task_results) == 4

        log_a = tool_a.execution_log[0]
        log_b = tool_b.execution_log[0]
        log_c = tool_c.execution_log[0]
        log_d = tool_d.execution_log[0]

        # 1. B and C started only after A completed
        assert log_b["start_time"] >= log_a["end_time"] - 0.005
        assert log_c["start_time"] >= log_a["end_time"] - 0.005

        # 2. B and C executed concurrently
        overlap_start = max(log_b["start_time"], log_c["start_time"])
        overlap_end = min(log_b["end_time"], log_c["end_time"])
        overlap_ms = max(0.0, overlap_end - overlap_start) * 1000.0
        print(f"\n[Branch/Merge] B & C Concurrent Overlap: {overlap_ms:.1f} ms")
        assert overlap_ms > 40.0, f"Expected B and C to overlap by >40ms, got {overlap_ms:.1f}ms"

        # 3. D started only after BOTH B and C completed
        max_bc_end = max(log_b["end_time"], log_c["end_time"])
        assert log_d["start_time"] >= max_bc_end - 0.005, f"D started before all dependencies completed"
    finally:
        runtime.shutdown()


def test_dependency_blocked_by_failure():
    """
    A (fails) -> B (should never execute)
    """
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        failing_a = ControlledFailingTool("failing_node_a", fail_times=999)
        tool_b = ControlledDurationTool("blocked_node_b", default_duration=0.1)
        runtime.tool_registry.register(failing_a)
        runtime.tool_registry.register(tool_b)

        plan_json = {
            "plan_id": "plan_blocked",
            "goal": "Run A and then B",
            "explanation": "A fails and blocks B",
            "tasks": [
                {"task_id": "t_fail", "goal": "Fail step", "tool_name": "failing_node_a", "tool_args": {}, "dependencies": [], "priority": 50},
                {"task_id": "t_blocked", "goal": "Blocked step", "tool_name": "blocked_node_b", "tool_args": {}, "dependencies": ["t_fail"], "priority": 50},
            ],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan_json))

        result = runtime.submit_user_input("Run failing step and then blocked step")

        # Overall result is FAILED
        assert result.is_failure
        # Step A failed
        assert "t_fail" in result.task_results
        assert result.task_results["t_fail"].is_failure

        # Step B was NEVER executed
        assert len(tool_b.execution_log) == 0
        assert "t_blocked" not in result.task_results or result.task_results["t_blocked"].is_failure
    finally:
        runtime.shutdown()
