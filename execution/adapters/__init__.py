"""
Execution Adapters Package for Sam V2.
Canonical tool adapters consolidated during Phase E3-E7.
"""

from execution.adapters.browser import (
    BrowserOpenTool,
    BrowserSearchTool,
    normalize_browser_url,
)
from execution.adapters.spotify import (
    SpotifySearchTool,
    SpotifyPlayTool,
)
from execution.adapters.whatsapp import (
    WhatsAppSearchContactTool,
    WhatsAppSendMessageTool,
)
from execution.adapters.terminal import (
    TerminalExecuteTool,
)
from execution.adapters.files import (
    FileListTool,
    FileReadTool,
    FileWriteTool,
    FileDeleteTool,
)
from execution.adapters.vscode import (
    VSCodeOpenWorkspaceTool,
    VSCodeGetStatusTool,
)
from execution.adapters.antigravity import (
    AntigravityStatusTool,
)
from execution.adapters.desktop import (
    DesktopOpenAppTool,
    DesktopWindowControlTool,
    DesktopMediaControlTool,
)

__all__ = [
    "BrowserOpenTool",
    "BrowserSearchTool",
    "normalize_browser_url",
    "SpotifySearchTool",
    "SpotifyPlayTool",
    "WhatsAppSearchContactTool",
    "WhatsAppSendMessageTool",
    "TerminalExecuteTool",
    "FileListTool",
    "FileReadTool",
    "FileWriteTool",
    "FileDeleteTool",
    "VSCodeOpenWorkspaceTool",
    "VSCodeGetStatusTool",
    "AntigravityStatusTool",
    "DesktopOpenAppTool",
    "DesktopWindowControlTool",
    "DesktopMediaControlTool",
]
