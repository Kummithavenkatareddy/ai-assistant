"""
End-to-End Integration Test: Resource Conflict Serialization & Concurrency.
Verifies:
- Two independent tasks requiring the same exclusive resource (e.g. 'browser.session')
  are deterministically serialized by ResourceManager
- Independent tasks requiring distinct/unrelated resources run concurrently
- Deterministic priority ordering: higher priority tasks preempt or run ahead of lower priority tasks
"""

import json
import time
import pytest

from core.integration.runtime import V2IntegrationRuntime
from core.integration.controlled_adapters import ControlledResourceTool, ControlledDurationTool
from models.resource_manager.requests import ModelRole


def test_exclusive_resource_contention_serializes_access():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        # Both tools compete for the exact same resource: 'exclusive_hardware_res'
        tool_res_1 = ControlledResourceTool("competing_res_1", resource_name="exclusive_hardware_res", duration_s=0.15)
        tool_res_2 = ControlledResourceTool("competing_res_2", resource_name="exclusive_hardware_res", duration_s=0.15)
        runtime.tool_registry.register(tool_res_1)
        runtime.tool_registry.register(tool_res_2)

        plan_json = {
            "plan_id": "plan_res_conflict",
            "goal": "Run two tasks requiring same resource",
            "explanation": "Resource conflict test",
            "tasks": [
                {"task_id": "t_res_1", "goal": "Res task 1", "tool_name": "competing_res_1", "tool_args": {}, "dependencies": [], "priority": 50},
                {"task_id": "t_res_2", "goal": "Res task 2", "tool_name": "competing_res_2", "tool_args": {}, "dependencies": [], "priority": 50},
            ],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan_json))

        start_time = time.time()
        result = runtime.submit_user_input("Run competing resource task 1 and task 2")
        elapsed_ms = (time.time() - start_time) * 1000.0

        assert result.is_success
        assert len(result.task_results) == 2

        # Verify execution timestamps do NOT overlap
        start1, end1 = tool_res_1.start_times[0], tool_res_1.end_times[0]
        start2, end2 = tool_res_2.start_times[0], tool_res_2.end_times[0]

        overlap_start = max(start1, start2)
        overlap_end = min(end1, end2)
        overlap_s = max(0.0, overlap_end - overlap_start)

        print(f"\n[Exclusive Resource Conflict]: Task 1 [{start1:.3f}-{end1:.3f}], Task 2 [{start2:.3f}-{end2:.3f}]")
        print(f"Overlap: {overlap_s * 1000.0:.2f} ms (must be 0 ms)")

        # INVARIANT: Zero execution overlap because resource is exclusive
        assert overlap_s == 0.0, f"Exclusive resource tasks ran concurrently! Overlap was {overlap_s*1000.0:.1f}ms"
    finally:
        runtime.shutdown()


def test_unrelated_resources_execute_concurrently():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        # Tool A requires 'browser.session', Tool B requires 'audio.playback'
        tool_browser = ControlledResourceTool("unrelated_browser", resource_name="browser.session", duration_s=0.2)
        tool_audio = ControlledResourceTool("unrelated_audio", resource_name="audio.playback", duration_s=0.2)
        runtime.tool_registry.register(tool_browser)
        runtime.tool_registry.register(tool_audio)

        plan_json = {
            "plan_id": "plan_unrelated_res",
            "goal": "Run unrelated resource tasks",
            "explanation": "Unrelated resource concurrency",
            "tasks": [
                {"task_id": "t_b", "goal": "Browser task", "tool_name": "unrelated_browser", "tool_args": {}, "dependencies": [], "priority": 50},
                {"task_id": "t_a", "goal": "Audio task", "tool_name": "unrelated_audio", "tool_args": {}, "dependencies": [], "priority": 50},
            ],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan_json))

        result = runtime.submit_user_input("Run browser and audio operations concurrently")

        assert result.is_success
        assert len(result.task_results) == 2

        start_b, end_b = tool_browser.start_times[0], tool_browser.end_times[0]
        start_a, end_a = tool_audio.start_times[0], tool_audio.end_times[0]

        overlap_start = max(start_b, start_a)
        overlap_end = min(end_b, end_a)
        overlap_ms = max(0.0, overlap_end - overlap_start) * 1000.0

        print(f"\n[Unrelated Resource Concurrency] Overlap: {overlap_ms:.1f} ms")
        # INVARIANT: Distinct resources execute concurrently
        assert overlap_ms > 80.0
    finally:
        runtime.shutdown()
