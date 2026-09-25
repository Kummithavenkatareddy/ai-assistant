"""
Tool Registry for Sam V2.
"""

import threading
from typing import Dict, List, Optional
from tools.contracts.tool import BaseTool
from tools.contracts.schemas import ToolSchema


class ToolRegistryError(Exception):
    """Base exception for tool registry errors."""
    pass


class DuplicateToolError(ToolRegistryError):
    """Raised when registering a tool with a name that is already registered."""
    pass


class ToolNotFoundError(ToolRegistryError):
    """Raised when a requested tool is not found."""
    pass


class ToolRegistry:
    """
    Central registry for all tool implementations in Sam V2.
    
    Provides deterministic registration, duplicate rejection, safe lookups,
    and schema extraction for planning and execution.
    """

    def __init__(self) -> None:
        self._tools: Dict[str, BaseTool] = {}
        self._lock = threading.RLock()

    def register(self, tool: BaseTool, overwrite: bool = False) -> None:
        """
        Register a tool instance.
        
        Raises DuplicateToolError if a tool with the same name exists and overwrite is False.
        """
        if not isinstance(tool, BaseTool):
            raise TypeError(f"Expected instance of BaseTool, got {type(tool).__name__}")
        
        with self._lock:
            if tool.name in self._tools and not overwrite:
                raise DuplicateToolError(
                    f"Tool '{tool.name}' is already registered in ToolRegistry. "
                    "Duplicate tool names are rejected deterministically."
                )
            self._tools[tool.name] = tool

    def unregister(self, name: str) -> bool:
        """
        Unregister a tool by name. Returns True if removed, False if not found.
        """
        with self._lock:
            if name in self._tools:
                del self._tools[name]
                return True
            return False

    def get(self, name: str) -> Optional[BaseTool]:
        """
        Retrieve a tool by name, or None if not found.
        """
        with self._lock:
            return self._tools.get(name)

    def contains(self, name: str) -> bool:
        """
        Check if a tool name is registered.
        """
        with self._lock:
            return name in self._tools

    def list_tools(self) -> List[BaseTool]:
        """
        List all currently registered tools in alphabetical order.
        """
        with self._lock:
            return [self._tools[k] for k in sorted(self._tools.keys())]

    def get_schema(self, name: str) -> Optional[ToolSchema]:
        """
        Retrieve the input schema for a registered tool.
        """
        tool = self.get(name)
        if tool:
            return tool.input_schema
        return None

    def clear(self) -> None:
        """Clear all registered tools."""
        with self._lock:
            self._tools.clear()
