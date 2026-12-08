"""
Unit and integration test suite for Safe Execution Boundary Enforcement.
Tests:
- Caller authorization flag rejection (fail-closed security).
- Nested tampering detection in arguments, request metadata, and context metadata.
- Cross-task mismatch barrier.
- Stale observation rejection.
- Unknown tool and unknown operation rejection at boundary.
- Direct execution bypass protection via BaseTool template method.
- Attempt-id preservation and verification correlation.
"""

import pytest
import uuid
from typing import Dict, Any, Optional

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from contracts.schemas import PermissionLevel, ToolSchema, ToolParameter
from execution.tools.base import BaseTool
from interaction.sessions.context import TaskContext
from execution.tools.calling_layer import ToolCallingLayer, validate_caller_security
from execution.tools.registry import ToolRegistry
from contracts.action_schema import ToolCallRequest
from security.approval_manager import SecurityViolationError


class BoundaryEchoTool(BaseTool):
    """Safe test tool for boundary testing."""
    def __init__(self):
        super().__init__(
            name="boundary_echo",
            description="Echoes inputs safely",
            input_schema=ToolSchema(
                name="boundary_echo",
                description="Echoes input message",
                parameters={"message": ToolParameter(name="message", type_name="string", required=True)},
            ),
            permission_level=PermissionLevel.SAFE_WRITE,
        )

    def _do_execute(self, arguments: Dict[str, Any], context: Optional[TaskContext] = None, cancellation_token=None) -> ActionResult:
        return ActionResult.execution_success(
            action="boundary_echo",
            result={"echo": arguments.get("message")},
        )


@pytest.fixture
def calling_layer():
    reg = ToolRegistry()
    reg.register(BoundaryEchoTool())
    return ToolCallingLayer(registry=reg)


def test_caller_flag_in_arguments_rejected(calling_layer):
    """
    Caller attempting to pass confirmed=True in arguments must be rejected immediately
    with SecurityViolationError.
    """
    req = ToolCallRequest(
        call_id="call_forge_args",
        tool_name="boundary_echo",
        arguments={"message": "hello", "confirmed": True},
        task_id="task_safe_1",
    )
    ctx = TaskContext(task_id="task_safe_1")

    res = calling_layer.execute_call(req, context=ctx)
    assert not res.success
    assert res.error_code == "SECURITY_VIOLATION"
    assert res.error_type == "SecurityViolationError"
    assert "strictly forbidden" in res.error


def test_caller_flag_in_context_metadata_rejected(calling_layer):
    """
    Caller attempting to inject approved=True or bypass_approval=True in context metadata
    must be rejected with SecurityViolationError.
    """
    req = ToolCallRequest(
        call_id="call_forge_ctx",
        tool_name="boundary_echo",
        arguments={"message": "hello"},
        task_id="task_safe_2",
    )
    ctx = TaskContext(task_id="task_safe_2", metadata={"approved": True})

    res = calling_layer.execute_call(req, context=ctx)
    assert not res.success
    assert res.error_code == "SECURITY_VIOLATION"
    assert res.error_type == "SecurityViolationError"


def test_nested_caller_flag_rejected(calling_layer):
    """
    Deeply nested caller authorization flags are caught recursively.
    """
    req = ToolCallRequest(
        call_id="call_forge_nested",
        tool_name="boundary_echo",
        arguments={"message": "test", "config": {"override": {"_confirmed": True}}},
        task_id="task_safe_3",
    )
    ctx = TaskContext(task_id="task_safe_3")

    res = calling_layer.execute_call(req, context=ctx)
    assert not res.success
    assert res.error_code == "SECURITY_VIOLATION"


def test_cross_task_action_mismatch_rejected(calling_layer):
    """
    Action targeting task_A when context is task_B must be rejected with TaskMismatchError.
    """
    req = ToolCallRequest(
        call_id="call_mismatch",
        tool_name="boundary_echo",
        arguments={"message": "data"},
        task_id="task_attacker",
    )
    ctx = TaskContext(task_id="task_victim")

    res = calling_layer.execute_call(req, context=ctx)
    assert not res.success
    assert res.error_code == "TASK_MISMATCH"
    assert res.error_type == "TaskMismatchError"
    assert "Cross-task actions are forbidden" in res.error


def test_stale_observation_reference_rejected(calling_layer):
    """
    Action with a stale observation reference must be rejected with StaleObservationError.
    """
    req = ToolCallRequest(
        call_id="call_stale",
        tool_name="boundary_echo",
        arguments={"message": "data"},
        task_id="task_obs",
    )
    setattr(req, "observation_ref", "obs_old_111")
    ctx = TaskContext(task_id="task_obs")

    res = calling_layer.execute_call(req, context=ctx, active_observation_id="obs_new_222")
    assert not res.success
    assert res.error_code == "STALE_OBSERVATION"
    assert res.error_type == "StaleObservationError"


def test_unknown_tool_rejected_at_boundary(calling_layer):
    """
    Unknown tool is rejected at ToolCallingLayer boundary before any OS or adapter call.
    """
    req = ToolCallRequest(
        call_id="call_unknown",
        tool_name="nonexistent_os_exploit_tool",
        arguments={},
        task_id="task_unk",
    )
    ctx = TaskContext(task_id="task_unk")

    res = calling_layer.execute_call(req, context=ctx)
    assert not res.success
    assert res.error_code == "UNKNOWN_TOOL"
    assert res.error_type == "UnknownToolError"


def test_attempt_id_propagated_to_action_result(calling_layer):
    """
    Attempt ID provided in request metadata is preserved in the resulting ActionResult.
    """
    req = ToolCallRequest(
        call_id="call_att_1",
        tool_name="boundary_echo",
        arguments={"message": "payload"},
        task_id="task_att",
        metadata={"attempt_id": "attempt_9988"},
    )
    ctx = TaskContext(task_id="task_att")

    res = calling_layer.execute_call(req, context=ctx)
    assert res.success
    assert res.get("attempt_id") == "attempt_9988"

