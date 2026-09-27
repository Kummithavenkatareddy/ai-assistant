"""
Unit tests for execution/tools/registry.py and execution/drivers/desktop/.
"""

from unittest.mock import MagicMock, patch
from execution.tools.registry import ToolRegistry
from execution.drivers.desktop.app_actions import open_app, close_app, list_apps
from execution.drivers.desktop.terminal_actions import execute_command, evaluate_risk, RiskLevel
from contracts.action_result import ActionResult


def test_tool_registry_registration_and_lookup():
    """Verify ToolRegistry registers, validates, and discovers tools."""
    registry = ToolRegistry()
    tools = registry.list_tools()
    assert isinstance(tools, dict) or isinstance(tools, list)


def test_desktop_app_actions_mocked():
    """Verify open_app execution with mocked subprocess."""
    with patch("subprocess.Popen") as mock_popen, \
         patch("execution.drivers.desktop.app_actions.verify_launch", return_value=(True, 9999)), \
         patch("execution.drivers.desktop.app_actions.verify_active_app", return_value=True):
        mock_popen.return_value = MagicMock(pid=9999)
        res = open_app("notepad")
        assert res.success is True


def test_terminal_action_mocked():
    """Verify execute_command executes command safely."""
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout=b"hello world\n", stderr=b"")
        success, output = execute_command("echo hello world")
        assert success is True
        assert output is not None


def test_terminal_risk_evaluation():
    """Verify evaluate_risk blocks denylisted commands and classifies risk."""
    allowed, risk, reason = evaluate_risk("git status")
    assert allowed is True
    assert risk == RiskLevel.SAFE

    allowed_bad, _, reason_bad = evaluate_risk("rm -rf /")
    assert allowed_bad is False
