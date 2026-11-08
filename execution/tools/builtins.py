"""
Default Tool Registry factory for Sam V2.
Migrated to execution/tools/builtins.py during Phase E7.
Registers all implemented canonical automation adapters.
"""

from execution.tools.registry import ToolRegistry
from execution.adapters.whatsapp import (
    WhatsAppSearchContactTool,
    WhatsAppSendMessageTool,
    WhatsAppReadMessagesTool,
)
from execution.adapters.browser import (
    GenericBrowserAutomationTool,
    BrowserOpenTool,
    BrowserSearchTool,
    BrowserBusSearchTool,
    BrowserExtractResultsTool,
    BrowserClickTool,
    BrowserTypeTool,
    BrowserSelectTool,
)
from execution.adapters.terminal import TerminalExecuteTool
from execution.adapters.files import (
    FileListTool,
    FileReadTool,
    FileWriteTool,
    FileCreateTool,
    FileMoveTool,
    FileDeleteTool,
)
from execution.adapters.spotify import (
    SpotifyPlayTool,
    SpotifySearchTool,
    SpotifySelectResultTool,
    SpotifyShortcutTool,
)
from execution.adapters.vscode import (
    VSCodeOpenWorkspaceTool,
    VSCodeGetStatusTool,
)
from execution.adapters.antigravity import AntigravityStatusTool
from execution.adapters.desktop import (
    DesktopOpenAppTool,
    DesktopWindowControlTool,
    DesktopMediaControlTool,
)


def create_default_tool_registry() -> ToolRegistry:
    """
    Creates and populates a canonical ToolRegistry containing all standard V2 tool adapters.
    """
    registry = ToolRegistry()

    # WhatsApp
    registry.register(WhatsAppSearchContactTool())
    registry.register(WhatsAppSendMessageTool())
    registry.register(WhatsAppReadMessagesTool())

    # Browser
    registry.register(GenericBrowserAutomationTool())
    registry.register(BrowserOpenTool())
    registry.register(BrowserSearchTool())
    registry.register(BrowserBusSearchTool())
    registry.register(BrowserExtractResultsTool())
    registry.register(BrowserClickTool())
    registry.register(BrowserTypeTool())
    registry.register(BrowserSelectTool())

    # Weather
    from execution.adapters.weather import WeatherQueryTool
    registry.register(WeatherQueryTool())

    # Terminal
    registry.register(TerminalExecuteTool())

    # Files
    registry.register(FileListTool())
    registry.register(FileReadTool())
    registry.register(FileWriteTool())
    registry.register(FileCreateTool())
    registry.register(FileMoveTool())
    registry.register(FileDeleteTool())

    # Spotify
    registry.register(SpotifySearchTool())
    registry.register(SpotifySelectResultTool())
    registry.register(SpotifyPlayTool())
    registry.register(SpotifyShortcutTool())

    # VS Code
    registry.register(VSCodeOpenWorkspaceTool())
    registry.register(VSCodeGetStatusTool())

    # Antigravity
    registry.register(AntigravityStatusTool())

    # Desktop
    registry.register(DesktopOpenAppTool())
    registry.register(DesktopWindowControlTool())
    registry.register(DesktopMediaControlTool())

    return registry


build_default_registry = create_default_tool_registry

__all__ = ["create_default_tool_registry", "build_default_registry"]
