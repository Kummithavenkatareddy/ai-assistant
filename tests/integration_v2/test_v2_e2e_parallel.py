"""
End-to-End Integration Test: Path C — Two & Three Independent Commands in Parallel.
Verifies:
- Tasks with no mutual dependencies execute concurrently in DeterministicScheduler
- Measures:
  * sequential duration (A duration + B duration)
  * parallel duration (total wall clock time)
  * task start and end timestamps
  * overlap interval (actual concurrent execution window)
  * speedup factor
- Fails if execution is silently serialized
- Verifies both 2-task and 3-task parallel graphs
- Ensures separate ActionResults are preserved
"""

import json
import time
import pytest

from core.integration.runtime import V2IntegrationRuntime
from core.integration.controlled_adapters import ControlledDurationTool
from models.resource_manager.requests import ModelRole


def test_two_independent_tasks_execute_in_parallel():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        # Register two controlled duration tools (200ms each)
        tool_a = ControlledDurationTool("op_parallel_a", default_duration=0.2)
        tool_b = ControlledDurationTool("op_parallel_b", default_duration=0.2)
        runtime.tool_registry.register(tool_a)
        runtime.tool_registry.register(tool_b)

        # Plan with 2 independent tasks
        plan_json = {
            "plan_id": "plan_parallel_2",
            "goal": "Run operation A and operation B simultaneously",
            "explanation": "Independent parallel tasks",
            "tasks": [
                {
                    "task_id": "task_a",
                    "goal": "Execute op A",
                    "tool_name": "op_parallel_a",
                    "tool_args": {"duration_s": 0.2, "payload": "result_a"},
                    "dependencies": [],
                    "priority": 50,
                },
                {
                    "task_id": "task_b",
                    "goal": "Execute op B",
                    "tool_name": "op_parallel_b",
                    "tool_args": {"duration_s": 0.2, "payload": "result_b"},
                    "dependencies": [],
                    "priority": 50,
                },
            ],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan_json))

        start_wall = time.time()
        result = runtime.submit_user_input("Run operation A and operation B in parallel")
        end_wall = time.time()

        parallel_duration_ms = (end_wall - start_wall) * 1000.0

        # Assert graph completion
        assert result.is_success
        assert len(result.task_results) == 2
        assert "task_a" in result.task_results
        assert "task_b" in result.task_results

        res_a = result.task_results["task_a"]
        res_b = result.task_results["task_b"]
        assert res_a.is_success
        assert res_b.is_success

        # Retrieve exact recorded timestamps from controlled tools
        assert len(tool_a.execution_log) == 1
        assert len(tool_b.execution_log) == 1
        log_a = tool_a.execution_log[0]
        log_b = tool_b.execution_log[0]

        start_a, end_a = log_a["start_time"], log_a["end_time"]
        start_b, end_b = log_b["start_time"], log_b["end_time"]
        dur_a_ms = log_a["duration_ms"]
        dur_b_ms = log_b["duration_ms"]

        sequential_duration_ms = dur_a_ms + dur_b_ms

        # Calculate overlap interval: max(0, min(end_a, end_b) - max(start_a, start_b))
        overlap_start = max(start_a, start_b)
        overlap_end = min(end_a, end_b)
        overlap_duration_s = max(0.0, overlap_end - overlap_start)
        overlap_duration_ms = overlap_duration_s * 1000.0

        speedup = sequential_duration_ms / parallel_duration_ms if parallel_duration_ms > 0 else 1.0

        print(f"\n--- [Path C Parallel Measurements (2 Tasks)] ---")
        print(f"Sequential Duration: {sequential_duration_ms:.1f} ms")
        print(f"Parallel Wall Clock: {parallel_duration_ms:.1f} ms")
        print(f"Task A Interval:     [{start_a:.4f} -> {end_a:.4f}] ({dur_a_ms:.1f} ms)")
        print(f"Task B Interval:     [{start_b:.4f} -> {end_b:.4f}] ({dur_b_ms:.1f} ms)")
        print(f"Actual Overlap:      {overlap_duration_ms:.1f} ms")
        print(f"Observed Speedup:    {speedup:.2f}x")

        # INVARIANT: Tasks MUST overlap in time (concurrent execution)
        assert overlap_duration_ms > 50.0, (
            f"Tasks failed to execute concurrently! Overlap was only {overlap_duration_ms:.1f}ms. "
            f"Expected overlap >= 50ms for 200ms independent tasks."
        )

        # Overlap ratio relative to single task duration
        assert overlap_duration_ms / min(dur_a_ms, dur_b_ms) > 0.5
    finally:
        runtime.shutdown()


def test_three_independent_tasks_execute_in_parallel():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        # Register 3 controlled duration tools (150ms each)
        tool_1 = ControlledDurationTool("op_par_1", default_duration=0.15)
        tool_2 = ControlledDurationTool("op_par_2", default_duration=0.15)
        tool_3 = ControlledDurationTool("op_par_3", default_duration=0.15)
        for t in (tool_1, tool_2, tool_3):
            runtime.tool_registry.register(t)

        plan_json = {
            "plan_id": "plan_parallel_3",
            "goal": "Execute three independent tasks",
            "explanation": "3 concurrent tasks",
            "tasks": [
                {"task_id": "t1", "goal": "Op 1", "tool_name": "op_par_1", "tool_args": {}, "dependencies": [], "priority": 50},
                {"task_id": "t2", "goal": "Op 2", "tool_name": "op_par_2", "tool_args": {}, "dependencies": [], "priority": 50},
                {"task_id": "t3", "goal": "Op 3", "tool_name": "op_par_3", "tool_args": {}, "dependencies": [], "priority": 50},
            ],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan_json))

        start_wall = time.time()
        result = runtime.submit_user_input("Run op 1 and op 2 and op 3 simultaneously in parallel")
        end_wall = time.time()

        wall_duration_ms = (end_wall - start_wall) * 1000.0

        assert result.is_success
        assert len(result.task_results) == 3

        seq_dur = sum(t.execution_log[0]["duration_ms"] for t in (tool_1, tool_2, tool_3))
        print(f"\n--- [Path C Parallel Measurements (3 Tasks)] ---")
        print(f"Sequential Duration: {seq_dur:.1f} ms")
        print(f"Parallel Wall Clock: {wall_duration_ms:.1f} ms")
        print(f"Observed Speedup:    {(seq_dur / wall_duration_ms):.2f}x")

        # In 3-task parallel execution, wall clock should be significantly lower than sequential (e.g. < 60% of sequential)
        assert wall_duration_ms < (seq_dur * 0.7)
    finally:
        runtime.shutdown()
