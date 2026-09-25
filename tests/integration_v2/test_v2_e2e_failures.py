"""
End-to-End Integration Test: Path E — Separate Results for Multiple Commands & Failure Isolation.
Verifies:
- Multiple command execution preserves individual task results independently
- Partial failure isolation: when Task A succeeds and Task B fails, A remains COMPLETED, B is FAILED
- The graph is NOT collapsed into a generic "everything failed"
- Response accurately communicates both successful and failed tasks independently
- Retryable failures: retries occur according to tool RetryPolicy; retry count is tracked
- Non-retryable failures: stop immediately without retries
"""

import json
import time
import pytest

from core.integration.runtime import V2IntegrationRuntime
from core.integration.controlled_adapters import ControlledDurationTool, ControlledFailingTool
from models.resource_manager.requests import ModelRole


def test_partial_failure_isolation_separate_results():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        # Tool A succeeds, Tool B fails
        tool_a = ControlledDurationTool("task_success_op", default_duration=0.05)
        tool_b = ControlledFailingTool("task_failing_op", error_message="Database connection refused", fail_times=999)
        runtime.tool_registry.register(tool_a)
        runtime.tool_registry.register(tool_b)

        plan_json = {
            "plan_id": "plan_partial_fail",
            "goal": "Run success op and failing op",
            "explanation": "Independent tasks with mixed outcome",
            "tasks": [
                {"task_id": "t_success", "goal": "Op A", "tool_name": "task_success_op", "tool_args": {}, "dependencies": [], "priority": 50},
                {"task_id": "t_failure", "goal": "Op B", "tool_name": "task_failing_op", "tool_args": {}, "dependencies": [], "priority": 50},
            ],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan_json))

        result = runtime.submit_user_input("Run success op and failing op simultaneously")

        # Invariant: Status reflects partial failure
        assert result.status == "FAILED"
        assert len(result.task_results) == 2

        # Task A is COMPLETED / SUCCESS
        res_a = result.task_results["t_success"]
        assert res_a.is_success
        assert not res_a.is_failure
        assert "task_success_op" in res_a.action

        # Task B is FAILED
        res_b = result.task_results["t_failure"]
        assert res_b.is_failure
        assert not res_b.is_success
        assert "Database connection refused" in res_b.failure_reason

        # Coordinator response text communicates both outcomes independently
        assert "task_success_op: completed successfully" in result.response_text
        assert "task_failing_op: failed" in result.response_text
        assert "Database connection refused" in result.response_text
    finally:
        runtime.shutdown()


def test_retryable_failure_recovers_after_retry():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        # Fails once then succeeds on retry 2
        recovering_tool = ControlledFailingTool(
            "recovering_op",
            error_message="Transient network glitch",
            error_type="NetworkError",
            fail_times=1,
            max_retries=2,
        )
        runtime.tool_registry.register(recovering_tool)

        plan_json = {
            "plan_id": "plan_retryable",
            "goal": "Run retryable operation",
            "explanation": "Tool recovers on retry",
            "tasks": [
                {
                    "task_id": "t_rec",
                    "goal": "Retryable op",
                    "tool_name": "recovering_op",
                    "tool_args": {},
                    "dependencies": [],
                    "priority": 50,
                    "retry_policy": {"max_retries": 2, "backoff_s": 0.05},
                }
            ],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan_json))

        result = runtime.submit_user_input("Run retryable op and recover")

        assert result.is_success
        assert len(result.task_results) == 1
        res = result.task_results["t_rec"]
        assert res.is_success
        # Verify tool was called more than once
        assert recovering_tool.call_count == 2
    finally:
        runtime.shutdown()


def test_non_retryable_failure_fails_immediately():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        # Non-retryable error (max_retries=0)
        unrecoverable_tool = ControlledFailingTool(
            "non_retryable_op",
            error_message="Authentication failed: invalid token",
            error_type="AuthenticationError",
            fail_times=999,
            max_retries=0,
        )
        runtime.tool_registry.register(unrecoverable_tool)

        plan_json = {
            "plan_id": "plan_no_retry",
            "goal": "Run non-retryable operation",
            "explanation": "Fatal auth failure",
            "tasks": [
                {
                    "task_id": "t_fatal",
                    "goal": "Fatal op",
                    "tool_name": "non_retryable_op",
                    "tool_args": {},
                    "dependencies": [],
                    "priority": 50,
                    "retry_policy": {"max_retries": 0},
                }
            ],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan_json))

        result = runtime.submit_user_input("Run fatal op and fail")

        assert result.is_failure
        assert unrecoverable_tool.call_count == 1
        assert "Authentication failed" in result.task_results["t_fatal"].failure_reason
    finally:
        runtime.shutdown()
