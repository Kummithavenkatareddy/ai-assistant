"""Phase 9R-C8 modular capability, registration boundary, and verification tests."""

from __future__ import annotations

import importlib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from bootstrap.capabilities import (
    create_default_tool_registry,
    register_builtin_capabilities,
    register_builtin_verifiers,
)
from capabilities.antigravity import AntigravityStatusTool, get_antigravity_capability
from capabilities.browser.task_planner import BrowserTaskPlanner
from capabilities.browser.tools import BrowserOpenTool
from capabilities.browser.verification import BrowserVerifier
from capabilities.desktop.router import AutomationRegistry, DesktopAutomationRouter
from capabilities.desktop.tools import DesktopOpenAppTool
from capabilities.desktop.verification import DesktopVerifier
from capabilities.filesystem import FilesystemVerifier, FileWriteTool, get_filesystem_capability
from capabilities.registry import CapabilityRegistry
from capabilities.spotify import SpotifyDriver
from capabilities.spotify.tools import SpotifyPlayTool
from capabilities.spotify.verification import SpotifyVerifier
from capabilities.terminal import TerminalExecuteTool, TerminalVerifier, get_terminal_capability
from capabilities.utilities import WeatherQueryTool, get_utilities_capability
from capabilities.vscode import VSCodeGetStatusTool, VSCodeOpenWorkspaceTool, get_vscode_capability
from capabilities.whatsapp import WhatsAppSendMessageTool, get_whatsapp_capability
from capabilities.whatsapp.verification import WhatsAppVerifier
from contracts.action_result import ActionResult, VerificationStatus
from contracts.capability import ApplicationCapability, ApplicationRegistrationType, CapabilityActionSpec
from contracts.schemas import PermissionLevel, ToolSchema, ToolParameter
from execution.tools.base import BaseTool
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.registry import DuplicateToolError, ToolRegistry
from contracts.action_schema import ToolCallRequest
from execution.verification.base import BaseVerifier
from execution.verification.registry import VerificationRegistry


EXPECTED_CANONICAL_TOOLS = {
    "whatsapp.search_contact",
    "whatsapp.send_message",
    "whatsapp.read_messages",
    "browser.perform_web_task",
    "browser.open",
    "browser.search",
    "browser.search_buses",
    "browser.extract_results",
    "browser.click",
    "browser.type",
    "browser.select",
    "browser.inspect_session",
    "browser.observe",
    "browser.tab",
    "browser.scroll",
    "weather.query",
    "terminal.execute",
    "files.list",
    "files.read",
    "files.write",
    "files.create",
    "files.move",
    "files.delete",
    "spotify.search",
    "spotify.select_result",
    "spotify.play",
    "spotify.shortcut",
    "vscode.open_workspace",
    "vscode.get_status",
    "antigravity.status",
    "desktop.open_app",
    "desktop.window_control",
    "desktop.media_control",
}


def test_bootstrap_capability_registration_preserves_tools_aliases_and_verifiers():
    """Canonical bootstrap registers every tool ID, alias, capability contract, and verifier without duplicates."""
    reg = create_default_tool_registry(wire_global_defaults=False)
    names = {t.name for t in reg.list_tools()}
    assert names == EXPECTED_CANONICAL_TOOLS

    for alias, target in reg.ALIAS_MAP.items():
        assert reg.get(alias) is not None, f"Broken alias '{alias}' -> '{target}'"

    with pytest.raises(DuplicateToolError):
        reg.register(WeatherQueryTool(), overwrite=False)

    cap_reg = CapabilityRegistry()
    register_builtin_capabilities(cap_reg)
    for app in ("spotify", "whatsapp", "chrome", "terminal", "filesystem", "desktop", "vscode", "antigravity", "weather"):
        assert cap_reg.is_registered_app(app), f"Missing capability '{app}'"

    from capabilities.browser.verification import BrowserVerifier as _BrowserVerifier
    from capabilities.desktop.verification import DesktopVerifier as _DesktopVerifier
    from capabilities.filesystem.verification import FilesystemVerifier as _FilesystemVerifier
    from capabilities.spotify.verification import SpotifyVerifier as _SpotifyVerifier
    from capabilities.terminal.verification import TerminalVerifier as _TerminalVerifier
    from capabilities.whatsapp.verification import WhatsAppVerifier as _WhatsAppVerifier

    v_reg = VerificationRegistry()
    register_builtin_verifiers(v_reg)
    assert isinstance(v_reg.get_verifier("terminal.execute"), _TerminalVerifier)
    assert isinstance(v_reg.get_verifier("whatsapp.send_message"), _WhatsAppVerifier)
    assert isinstance(v_reg.get_verifier("spotify.play"), _SpotifyVerifier)
    assert isinstance(v_reg.get_verifier("browser.open"), _BrowserVerifier)
    assert isinstance(v_reg.get_verifier("files.write"), _FilesystemVerifier)
    assert isinstance(v_reg.get_verifier("desktop.open_app"), _DesktopVerifier)


def test_canonical_capabilities_and_retired_shims():
    """Canonical capability modules resolve cleanly and retired shims fail import."""
    import pytest

    canonical = [
        ("capabilities.browser.tools", "BrowserOpenTool"),
        ("capabilities.whatsapp.tools", "WhatsAppSendMessageTool"),
        ("capabilities.terminal.tools", "TerminalExecuteTool"),
        ("capabilities.spotify.tools", "SpotifyPlayTool"),
        ("capabilities.desktop.tools", "DesktopOpenAppTool"),
        ("capabilities.filesystem.tools", "FileWriteTool"),
        ("capabilities.vscode.tools", "VSCodeOpenWorkspaceTool"),
        ("capabilities.antigravity.tools", "AntigravityStatusTool"),
        ("capabilities.utilities.weather", "WeatherQueryTool"),
        ("bootstrap.capabilities", "create_default_tool_registry"),
        ("capabilities.registry", "CapabilityRegistry"),
        ("capabilities.browser.task_planner", "BrowserTaskPlanner"),
    ]
    for canon_mod, attr in canonical:
        obj = getattr(importlib.import_module(canon_mod), attr)
        assert obj is not None

    retired_shims = [
        "execution." + "adapters.browser",
        "execution." + "adapters.whatsapp",
        "execution." + "adapters.terminal",
        "execution." + "adapters.spotify",
        "execution." + "adapters.desktop",
        "execution." + "adapters.filesystem",
        "execution." + "adapters.vscode",
        "execution." + "adapters.antigravity",
        "execution." + "adapters.weather",
        "core." + "capability_registry",
        "orchestration." + "planning.browser_planner",
    ]
    for retired_mod in retired_shims:
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(retired_mod)


def test_terminal_capability_isolated_and_verified_with_fake_runner():
    """Terminal capability enforces policy, runs inside ToolCallingLayer, and distinguishes UNAVAILABLE vs VERIFIED."""
    reg = create_default_tool_registry(wire_global_defaults=False)
    tcl = ToolCallingLayer(registry=reg)

    with patch("capabilities.terminal.tools.execute_command", return_value=(True, "ok_out")):
        res = tcl.execute(ToolCallRequest(tool_name="terminal.execute", arguments={"command": "dir"}))
    assert res.success is True
    assert res.data["output"] == "ok_out"

    verifier = TerminalVerifier()
    verified = verifier.verify(
        ActionResult.execution_success(action="terminal.execute", data={"command": "dir", "output": "ok_out", "exit_code": 0})
    )
    assert verified.verified is True
    assert verified.verification_status == VerificationStatus.VERIFIED.value

    unavailable = verifier.verify(ActionResult.execution_success(action="terminal.execute", data={}))
    assert unavailable.verified is False
    assert unavailable.verification_status == VerificationStatus.UNAVAILABLE.value


def test_whatsapp_group_risk_escalation_and_spotify_fail_closed_verification():
    """WhatsApp requires confirmation for groups and Spotify verification fails closed without active playback."""
    tcl = ToolCallingLayer(registry=create_default_tool_registry(wire_global_defaults=False))
    wa_res = tcl.execute(
        ToolCallRequest(
            tool_name="whatsapp.send_message",
            arguments={"contact_name": "Team", "message": "Hello", "group_jid": "123@g.us"},
        )
    )
    assert wa_res.success is False
    assert wa_res.error_type == "ConfirmationRequiredError"

    from capabilities.spotify.verification import SpotifyVerifier as _SpotifyVerifier
    sp_ver = _SpotifyVerifier()
    with patch("capabilities.spotify.verification.SpotifyDriver.get_playing_track", return_value="None"):
        out = sp_ver.verify(
            ActionResult.execution_success(action="spotify.play", data={"query": "Test Song", "result_type": "TRACK"}),
            context={"query": "Test Song"},
        )
    assert out.verified is False
    assert out.verification_status == VerificationStatus.UNAVAILABLE.value


def test_custom_capability_extension_without_core_edits():
    """Adding a brand-new capability tool + spec + verifier works purely via registration."""
    class EchoCapTool(BaseTool):
        def __init__(self) -> None:
            schema = ToolSchema(
                name="custom.echo",
                description="Echo test tool",
                parameters={"msg": ToolParameter(name="msg", type_name="string", required=True)},
            )
            super().__init__(
                name="custom.echo",
                description="Echo",
                input_schema=schema,
                permission_level=PermissionLevel.READ_ONLY,
                has_verification=True,
            )

        def _do_execute(self, params, context=None, cancellation_token=None):
            return ActionResult.execution_success(action=self.name, message=params["msg"], data={"msg": params["msg"]})

        def verify(self, params, result, context=None):
            result.verified = True
            result.verification_status = VerificationStatus.VERIFIED.value
            return result

    class EchoVerifier(BaseVerifier):
        def verify(self, action_result, context=None):
            action_result.verified = True
            action_result.verification_status = VerificationStatus.VERIFIED.value
            return action_result

    reg = ToolRegistry(wire_global_defaults=False)
    reg.register(EchoCapTool())
    tcl = ToolCallingLayer(registry=reg)
    res = tcl.execute(ToolCallRequest(tool_name="custom.echo", arguments={"msg": "hello"}))
    assert res.success is True and res.verified is True

    cap_reg = CapabilityRegistry()
    cap = ApplicationCapability(app_name="custom_app", display_name="Custom App")
    cap.register_action(CapabilityActionSpec(action_name="echo", tool_name="custom.echo", required_inputs=["msg"]))
    cap_reg.register_application(cap)
    assert cap_reg.is_registered_app("custom_app")

    v_reg = VerificationRegistry()
    v_reg.register_verifier("custom.echo", EchoVerifier())
    assert isinstance(v_reg.get_verifier("custom.echo"), EchoVerifier)
