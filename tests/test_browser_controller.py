import pytest
import subprocess
from unittest.mock import MagicMock, patch
from services.automation.browser_controller import (
    find_existing_browser_target,
    open_or_deduplicate_browser_target
)


def test_find_existing_browser_target_cdp():
    """Verify CDP tab detection when querying http://localhost:9222/json."""
    mock_cdp_response = MagicMock()
    mock_cdp_response.status = 200
    mock_cdp_response.read.return_value = b"""[
        {
            "type": "page",
            "url": "https://www.youtube.com/watch?v=123",
            "title": "YouTube Video",
            "id": "tab_yt_999"
        }
    ]"""

    mock_cm = MagicMock()
    mock_cm.__enter__.return_value = mock_cdp_response

    # Mock EnumWindows to return no chrome windows so the Win32 fallback
    # doesn't overwrite the CDP-discovered tab_url with a real window title.
    def fake_enum_no_windows(callback, extra):
        pass  # Don't invoke callback — simulate no windows found

    with patch("urllib.request.urlopen", return_value=mock_cm), \
         patch("win32gui.EnumWindows", side_effect=fake_enum_no_windows), \
         patch("ctypes.windll.user32.EnumWindows", side_effect=fake_enum_no_windows):
        target = find_existing_browser_target("youtube")

        assert target["found"] is True
        assert target["is_target_domain"] is True
        assert target["is_cdp_active"] is True
        assert target["target_tab_id"] == "tab_yt_999"
        assert "youtube.com" in target["tab_url"]


def test_tab_deduplication_open_youtube_profile_2():
    """
    Test tab deduplication by mocking an open YouTube tab in Chrome Profile 2
    and verifying no new browser process is launched.
    """
    mock_windows = [(99999, "YouTube - Profile 2 - Google Chrome")]

    def fake_enum_windows(callback, extra):
        for hwnd, title in mock_windows:
            # Simulate enum_cb behavior inside find_existing_browser_target
            with patch("win32gui.GetClassName", return_value="Chrome_WidgetWin_1"), \
                 patch("win32gui.GetWindowText", return_value=title), \
                 patch("win32gui.IsWindowVisible", return_value=True):
                callback(hwnd, extra)

    with patch("win32gui.EnumWindows", side_effect=fake_enum_windows), \
         patch("services.automation.browser_controller.focus_window_win32", return_value=True), \
         patch("subprocess.Popen") as mock_popen:

        result = open_or_deduplicate_browser_target("youtube.com")

        # Assert no new chrome process spawned
        assert result["new_process_spawned"] is False
        assert result["action_taken"] == "focused_existing_tab"
        assert result["target_info"]["hwnd"] == 99999
        assert result["target_info"]["profile"] == "Profile 2"
        mock_popen.assert_not_called()


def test_spawn_new_process_when_zero_chrome_windows():
    """Verify that a new browser process is requested only when 0 Chrome windows/tabs exist."""
    def fake_enum_empty(callback, extra):
        pass

    with patch("win32gui.EnumWindows", side_effect=fake_enum_empty), \
         patch("urllib.request.urlopen", side_effect=Exception("CDP offline")):

        result = open_or_deduplicate_browser_target("youtube.com")

        assert result["new_process_spawned"] is True
        assert result["action_taken"] == "spawn_new_process"
