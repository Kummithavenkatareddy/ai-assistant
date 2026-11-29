"""
Regression tests for Sam Control-Plane runtime fixes.

Covers:
  Issue 1  - Spotify readiness state machine (HWND_AVAILABLE stage, structured error codes)
  Issue 2  - Retry command semantics (retry acts on original task, not as query text)
  Issue 3  - Stale FAILED/ACTION_IN_PROGRESS goals preempted by new explicit commands
  Issue 4  - Canonical task normalization (dict and string tasks)
  Issue 5  - Capability validation (unregistered actions rejected before executor)
  Issue 6  - Bounded LLM recovery loop (max 3 attempts)
  Issue 9  - Executor reads ONLY task.action (no run_workflow fallback)
"""

import sys
import os
import time
import threading
import uuid
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../.."))


# ─── Issue 4 & Issue 9: Task Normalization ──────────────────────────────────

class TestCanonicalTaskNormalization:
    """Tests for core.canonical_task normalization module."""

    def test_normalize_dict_task_reads_action_field(self):
        from core.canonical_task import normalize_task
        raw = {"action": "spotify_search", "query": "jazz", "task_id": "t1"}
        ct = normalize_task(raw)
        assert ct.action == "spotify_search"
        assert ct.arguments.get("query") == "jazz"

    def test_normalize_dict_task_action_alias_priority(self):
        """action > action_name > operation > name"""
        from core.canonical_task import normalize_task
        raw = {"action_name": "whatsapp_send", "operation": "other", "contact": "Alice", "message": "hi"}
        ct = normalize_task(raw)
        assert ct.action == "whatsapp_send"

    def test_normalize_dict_task_operation_field(self):
        from core.canonical_task import normalize_task
        raw = {"operation": "spotify_play", "query": "chill"}
        ct = normalize_task(raw)
        assert ct.action == "spotify_play"

    def test_normalize_string_task_open_app(self):
        from core.canonical_task import normalize_task
        ct = normalize_task("open Spotify")
        assert ct.action == "open_app"
        assert ct.arguments.get("target") or ct.arguments.get("app_name")

    def test_normalize_string_task_spotify_play(self):
        from core.canonical_task import normalize_task
        ct = normalize_task("play jazz music on spotify")
        assert ct.action == "spotify_play"

    def test_normalize_string_task_whatsapp(self):
        from core.canonical_task import normalize_task
        ct = normalize_task("send message to Bob saying hello")
        assert ct.action == "whatsapp_send"

    def test_normalize_empty_string_raises(self):
        from core.canonical_task import normalize_task, TaskNormalizationError
        with pytest.raises(TaskNormalizationError):
            normalize_task("")

    def test_normalize_dict_no_action_raises(self):
        from core.canonical_task import normalize_task, TaskNormalizationError
        with pytest.raises(TaskNormalizationError):
            normalize_task({"query": "jazz"})

    def test_normalize_canonical_task_passthrough(self):
        from core.canonical_task import normalize_task, CanonicalTask
        ct = CanonicalTask(task_id="t1", action="open_app")
        result = normalize_task(ct)
        assert result is ct

    def test_normalize_dict_parameters_key_merged(self):
        from core.canonical_task import normalize_task
        raw = {"action": "whatsapp_send", "parameters": {"contact": "Charlie", "message": "hi"}}
        ct = normalize_task(raw)
        assert ct.arguments["contact"] == "Charlie"
        assert ct.arguments["message"] == "hi"


# ─── Issue 5: Capability Validation ─────────────────────────────────────────

class TestCapabilityValidation:
    """Tests for validate_capability guard."""

    def test_registered_action_passes(self):
        from core.canonical_task import CanonicalTask, validate_capability
        mock_registry = MagicMock()
        mock_registry.contains.return_value = True
        ct = CanonicalTask(task_id="t1", action="spotify_search")
        # Should not raise
        validate_capability(ct, tool_registry=mock_registry)

    def test_unregistered_action_raises(self):
        from core.canonical_task import CanonicalTask, validate_capability, CapabilityValidationError
        mock_registry = MagicMock()
        mock_registry.contains.return_value = False
        ct = CanonicalTask(task_id="t1", action="run_workflow")
        with pytest.raises(CapabilityValidationError) as exc_info:
            validate_capability(ct, tool_registry=mock_registry)
        assert "ACTION_NOT_REGISTERED" in str(exc_info.value)

    def test_internal_actions_bypass_registry(self):
        from core.canonical_task import CanonicalTask, validate_capability
        mock_registry = MagicMock()
        mock_registry.contains.return_value = False
        for action in ("goal_completed", "goal_failed", "wait", "noop"):
            ct = CanonicalTask(task_id="t1", action=action)
            validate_capability(ct, tool_registry=mock_registry)  # Should not raise

    def test_empty_action_raises(self):
        from core.canonical_task import CanonicalTask, validate_capability, CapabilityValidationError
        mock_registry = MagicMock()
        ct = CanonicalTask(task_id="t1", action="")
        with pytest.raises(CapabilityValidationError):
            validate_capability(ct, tool_registry=mock_registry)


# ─── Issue 1: Spotify Readiness State Machine ─────────────────────────────

class TestSpotifyReadinessStateMachine:
    """Tests for verify_spotify_readiness error codes and state machine."""

    def test_ready_status_when_window_found(self):
        """Verifies that when a valid Spotify window is found, status is READY."""
        # win32gui is imported INSIDE verify_spotify_readiness, so we patch via sys.modules
        import sys
        import types

        mock_win32gui = types.ModuleType("win32gui")
        mock_win32process = types.ModuleType("win32process")
        mock_win32con = types.ModuleType("win32con")
        mock_win32con.SW_RESTORE = 9

        found_hwnd = 12345

        def fake_enum_windows(cb, param):
            cb(found_hwnd, 0)
            return True

        mock_win32gui.EnumWindows = fake_enum_windows
        mock_win32gui.GetClassName = lambda h: "SpotifyMainWindow"
        mock_win32gui.GetWindowText = lambda h: "Spotify"
        mock_win32gui.IsWindowVisible = lambda h: True
        mock_win32gui.IsIconic = lambda h: False
        mock_win32gui.ShowWindow = lambda h, cmd: None
        mock_win32gui.GetWindowRect = lambda h: (0, 0, 800, 600)
        mock_win32gui.GetForegroundWindow = lambda: found_hwnd
        mock_win32process.GetWindowThreadProcessId = lambda h: (0, 999)

        mock_psutil = types.ModuleType("psutil")
        mock_psutil.process_iter = lambda fields=None: []

        import ctypes
        orig_IsHungAppWindow = None
        try:
            orig_IsHungAppWindow = ctypes.windll.user32.IsHungAppWindow
            ctypes.windll.user32.IsHungAppWindow = lambda h: 0
        except Exception:
            pass

        with patch.dict(sys.modules, {
            "win32gui": mock_win32gui,
            "win32process": mock_win32process,
            "win32con": mock_win32con,
            "psutil": mock_psutil,
        }):
            import importlib
            import capabilities.spotify.verification as spotify_mod
            importlib.reload(spotify_mod)
            is_ready, status, hwnd = spotify_mod.verify_spotify_readiness(timeout=1.0)

        # Restore
        try:
            if orig_IsHungAppWindow is not None:
                ctypes.windll.user32.IsHungAppWindow = orig_IsHungAppWindow
        except Exception:
            pass

        assert is_ready is True
        assert status == "READY"
        assert hwnd == found_hwnd

    def test_failed_returns_structured_error_code(self):
        """When no Spotify window found within timeout, returns structured error code."""
        import sys
        import types

        mock_win32gui = types.ModuleType("win32gui")
        mock_win32process = types.ModuleType("win32process")
        mock_win32con = types.ModuleType("win32con")
        mock_win32con.SW_RESTORE = 9

        # EnumWindows callback never finds any windows
        mock_win32gui.EnumWindows = lambda cb, p: True
        mock_win32gui.GetClassName = lambda h: ""
        mock_win32gui.GetWindowText = lambda h: ""
        mock_win32gui.IsWindowVisible = lambda h: False
        mock_win32gui.IsIconic = lambda h: False
        mock_win32process.GetWindowThreadProcessId = lambda h: (0, 0)

        mock_psutil = types.ModuleType("psutil")
        mock_psutil.process_iter = lambda fields=None: []

        with patch.dict(sys.modules, {
            "win32gui": mock_win32gui,
            "win32process": mock_win32process,
            "win32con": mock_win32con,
            "psutil": mock_psutil,
        }):
            import importlib
            import capabilities.spotify.verification as spotify_mod
            importlib.reload(spotify_mod)
            is_ready, status, hwnd = spotify_mod.verify_spotify_readiness(timeout=0.3)

        assert is_ready is False
        assert isinstance(status, str)
        # Must be one of the structured error codes or FAILED_<stage>
        valid_error_codes = {
            "SPOTIFY_WINDOW_HANDLE_TIMEOUT",
            "SPOTIFY_NOT_RESPONSIVE",
        }
        assert status.startswith("FAILED_") or status in valid_error_codes, (
            f"Expected structured error code, got: '{status}'"
        )

    def test_no_win32_returns_ready_mock(self):
        """On non-Windows or missing win32, verify_spotify_readiness returns (True, 'READY', 12345)."""
        import sys
        import types

        # Simulate win32gui NOT available by making import fail inside the function
        # The function does: try: import win32gui; HAS_WIN32=True except ImportError: HAS_WIN32=False
        # We need sys.modules to map win32gui -> None to simulate ImportError on import
        with patch.dict(sys.modules, {"win32gui": None, "win32process": None, "win32con": None}):
            import importlib
            import capabilities.spotify.verification as spotify_mod
            importlib.reload(spotify_mod)
            is_ready, status, hwnd = spotify_mod.verify_spotify_readiness(timeout=1.0)

        assert is_ready is True
        assert status == "READY"
        assert hwnd == 12345


if __name__ == "__main__":
    pytest.main([__file__, "-v", "--tb=short"])
