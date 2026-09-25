"""
Unit tests for Sam V2 Tool Contracts and Tool Registry.
"""

from typing import Dict, Any, Optional
import pytest

from core.results.action_result import ActionResult
from core.cancellation.token import CancellationToken
from core.session.context import TaskContext
from tools.contracts.schemas import (
    ToolSchema,
    ToolParameter,
    PermissionLevel,
    IdempotencyMode,
    RetryPolicy,
)
from tools.contracts.tool import BaseTool
from tools.contracts.registry import (
    ToolRegistry,
    DuplicateToolError,
    ToolNotFoundError,
)


class MockSearchTool(BaseTool):
    """Concrete mock tool for contract testing."""

    def __init__(self):
        schema = ToolSchema(
            name="contacts.search",
            description="Search for a contact name in address book",
            parameters={
                "query": ToolParameter(name="query", type_name="string", description="Name query", required=True),
                "limit": ToolParameter(name="limit", type_name="integer", description="Max results", required=False, default=5),
            }
        )
        super().__init__(
            name="contacts.search",
            description="Search contacts",
            input_schema=schema,
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=["contacts.db"],
            timeout=5.0,
            has_verification=True,
        )

    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ActionResult:
        if cancellation_token and cancellation_token.is_cancellation_requested:
            return ActionResult.execution_failure(
                action=self.name,
                message="Execution cancelled",
                error_type="CancelledError"
            )
        return ActionResult.execution_success(
            action=self.name,
            message="Search complete",
            data={"results": [{"name": params.get("query", "")}]},
        )


def test_tool_schema_json_generation():
    tool = MockSearchTool()
    json_schema = tool.input_schema.to_json_schema()

    assert json_schema["type"] == "function"
    assert json_schema["function"]["name"] == "contacts.search"
    assert "query" in json_schema["function"]["parameters"]["properties"]
    assert "query" in json_schema["function"]["parameters"]["required"]
    assert "limit" not in json_schema["function"]["parameters"]["required"]


def test_tool_registry_registration_and_lookup():
    registry = ToolRegistry()
    tool = MockSearchTool()

    registry.register(tool)
    assert registry.contains("contacts.search")
    assert registry.get("contacts.search") is tool
    assert len(registry.list_tools()) == 1


def test_tool_registry_duplicate_rejection():
    registry = ToolRegistry()
    tool1 = MockSearchTool()
    tool2 = MockSearchTool()

    registry.register(tool1)
    with pytest.raises(DuplicateToolError):
        registry.register(tool2)


def test_tool_registry_unregister():
    registry = ToolRegistry()
    tool = MockSearchTool()

    registry.register(tool)
    assert registry.unregister("contacts.search") is True
    assert not registry.contains("contacts.search")
    assert registry.unregister("contacts.search") is False


def test_tool_execution_and_verification():
    tool = MockSearchTool()
    res = tool.execute({"query": "Alice"})
    assert res.success is True

    # Verification probe
    verified_res = tool.verify({"query": "Alice"}, res)
    assert verified_res.verified is True
