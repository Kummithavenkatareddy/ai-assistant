"""Canonical Bootstrap Capability Registration Hub (Phase 9R-C8).

Owns concrete wiring between neutral execution/verification registries and
modular domain packages under ``capabilities/``.
"""

from __future__ import annotations

from typing import Optional

from execution.tools.registry import ToolRegistry, register_tool_registry_factory
from execution.verification.registry import register_builtin_verifier_loader


def create_default_tool_registry(*, wire_global_defaults: bool = True) -> ToolRegistry:
    """Create and populate a canonical ToolRegistry from modular capabilities/*."""
    from capabilities.whatsapp.tools import (
        WhatsAppSearchContactTool,
        WhatsAppSendMessageTool,
        WhatsAppReadMessagesTool,
    )
    from capabilities.browser.tools import (
        GenericBrowserAutomationTool,
        BrowserOpenTool,
        BrowserSearchTool,
        BrowserBusSearchTool,
        BrowserExtractResultsTool,
        BrowserClickTool,
        BrowserTypeTool,
        BrowserSelectTool,
        BrowserInspectSessionTool,
        BrowserObserveTool,
        BrowserTabTool,
        BrowserScrollTool,
    )
    from capabilities.utilities.weather import WeatherQueryTool
    from capabilities.terminal.tools import TerminalExecuteTool, TerminalGitInspectTool
    from capabilities.filesystem.tools import (
        FileListTool,
        FileReadTool,
        FileWriteTool,
        FileCreateTool,
        FileMoveTool,
        FileDeleteTool,
        FileDiscoverProjectTool,
    )
    from capabilities.spotify.tools import (
        SpotifySearchTool,
        SpotifySelectResultTool,
        SpotifyPlayTool,
        SpotifyShortcutTool,
    )
    from capabilities.vscode.tools import (
        VSCodeOpenWorkspaceTool,
        VSCodeGetStatusTool,
    )
    from capabilities.antigravity.tools import AntigravityStatusTool
    from capabilities.desktop.tools import (
        DesktopOpenAppTool,
        DesktopWindowControlTool,
        DesktopMediaControlTool,
    )

    registry = ToolRegistry(wire_global_defaults=wire_global_defaults)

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
    registry.register(BrowserInspectSessionTool())
    registry.register(BrowserObserveTool())
    registry.register(BrowserTabTool())
    registry.register(BrowserScrollTool())

    # Utilities
    registry.register(WeatherQueryTool())

    # Terminal (isolated from generic desktop)
    registry.register(TerminalExecuteTool())
    registry.register(TerminalGitInspectTool())

    # Filesystem
    registry.register(FileListTool())
    registry.register(FileReadTool())
    registry.register(FileWriteTool())
    registry.register(FileCreateTool())
    registry.register(FileMoveTool())
    registry.register(FileDeleteTool())
    registry.register(FileDiscoverProjectTool())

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


def register_builtin_capabilities(cap_registry: Optional[object] = None) -> None:
    """Register canonical ApplicationCapability specs into CapabilityRegistry."""
    from capabilities.registry import CapabilityRegistry
    from capabilities.spotify.capability import get_spotify_capability
    from capabilities.whatsapp.capability import get_whatsapp_capability
    from capabilities.browser.capability import get_browser_capability
    from capabilities.terminal.capability import get_terminal_capability
    from capabilities.filesystem.capability import get_filesystem_capability
    from capabilities.desktop.capability import get_desktop_capability
    from capabilities.vscode.capability import get_vscode_capability
    from capabilities.antigravity.capability import get_antigravity_capability
    from capabilities.utilities.capability import get_utilities_capability

    reg = cap_registry or CapabilityRegistry.get_instance()
    for getter in (
        get_spotify_capability,
        get_whatsapp_capability,
        get_browser_capability,
        get_terminal_capability,
        get_filesystem_capability,
        get_desktop_capability,
        get_vscode_capability,
        get_antigravity_capability,
        get_utilities_capability,
    ):
        reg.register_application(getter())


def register_builtin_verifiers(verif_registry: Optional[object] = None) -> None:
    """Register domain verifiers from capabilities/* into VerificationRegistry."""
    from execution.verification.registry import VerificationRegistry
    from capabilities.filesystem.verification import FilesystemVerifier
    from capabilities.spotify.verification import SpotifyVerifier
    from capabilities.whatsapp.verification import WhatsAppVerifier
    from capabilities.browser.verification import BrowserVerifier
    from capabilities.desktop.verification import DesktopVerifier
    from capabilities.terminal.verification import TerminalVerifier
    from capabilities.utilities.verification import ReadOnlyPayloadVerifier

    reg = verif_registry or VerificationRegistry.get_instance()
    filesystem_verifier = FilesystemVerifier()
    spotify_verifier = SpotifyVerifier()
    whatsapp_verifier = WhatsAppVerifier()
    browser_verifier = BrowserVerifier()
    desktop_verifier = DesktopVerifier()
    terminal_verifier = TerminalVerifier()
    readonly_payload_verifier = ReadOnlyPayloadVerifier()

    for key in (
        "file", "files", "filesystem", "files.list", "files.read", "files.discover_project",
        "file.create", "file.write", "file.delete", "file.move",
        "file.read", "dir", "directory", "folder", "folder.create", "dir.create",
    ):
        reg.register_verifier(key, filesystem_verifier)

    for key in ("spotify", "spotify.play", "spotify.open", "spotify.search", "spotify.pause", "spotify.shortcut", "spotify.select_result"):
        reg.register_verifier(key, spotify_verifier)

    for key in ("whatsapp", "whatsapp.send_message", "whatsapp.search_contact", "whatsapp.read_messages", "whatsapp.open"):
        reg.register_verifier(key, whatsapp_verifier)

    for key in (
        "chrome",
        "browser",
        "browser.open",
        "browser.search",
        "browser.inspect_session",
        "browser.observe",
        "browser.tab",
        "browser.scroll",
        "browser.click",
        "browser.type",
        "browser.select",
        "browser.extract_results",
        "browser.perform_web_task",
        "google",
        "edge",
    ):
        reg.register_verifier(key, browser_verifier)

    for key in ("terminal", "terminal.execute", "terminal.git_inspect"):
        reg.register_verifier(key, terminal_verifier)

    for key in (
        "desktop", "word", "notepad", "calculator", "vscode",
        "file_explorer", "paint", "cmd", "powershell", "excel", "powerpoint",
    ):
        reg.register_verifier(key, desktop_verifier)

    for key in (
        "weather",
        "weather.query",
        "antigravity",
        "antigravity.status",
        "vscode.get_status",
    ):
        reg.register_verifier(key, readonly_payload_verifier)


    try:
        from capabilities.browser.drivers.controller import register_browser_speech_provider
        def _speech_factory():
            from services.speech_service import SpeechService
            return SpeechService()
        register_browser_speech_provider(_speech_factory)
    except Exception:
        pass


build_default_registry = create_default_tool_registry
register_tool_registry_factory(create_default_tool_registry)
register_builtin_verifier_loader(register_builtin_verifiers)

_LAZY_TOOL_EXPORTS = {
    "WhatsAppSearchContactTool": "capabilities.whatsapp.tools",
    "WhatsAppSendMessageTool": "capabilities.whatsapp.tools",
    "WhatsAppReadMessagesTool": "capabilities.whatsapp.tools",
    "GenericBrowserAutomationTool": "capabilities.browser.tools",
    "BrowserOpenTool": "capabilities.browser.tools",
    "BrowserSearchTool": "capabilities.browser.tools",
    "BrowserBusSearchTool": "capabilities.browser.tools",
    "BrowserExtractResultsTool": "capabilities.browser.tools",
    "BrowserClickTool": "capabilities.browser.tools",
    "BrowserTypeTool": "capabilities.browser.tools",
    "BrowserSelectTool": "capabilities.browser.tools",
    "BrowserInspectSessionTool": "capabilities.browser.tools",
    "BrowserObserveTool": "capabilities.browser.tools",
    "BrowserTabTool": "capabilities.browser.tools",
    "BrowserScrollTool": "capabilities.browser.tools",
    "WeatherQueryTool": "capabilities.utilities.weather",
    "TerminalExecuteTool": "capabilities.terminal.tools",
    "TerminalGitInspectTool": "capabilities.terminal.tools",
    "FileListTool": "capabilities.filesystem.tools",
    "FileReadTool": "capabilities.filesystem.tools",
    "FileWriteTool": "capabilities.filesystem.tools",
    "FileCreateTool": "capabilities.filesystem.tools",
    "FileMoveTool": "capabilities.filesystem.tools",
    "FileDeleteTool": "capabilities.filesystem.tools",
    "FileDiscoverProjectTool": "capabilities.filesystem.tools",
    "SpotifySearchTool": "capabilities.spotify.tools",
    "SpotifySelectResultTool": "capabilities.spotify.tools",
    "SpotifyPlayTool": "capabilities.spotify.tools",
    "SpotifyShortcutTool": "capabilities.spotify.tools",
    "VSCodeOpenWorkspaceTool": "capabilities.vscode.tools",
    "VSCodeGetStatusTool": "capabilities.vscode.tools",
    "AntigravityStatusTool": "capabilities.antigravity.tools",
    "DesktopOpenAppTool": "capabilities.desktop.tools",
    "DesktopWindowControlTool": "capabilities.desktop.tools",
    "DesktopMediaControlTool": "capabilities.desktop.tools",
}


def __getattr__(name: str):
    mod_path = _LAZY_TOOL_EXPORTS.get(name)
    if mod_path:
        import importlib
        mod = importlib.import_module(mod_path)
        return getattr(mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "create_default_tool_registry",
    "build_default_registry",
    "register_builtin_capabilities",
    "register_builtin_verifiers",
]
