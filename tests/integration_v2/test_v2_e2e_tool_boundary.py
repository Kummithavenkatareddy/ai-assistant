"""
End-to-End Integration Test: Path J — Tool-Calling Boundary Enforcement.
Verifies:
- All tool executions pass strictly through ToolCallingLayer.execute_call()
- Scheduler, Planner, and Coordinator NEVER invoke tool adapters or external automation directly
- Verifies that all registered tools route through ToolRegistry and return canonical ActionResults
"""

import json
import pytest
from unittest.mock import MagicMock

from core.integration.runtime import V2IntegrationRuntime
from core.integration.controlled_adapters import ControlledDurationTool
from models.resource_manager.requests import ModelRole
from tools.calling_layer.request import ToolCallRequest


def test_tool_calling_boundary_strictly_enforced():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        tool = ControlledDurationTool("boundary_test_op", default_duration=0.02)
        runtime.tool_registry.register(tool)

        # Wrap ToolCallingLayer.execute_call with a spy
        real_execute_call = runtime.tool_calling_layer.execute_call
        spy_calls = []

        def execute_call_spy(request: ToolCallRequest, context=None):
            spy_calls.append(request)
            return real_execute_call(request, context)

        runtime.tool_calling_layer.execute_call = execute_call_spy

        plan_json = {
            "plan_id": "plan_boundary",
            "goal": "Verify tool calling boundary",
            "explanation": "Strict layer boundary verification",
            "tasks": [
                {
                    "task_id": "t_boundary",
                    "goal": "Test boundary",
                    "tool_name": "boundary_test_op",
                    "tool_args": {"payload": "verified_boundary"},
                    "dependencies": [],
                    "priority": 50,
                }
            ],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan_json))

        result = runtime.submit_user_input("Run boundary test op and finish")

        assert result.is_success
        assert len(result.task_results) == 1

        # INVARIANT: ToolCallingLayer.execute_call was invoked exactly once
        assert len(spy_calls) == 1
        req = spy_calls[0]
        assert req.tool_name == "boundary_test_op"
        assert req.arguments == {"payload": "verified_boundary"}

        # Verify tool log proves execution happened through the adapter
        assert len(tool.execution_log) == 1
        assert tool.execution_log[0]["payload"] == "verified_boundary"
    finally:
        runtime.shutdown()
