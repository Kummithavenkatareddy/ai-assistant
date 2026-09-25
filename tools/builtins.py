"""
Default Tool Registry factory for Sam V2.
Registers all implemented built-in automation adapters.
"""

from tools.contracts.registry import ToolRegistry
from tools.adapters.whatsapp import (
    WhatsAppSearchContactTool,
    WhatsAppSendMessageTool,
)
from tools.adapters.browser import (
    BrowserOpenTool,
    BrowserSearchTool,
)
from tools.adapters.terminal import TerminalExecuteTool
from tools.adapters.files import (
    FileListTool,
    FileReadTool,
    FileWriteTool,
    FileDeleteTool,
)
from tools.adapters.spotify import SpotifyPlayTool, SpotifySearchTool
from tools.adapters.vscode import (
    VSCodeOpenWorkspaceTool,
    VSCodeGetStatusTool,
)
from tools.adapters.antigravity import AntigravityStatusTool


def create_default_tool_registry() -> ToolRegistry:
    """
    Creates and populates a canonical ToolRegistry containing all standard V2 tool adapters.
    """
    registry = ToolRegistry()

    # WhatsApp
    registry.register(WhatsAppSearchContactTool())
    registry.register(WhatsAppSendMessageTool())

    # Browser
    registry.register(BrowserOpenTool())
    registry.register(BrowserSearchTool())

    # Terminal
    registry.register(TerminalExecuteTool())

    # Files
    registry.register(FileListTool())
    registry.register(FileReadTool())
    registry.register(FileWriteTool())
    registry.register(FileDeleteTool())

    # Spotify
    registry.register(SpotifySearchTool())
    registry.register(SpotifyPlayTool())

    # VS Code
    registry.register(VSCodeOpenWorkspaceTool())
    registry.register(VSCodeGetStatusTool())

    # Antigravity
    registry.register(AntigravityStatusTool())

    return registry
