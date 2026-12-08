"""
Unit tests for contracts/tool.py and contracts/schemas.py.
"""

import pytest
from execution.tools.base import BaseTool
from contracts.tool import ToolContract, BaseToolContract
from contracts.schemas import ToolSchema, ToolParameter, PermissionLevel, IdempotencyMode, RetryPolicy
from contracts.action_result import ActionResult


class DummyTool(BaseTool):
    def __init__(self):
        super().__init__(
            name="dummy.test",
            description="A test tool for contract validation",
            input_schema=ToolSchema(
                name="dummy.test",
                description="Schema for test tool",
                parameters={"text": ToolParameter(name="text", type_name="string")}
            ),
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=["system.display"],
            timeout=10.0,
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True
        )

    def execute(self, params, context=None, cancellation_token=None):
        return ActionResult(
            success=True,
            action=self.name,
            message=f"Handled: {params.get('text')}"
        )


def test_dummy_tool_properties():
    """Verify metadata properties on BaseTool implementation."""
    tool = DummyTool()
    assert tool.name == "dummy.test"
    assert tool.permission_level == PermissionLevel.READ_ONLY
    assert tool.required_resources == ["system.display"]
    assert tool.timeout == 10.0
    assert tool.idempotency_behavior == IdempotencyMode.IDEMPOTENT
    assert tool.has_verification is True
    assert tool.supports_cancellation is True


def test_dummy_tool_execution():
    """Verify tool execution with standard contract parameters."""
    tool = DummyTool()
    result = tool.execute({"text": "Hello World"})
    assert result.success is True
    assert "Hello World" in result.message
