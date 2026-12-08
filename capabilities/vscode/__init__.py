"""Canonical VS Code Capability Package (Phase 9R-C8)."""

from capabilities.vscode.capability import get_vscode_capability
from capabilities.vscode.tools import VSCodeOpenWorkspaceTool, VSCodeGetStatusTool

__all__ = ["get_vscode_capability", "VSCodeOpenWorkspaceTool", "VSCodeGetStatusTool"]
