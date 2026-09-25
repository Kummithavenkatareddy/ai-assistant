"""
Unit tests for Sam V2 Automation Adapters.
Ensures zero real side-effects during testing using mocks and test doubles.
"""

import os
import tempfile
import shutil
from unittest.mock import MagicMock, patch
import pytest

from core.results.action_result import ActionResult, VerificationStatus
from core.cancellation.token import CancellationTokenSource
from tools.adapters.whatsapp import WhatsAppSearchContactTool, WhatsAppSendMessageTool
from tools.adapters.browser import BrowserOpenTool, BrowserSearchTool, normalize_browser_url
from tools.adapters.terminal import TerminalExecuteTool
from tools.adapters.files import FileListTool, FileReadTool, FileWriteTool, FileDeleteTool
from tools.adapters.spotify import SpotifyPlayTool
from tools.adapters.vscode import VSCodeOpenWorkspaceTool, VSCodeGetStatusTool
from tools.adapters.antigravity import AntigravityStatusTool


# ---------------------------------------------------------------------------
# WhatsApp Adapter Tests
# ---------------------------------------------------------------------------

def test_whatsapp_search_contact_valid():
    tool = WhatsAppSearchContactTool()
    res = tool.execute({"query": "Alice"})
    assert res.success is True
    assert res.data["query"] == "Alice"


def test_whatsapp_send_message_missing_recipient_fails_safely():
    tool = WhatsAppSendMessageTool()
    res = tool.execute({"contact_name": "", "message": "hello"})
    assert res.success is False
    assert res.error_type == "InvalidArgumentsError"


def test_whatsapp_send_message_mocked_success():
    mock_automation = MagicMock()
    mock_automation.send_message.return_value = (
        True,
        "Message sent to Alice",
        {"verification_status": "VERIFIED", "recipient": "Alice"},
    )

    tool = WhatsAppSendMessageTool(automation=mock_automation)
    res = tool.execute({"contact_name": "Alice", "message": "hello"})

    assert res.success is True
    assert res.verified is True
    assert res.verification_status == "VERIFIED"
    mock_automation.send_message.assert_called_once_with(
        contact_name="Alice",
        message="hello",
        requested_phone=None,
        recipient_type="NAME",
    )


def test_whatsapp_send_message_mocked_failure():
    mock_automation = MagicMock()
    mock_automation.send_message.return_value = (
        False,
        "Recipient 'Unknown' not found in search results.",
        {"error": "UNKNOWN_CONTACT", "verification_status": "FAILED"},
    )

    tool = WhatsAppSendMessageTool(automation=mock_automation)
    res = tool.execute({"contact_name": "Unknown", "message": "hello"})

    assert res.success is False
    assert res.error_type == "UNKNOWN_CONTACT"


# ---------------------------------------------------------------------------
# Browser Adapter Tests
# ---------------------------------------------------------------------------

def test_browser_url_normalization():
    assert normalize_browser_url("google.com") == "https://google.com"
    assert normalize_browser_url("https://github.com") == "https://github.com"
    assert normalize_browser_url("http://localhost:3000") == "http://localhost:3000"


def test_browser_open_mocked_success():
    mock_controller = MagicMock()
    mock_controller.open_url.return_value = ActionResult.execution_success(
        action="browser.open",
        message="Navigated to https://google.com",
    )

    tool = BrowserOpenTool(controller=mock_controller)
    res = tool.execute({"url": "google.com"})

    assert res.success is True
    assert res.data["url"] == "https://google.com"
    mock_controller.open_url.assert_called_once_with(url="https://google.com")


def test_browser_search_mocked_success():
    mock_controller = MagicMock()
    mock_controller.search.return_value = ActionResult.execution_success(
        action="browser.search",
        message="Searched python in google",
    )

    tool = BrowserSearchTool(controller=mock_controller)
    res = tool.execute({"query": "python", "site": "google"})

    assert res.success is True
    assert res.data["query"] == "python"


# ---------------------------------------------------------------------------
# Terminal Adapter Tests
# ---------------------------------------------------------------------------

def test_terminal_execute_denylist_blocked():
    tool = TerminalExecuteTool()
    # format or rm -rf must be blocked
    res = tool.execute({"command": "format c:"})
    assert res.success is False
    assert res.error_type == "SecurityPermissionDenied"


def test_terminal_execute_shell_escape_blocked():
    tool = TerminalExecuteTool()
    res = tool.execute({"command": "powershell -c Get-Process"})
    assert res.success is False
    assert res.error_type == "SecurityPermissionDenied"


def test_terminal_execute_compound_operator_blocked():
    tool = TerminalExecuteTool()
    res = tool.execute({"command": "echo hello && echo world"})
    assert res.success is False
    assert res.error_type == "SecurityPermissionDenied"


def test_terminal_execute_safe_mocked_command():
    with patch("actions.terminal_actions.subprocess.run") as mock_run:
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.stdout = "sam_v2"
        mock_proc.stderr = ""
        mock_run.return_value = mock_proc

        tool = TerminalExecuteTool()
        res = tool.execute({"command": "echo sam_v2"})

        assert res.success is True
        assert "sam_v2" in res.data["output"]


# ---------------------------------------------------------------------------
# Files Adapter Tests
# ---------------------------------------------------------------------------

@pytest.fixture
def temp_test_dir():
    d = tempfile.mkdtemp(prefix="sam_v2_file_test_")
    yield d
    shutil.rmtree(d, ignore_errors=True)


def test_files_crud_lifecycle(temp_test_dir):
    write_tool = FileWriteTool()
    read_tool = FileReadTool()
    list_tool = FileListTool()
    delete_tool = FileDeleteTool()

    target_file = os.path.join(temp_test_dir, "test.txt")

    # 1. Write
    res_write = write_tool.execute({"file_path": target_file, "content": "Hello Sam V2!"})
    assert res_write.success is True
    assert os.path.exists(target_file)

    # 2. List
    res_list = list_tool.execute({"directory_path": temp_test_dir})
    assert res_list.success is True
    assert "test.txt" in res_list.data["entries"]

    # 3. Read
    res_read = read_tool.execute({"file_path": target_file})
    assert res_read.success is True
    assert res_read.data["content"] == "Hello Sam V2!"

    # 4. Delete
    res_delete = delete_tool.execute({"file_path": target_file})
    assert res_delete.success is True
    assert not os.path.exists(target_file)


def test_files_delete_directory_forbidden(temp_test_dir):
    delete_tool = FileDeleteTool()
    res = delete_tool.execute({"file_path": temp_test_dir})
    assert res.success is False
    assert res.error_type == "IsADirectoryError"


# ---------------------------------------------------------------------------
# Spotify Adapter Tests
# ---------------------------------------------------------------------------

def test_spotify_play_mocked():
    with patch("os.startfile") as mock_startfile:
        tool = SpotifyPlayTool()
        res = tool.execute({"query": "Queen Bohemian Rhapsody"})
        assert res.success is True
        assert res.verification_status == VerificationStatus.UNAVAILABLE.value
        mock_startfile.assert_called_once()
        assert "spotify:search:Queen" in mock_startfile.call_args[0][0]


# ---------------------------------------------------------------------------
# VS Code Adapter Tests
# ---------------------------------------------------------------------------

def test_vscode_open_workspace_mocked():
    with patch("subprocess.Popen") as mock_popen:
        tool = VSCodeOpenWorkspaceTool()
        res = tool.execute({"workspace_path": "c:/Users/kvred/projects/ai-assistant"})
        assert res.success is True
        mock_popen.assert_called_once()


def test_vscode_get_status_mocked():
    mock_tracker = MagicMock()
    mock_tracker.get_active_project_status.return_value = {
        "name": "ai-assistant",
        "objective": "Build Sam V2",
        "open_issues": ["Phase 2"],
    }

    tool = VSCodeGetStatusTool(tracker=mock_tracker)
    res = tool.execute({})
    assert res.success is True
    assert res.data["name"] == "ai-assistant"


# ---------------------------------------------------------------------------
# Antigravity Adapter Tests
# ---------------------------------------------------------------------------

def test_antigravity_status_unavailable_when_cli_missing():
    with patch("shutil.which", return_value=None):
        tool = AntigravityStatusTool()
        res = tool.execute({})
        assert res.success is False
        assert res.error_type == "IntegrationUnavailableError"
        assert "not yet available" in res.message
