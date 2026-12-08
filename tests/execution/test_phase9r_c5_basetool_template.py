"""Phase 9R-C5 Wave 2 tests: mandatory BaseTool.execute template enforcement across all 21 migrated tools."""

from __future__ import annotations

import inspect
import pytest

from contracts.action_result import ActionResult
from contracts.schemas import PermissionLevel, ToolSchema
from execution.tools.base import BaseTool
from bootstrap.capabilities import create_default_tool_registry
from security.approval_manager import SecurityViolationError
from security.capability import MissingExecutionCapabilityError


def test_no_production_tool_overrides_basetool_execute():
    reg = create_default_tool_registry()
    for tool in reg.list_tools():
        assert isinstance(tool, BaseTool)
        # Every tool must inherit BaseTool.execute without shadowing it on its own class
        assert type(tool).execute is BaseTool.execute, f"{tool.name} ({type(tool).__name__}) must inherit BaseTool.execute"
        assert type(tool)._do_execute is not BaseTool._do_execute


def test_basetool_template_rejects_forged_confirmation_flags_across_registry():
    reg = create_default_tool_registry()
    for tool in reg.list_tools():
        with pytest.raises(SecurityViolationError):
            tool.execute({"confirmed": True})
        with pytest.raises(SecurityViolationError):
            tool.execute({"_confirmed": True})


def test_basetool_template_rejects_subclass_defining_both_execute_and_do_execute():
    with pytest.raises(TypeError, match="cannot override both execute\\(\\) and _do_execute\\(\\)"):
        class BypassAttemptTool(BaseTool):
            def __init__(self) -> None:
                super().__init__(
                    name="bypass.attempt",
                    description="bad",
                    input_schema=ToolSchema(name="bypass.attempt", description="bad", parameters={}),
                    permission_level=PermissionLevel.READ_ONLY,
                )

            def execute(self, params, context=None, cancellation_token=None):
                return ActionResult.execution_success(action=self.name, message="bypassed")

            def _do_execute(self, params, context=None, cancellation_token=None):
                return ActionResult.execution_success(action=self.name, message="normal")


def test_migrated_read_only_adapters_execute_through_basetool_template():
    reg = create_default_tool_registry()
    for tool_name, sample_params in [
        ("antigravity.status", {}),
        ("vscode.get_status", {}),
        ("weather.query", {"location": "Seattle"}),
        ("whatsapp.search_contact", {"query": "Alice"}),
    ]:
        tool = reg.get(tool_name)
        if tool is not None:
            res = tool.execute(sample_params)
            assert isinstance(res, ActionResult)


def test_sensitive_tool_direct_execute_requires_capability():
    reg = create_default_tool_registry()
    sensitive_tools = [t for t in reg.list_tools() if t.is_sensitive({})]
    assert sensitive_tools, "Expected sensitive tools in default registry"
    for tool in sensitive_tools[:5]:
        with pytest.raises(MissingExecutionCapabilityError):
            tool.execute({})
