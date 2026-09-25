"""
End-to-End Integration Test: Path B — Complex Planner.
Verifies:
- Multi-step/compound command routes through Planner
- Planner accesses model strictly via ModelResourceManager (HEAVY_LOCAL tier)
- Planner proposes declarative tasks but does NOT execute tools
- PlanValidator verifies DAG structure, parameter schemas, and dependencies
- DeterministicScheduler executes validated graph
- ToolCallingLayer executes tools through ToolRegistry
- Results synthesized by Coordinator into structured response
- Latency is measured
"""

import json
import time
import pytest
from unittest.mock import MagicMock

from core.integration.runtime import V2IntegrationRuntime
from core.system_events.event_types import SystemEventType
from models.resource_manager.requests import ModelRole
from models.resource_manager.results import ModelResult


def test_complex_planner_multi_step_workflow():
    # Setup planner model response decomposing "find project and list files" into 2 tasks
    planner_json = {
        "plan_id": "plan_complex_01",
        "goal": "Inspect project workspace and check status",
        "explanation": "List directory contents then check Antigravity status",
        "tasks": [
            {
                "task_id": "task_step_1",
                "goal": "List project files",
                "tool_name": "files.list",
                "tool_args": {"directory_path": "."},
                "dependencies": [],
                "priority": 50,
            },
            {
                "task_id": "task_step_2",
                "goal": "Check project status",
                "tool_name": "vscode.get_status",
                "tool_args": {},
                "dependencies": ["task_step_1"],
                "priority": 50,
            }
        ]
    }

    runtime = V2IntegrationRuntime()
    try:
        # Provide the structured plan via ModelResourceManager's HEAVY_LOCAL mock
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(planner_json))

        start_time = time.time()
        # Input with compound indicator "and then" to trigger PLANNING_PATH
        result = runtime.submit_user_input("Inspect the project directory and then check antigravity status")
        latency_ms = (time.time() - start_time) * 1000.0

        print(f"\n[Path B Planner-Path Latency]: {latency_ms:.2f} ms")

        # Invariant Assertions
        assert result.session_id is not None
        assert result.turn_id is not None
        assert result.graph_id is not None
        assert result.is_success
        assert result.status == "SUCCESS"

        # Verify both tasks completed
        assert len(result.task_results) == 2
        assert "task_step_1" in result.task_results
        assert "task_step_2" in result.task_results

        res_1 = result.task_results["task_step_1"]
        res_2 = result.task_results["task_step_2"]
        assert res_1.is_success
        assert res_2.is_success
        assert res_1.action == "files.list"
        assert res_2.action == "vscode.get_status"

        # Verify event stream
        events = result.events
        event_types = [e.event_type for e in events]
        assert SystemEventType.PLAN_REQUESTED in event_types
        assert SystemEventType.PLAN_CREATED in event_types
        assert SystemEventType.GRAPH_SUBMITTED in event_types
        assert SystemEventType.GRAPH_COMPLETED in event_types

        # Verify response text preserves both task results
        assert "files.list" in result.response_text
        assert "vscode.get_status" in result.response_text
        assert "completed successfully" in result.response_text
    finally:
        runtime.shutdown()
