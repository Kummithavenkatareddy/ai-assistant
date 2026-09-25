"""
Unit tests for Sam V2 Tool Calling Layer and Tool Call Requests.
"""

from unittest.mock import MagicMock, patch
import pytest

from core.results.action_result import ActionResult, ExecutionStatus, VerificationStatus
from core.cancellation.token import CancellationTokenSource
from core.session.context import TaskContext
from tools.contracts.tool import BaseTool
from tools.contracts.schemas import ToolSchema, ToolParameter, PermissionLevel, IdempotencyMode
from tools.contracts.registry import ToolRegistry, DuplicateToolError
from tools.calling_layer.request import ToolCallRequest
from tools.calling_layer.calling_layer import ToolCallingLayer
from tools.builtins import create_default_tool_registry


class MockEchoTool(BaseTool):
    """Simple test tool."""

    def __init__(self):
        schema = ToolSchema(
            name="mock.echo",
            description="Echo back input text.",
            parameters={
                "text": ToolParameter(name="text", type_name="string", description="Text to echo", required=True),
                "prefix": ToolParameter(name="prefix", type_name="string", description="Optional prefix", required=False, default="ECHO: "),
            },
        )
        super().__init__(
            name="mock.echo",
            description="Echo tool",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            has_verification=True,
        )

    def execute(self, params, context=None, cancellation_token=None):
        text = params.get("text", "")
        prefix = params.get("prefix", "ECHO: ")
        return ActionResult.execution_success(
            action=self.name,
            message=f"{prefix}{text}",
            data={"echo": f"{prefix}{text}"},
        )


class MockDangerousTool(BaseTool):
    """Tool requiring explicit confirmation."""

    def __init__(self):
        schema = ToolSchema(
            name="mock.dangerous_wipe",
            description="Wipe something dangerous.",
            parameters={
                "target": ToolParameter(name="target", type_name="string", required=True),
            },
        )
        super().__init__(
            name="mock.dangerous_wipe",
            description="Dangerous wipe tool",
            input_schema=schema,
            permission_level=PermissionLevel.CONFIRMATION_REQUIRED,
        )

    def execute(self, params, context=None, cancellation_token=None):
        return ActionResult.execution_success(action=self.name, message="Wipe executed")


def test_tool_call_request_serialization():
    req = ToolCallRequest(
        tool_name="mock.echo",
        arguments={"text": "Hello World"},
        task_id="task_123",
        session_id="sess_456",
        turn_id="turn_789",
    )
    d = req.to_dict()
    assert d["tool_name"] == "mock.echo"
    assert d["arguments"]["text"] == "Hello World"
    assert d["task_id"] == "task_123"
    assert d["idempotency_key"] is not None

    reconstructed = ToolCallRequest.from_dict(d)
    assert reconstructed.tool_name == req.tool_name
    assert reconstructed.arguments == req.arguments
    assert reconstructed.task_id == req.task_id


def test_calling_layer_unknown_tool_fails():
    registry = ToolRegistry()
    layer = ToolCallingLayer(registry=registry)

    req = ToolCallRequest(tool_name="non_existent_tool", arguments={})
    res = layer.execute_call(req)

    assert res.success is False
    assert res.error_type == "ToolNotFoundError"
    assert "not registered" in res.message


def test_calling_layer_missing_required_arguments_fails():
    registry = ToolRegistry()
    registry.register(MockEchoTool())
    layer = ToolCallingLayer(registry=registry)

    # Missing required 'text' parameter
    req = ToolCallRequest(tool_name="mock.echo", arguments={})
    res = layer.execute_call(req)

    assert res.success is False
    assert res.error_type == "InvalidArgumentsError"
    assert "Missing required parameter 'text'" in res.message


def test_calling_layer_injects_default_arguments():
    registry = ToolRegistry()
    registry.register(MockEchoTool())
    layer = ToolCallingLayer(registry=registry)

    req = ToolCallRequest(tool_name="mock.echo", arguments={"text": "Antigravity"})
    res = layer.execute_call(req)

    assert res.success is True
    assert res.message == "ECHO: Antigravity"
    assert res.data["echo"] == "ECHO: Antigravity"


def test_calling_layer_cancellation_before_execution():
    registry = ToolRegistry()
    registry.register(MockEchoTool())
    layer = ToolCallingLayer(registry=registry)

    cts = CancellationTokenSource()
    cts.cancel("User cancelled task")

    req = ToolCallRequest(
        tool_name="mock.echo",
        arguments={"text": "hello"},
        cancellation_token=cts.token,
    )
    res = layer.execute_call(req)

    assert res.success is False
    assert res.error_type == "CancelledError"
    assert "cancelled" in res.message.lower()


def test_calling_layer_confirmation_required_blocks_unconfirmed():
    registry = ToolRegistry()
    registry.register(MockDangerousTool())
    layer = ToolCallingLayer(registry=registry)

    req = ToolCallRequest(tool_name="mock.dangerous_wipe", arguments={"target": "database"})
    res = layer.execute_call(req)

    assert res.success is False
    assert res.status == "WAITING_FOR_CONFIRMATION"
    assert res.verification_status == "CONFIRMATION_REQUIRED"


def test_calling_layer_executes_when_pre_confirmed():
    registry = ToolRegistry()
    registry.register(MockDangerousTool())
    layer = ToolCallingLayer(registry=registry)

    context = TaskContext(metadata={"confirmed": True})
    req = ToolCallRequest(tool_name="mock.dangerous_wipe", arguments={"target": "database"})
    res = layer.execute_call(req, context=context)

    assert res.success is True
    assert res.message == "Wipe executed"


def test_calling_layer_catches_unhandled_tool_exception():
    class BrokenTool(BaseTool):
        def __init__(self):
            super().__init__(name="broken.tool", description="Broken", input_schema=ToolSchema(name="broken.tool", description=""))

        def execute(self, params, context=None, cancellation_token=None):
            raise ZeroDivisionError("Division by zero in tool!")

    registry = ToolRegistry()
    registry.register(BrokenTool())
    layer = ToolCallingLayer(registry=registry)

    req = ToolCallRequest(tool_name="broken.tool", arguments={})
    res = layer.execute_call(req)

    assert res.success is False
    assert res.error_type == "ZeroDivisionError"
    assert "Division by zero" in res.message


def test_default_tool_registry_contains_expected_builtins():
    registry = create_default_tool_registry()
    tools = {t.name: t for t in registry.list_tools()}

    expected = [
        "whatsapp.search_contact",
        "whatsapp.send_message",
        "browser.open",
        "browser.search",
        "terminal.execute",
        "files.list",
        "files.read",
        "files.write",
        "files.delete",
        "spotify.play",
        "vscode.open_workspace",
        "vscode.get_status",
        "antigravity.status",
    ]

    for name in expected:
        assert name in tools, f"Expected builtin tool '{name}' was not found in registry."
