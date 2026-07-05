import pytest
import time
from unittest.mock import MagicMock, patch
from core.desktop_context_manager import (
    get_desktop_context_manager,
    DesktopContextManager,
    get_vscode_details,
    SYSTEM_POWER_STATUS
)

def test_desktop_context_manager_singleton():
    mgr1 = get_desktop_context_manager()
    mgr2 = get_desktop_context_manager()
    assert mgr1 is mgr2


def test_vscode_details_parsing():
    # Unsaved file in a workspace
    workspace, active_file = get_vscode_details("● server.py - my_project - Visual Studio Code")
    assert active_file == "server.py"
    assert workspace == "my_project"

    # Saved file in a workspace
    workspace, active_file = get_vscode_details("index.html - frontend - Visual Studio Code")
    assert active_file == "index.html"
    assert workspace == "frontend"

    # Just workspace
    workspace, active_file = get_vscode_details("my_workspace - Visual Studio Code")
    assert active_file == "None"
    assert workspace == "my_workspace"


def test_desktop_context_subscription():
    mgr = DesktopContextManager(poll_interval_ms=10)
    callback_mock = MagicMock()
    
    mgr.subscribe(callback_mock)
    
    # Simulate a fake context
    fake_ctx = {"foreground_app": "notepad.exe", "window_title": "Untitled - Notepad"}
    mgr.context = fake_ctx
    
    # Trigger callback
    mgr.on_context_changed()
    
    callback_mock.assert_called_once_with(fake_ctx)


@patch("win32gui.GetForegroundWindow")
@patch("win32gui.GetWindowText")
@patch("win32process.GetWindowThreadProcessId")
@patch("win32api.OpenProcess")
@patch("win32process.GetModuleFileNameEx")
def test_desktop_context_polling_lifecycle(
    mock_get_module_file_name,
    mock_open_process,
    mock_get_thread_pid,
    mock_get_window_text,
    mock_get_foreground_window
):
    # Setup mocks for one loop iteration
    mock_get_foreground_window.return_value = 12345
    mock_get_window_text.return_value = "Test Document - Notepad"
    mock_get_thread_pid.return_value = (99, 88)
    mock_open_process.return_value = 555
    mock_get_module_file_name.return_value = "C:\\Windows\\notepad.exe"

    mgr = DesktopContextManager(poll_interval_ms=10)
    
    # Verify manager context is initially empty
    assert not mgr.context
    
    # Start manager in a separate thread (or call _poll_loop once for testing)
    with patch.object(mgr, 'on_context_changed') as mock_on_context_changed:
        # We start the background thread, sleep briefly, and stop it
        mgr.start()
        time.sleep(0.05)
        mgr.stop()
        
        # Verify the context was populated
        assert mgr.context
        assert mgr.context["foreground_app"] == "notepad.exe"
        assert mgr.context["window_title"] == "Test Document - Notepad"
        assert "cpu" in mgr.context
        assert "ram" in mgr.context
        assert "battery" in mgr.context
        assert "network" in mgr.context
        
        # Check that state change was detected at least once
        assert mock_on_context_changed.called
