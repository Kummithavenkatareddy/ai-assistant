"""
Execution Tools Package for Sam V2.
Canonical Tool Registry, Calling Layer, and built-in tool contracts.
Consolidated during Phase E7.
"""

from execution.tools.registry import (
    ToolRegistry,
    ToolRegistryError,
    DuplicateToolError,
    ToolNotFoundError,
    get_tool_registry,
    reset_tool_registry,
)
from contracts.action_schema import ToolCallRequest, ExecutionRequest
from execution.tools.calling_layer import (
    ToolCallingLayer,
    get_tool_calling_layer,
    reset_tool_calling_layer,
)


def __getattr__(name: str):
    """Lazily resolve built-in tool factories from bootstrap.capabilities."""
    if name in ("create_default_tool_registry", "build_default_registry"):
        from bootstrap import capabilities as _caps  # noqa: PLC0415
        return getattr(_caps, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    "ToolRegistry",
    "ToolRegistryError",
    "DuplicateToolError",
    "ToolNotFoundError",
    "get_tool_registry",
    "reset_tool_registry",
    "ToolCallRequest",
    "ExecutionRequest",
    "ToolCallingLayer",
    "get_tool_calling_layer",
    "reset_tool_calling_layer",
    "create_default_tool_registry",
    "build_default_registry",
]
