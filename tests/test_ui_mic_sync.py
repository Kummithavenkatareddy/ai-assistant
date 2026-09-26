"""
Tests for Sam Desktop Control Center UI Microphone State Synchronization.

Validates:
1. Startup: If AudioInputRuntime is running, UI displays 'MIC: ON'.
2. Startup: If AudioInputRuntime is stopped, UI displays 'MIC: OFF'.
3. First click from actual ON toggles AudioInputRuntime to stopped and UI to 'MIC: OFF'.
4. First click from actual OFF toggles AudioInputRuntime to running and UI to 'MIC: ON'.
5. Zero required 'synchronization clicks' (no INITIALISING -> OFF -> ON double-click).
6. UI state reflects real runtime state without stale caching.
7. External state transitions from EventBus update the UI badge immediately.
"""

import os
import sys
import threading
from unittest.mock import MagicMock, patch
import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv)

from ui.window import SamMainWindow
from ui.widgets.command_input import CommandInputWidget
from voice_runtime.audio_input_runtime import AudioInputRuntime, get_audio_input_runtime


class DummyAudioInputRuntime:
    """Mock runtime allowing deterministic toggle testing without physical audio hardware."""

    def __init__(self, initially_streaming: bool = True):
        self._streaming = initially_streaming

    def is_streaming(self) -> bool:
        return self._streaming

    @property
    def is_running(self) -> bool:
        return self._streaming

    def start(self) -> bool:
        self._streaming = True
        return True

    def stop(self) -> None:
        self._streaming = False


@pytest.fixture
def mock_assistant():
    from services.config_manager import get_config_manager
    mock = MagicMock()
    mock.shutdown_event = threading.Event()
    mock.config = get_config_manager()
    return mock


def test_01_command_input_widget_states():
    """Direct unit tests for CommandInputWidget mic status rendering."""
    w = CommandInputWidget()
    
    # 1. Defaults to INITIALIZING
    assert w.get_mic_status() in ("INITIALIZING", "INITIALISING")
    assert "INITIALIZING" in w.btn_mic_toggle.text()

    # 2. Transition to ON
    w.set_mic_status("ON")
    assert w.get_mic_status() == "ON"
    assert w.btn_mic_toggle.text() == "MIC: ON"

    # 3. Transition to OFF
    w.set_mic_status("OFF")
    assert w.get_mic_status() == "OFF"
    assert w.btn_mic_toggle.text() == "MIC: OFF"

    # 4. Ready alias maps to ON
    w.set_mic_status("READY")
    assert w.btn_mic_toggle.text() == "MIC: ON"


def test_02_startup_sync_when_runtime_running(mock_assistant):
    """When AudioInputRuntime is running at startup, UI displays 'MIC: ON' immediately."""
    dummy_rt = DummyAudioInputRuntime(initially_streaming=True)

    with patch("voice_runtime.audio_input_runtime.get_audio_input_runtime", return_value=dummy_rt), \
         patch("ui.controllers.audio_controller.get_audio_input_runtime", return_value=dummy_rt):
        win = SamMainWindow(assistant=mock_assistant)
        app.processEvents()

        # UI must reflect real runtime state = ON, not INITIALIZING
        assert win.cmd_input.get_mic_status() == "ON"
        assert win.cmd_input.btn_mic_toggle.text() == "MIC: ON"


def test_03_startup_sync_when_runtime_stopped(mock_assistant):
    """When AudioInputRuntime is stopped at startup, UI displays 'MIC: OFF' immediately."""
    dummy_rt = DummyAudioInputRuntime(initially_streaming=False)

    with patch("voice_runtime.audio_input_runtime.get_audio_input_runtime", return_value=dummy_rt), \
         patch("ui.controllers.audio_controller.get_audio_input_runtime", return_value=dummy_rt):
        win = SamMainWindow(assistant=mock_assistant)
        app.processEvents()

        # UI must reflect real runtime state = OFF
        assert win.cmd_input.get_mic_status() == "OFF"
        assert win.cmd_input.btn_mic_toggle.text() == "MIC: OFF"


def test_04_first_click_from_on_toggles_to_off(mock_assistant):
    """First click from ON must stop the runtime and display OFF with NO double click."""
    dummy_rt = DummyAudioInputRuntime(initially_streaming=True)

    with patch("voice_runtime.audio_input_runtime.get_audio_input_runtime", return_value=dummy_rt), \
         patch("ui.controllers.audio_controller.get_audio_input_runtime", return_value=dummy_rt):
        win = SamMainWindow(assistant=mock_assistant)
        app.processEvents()

        assert dummy_rt.is_streaming() is True
        assert win.cmd_input.btn_mic_toggle.text() == "MIC: ON"

        # FIRST CLICK
        win.cmd_input.btn_mic_toggle.click()
        app.processEvents()

        # Must immediately be OFF
        assert dummy_rt.is_streaming() is False
        assert win.cmd_input.get_mic_status() == "OFF"
        assert win.cmd_input.btn_mic_toggle.text() == "MIC: OFF"


def test_05_first_click_from_off_toggles_to_on(mock_assistant):
    """First click from OFF must start the runtime and display ON."""
    dummy_rt = DummyAudioInputRuntime(initially_streaming=False)

    with patch("voice_runtime.audio_input_runtime.get_audio_input_runtime", return_value=dummy_rt), \
         patch("ui.controllers.audio_controller.get_audio_input_runtime", return_value=dummy_rt):
        win = SamMainWindow(assistant=mock_assistant)
        app.processEvents()

        assert dummy_rt.is_streaming() is False
        assert win.cmd_input.btn_mic_toggle.text() == "MIC: OFF"

        # FIRST CLICK
        win.cmd_input.btn_mic_toggle.click()
        app.processEvents()

        # Must immediately be ON
        assert dummy_rt.is_streaming() is True
        assert win.cmd_input.get_mic_status() == "ON"
        assert win.cmd_input.btn_mic_toggle.text() == "MIC: ON"


def test_06_subsequent_toggles_maintain_strict_synchronization(mock_assistant):
    """Multiple sequential toggles stay strictly synchronized with the hardware runtime."""
    dummy_rt = DummyAudioInputRuntime(initially_streaming=True)

    with patch("voice_runtime.audio_input_runtime.get_audio_input_runtime", return_value=dummy_rt), \
         patch("ui.controllers.audio_controller.get_audio_input_runtime", return_value=dummy_rt):
        win = SamMainWindow(assistant=mock_assistant)
        app.processEvents()

        # Startup: ON
        assert win.cmd_input.btn_mic_toggle.text() == "MIC: ON"
        assert dummy_rt.is_streaming() is True

        # Click 1: -> OFF
        win.cmd_input.btn_mic_toggle.click()
        app.processEvents()
        assert win.cmd_input.btn_mic_toggle.text() == "MIC: OFF"
        assert dummy_rt.is_streaming() is False

        # Click 2: -> ON
        win.cmd_input.btn_mic_toggle.click()
        app.processEvents()
        assert win.cmd_input.btn_mic_toggle.text() == "MIC: ON"
        assert dummy_rt.is_streaming() is True

        # Click 3: -> OFF
        win.cmd_input.btn_mic_toggle.click()
        app.processEvents()
        assert win.cmd_input.btn_mic_toggle.text() == "MIC: OFF"
        assert dummy_rt.is_streaming() is False


def test_07_event_bus_mic_status_updates_ui_badge(mock_assistant):
    """External state events on the UI event bus update the badge in real time."""
    dummy_rt = DummyAudioInputRuntime(initially_streaming=True)

    with patch("voice_runtime.audio_input_runtime.get_audio_input_runtime", return_value=dummy_rt), \
         patch("ui.controllers.audio_controller.get_audio_input_runtime", return_value=dummy_rt):
        win = SamMainWindow(assistant=mock_assistant)
        app.processEvents()

        assert win.cmd_input.btn_mic_toggle.text() == "MIC: ON"

        # Emit external MIC_LEVEL event with status="RECEIVING"
        from ui.events.event_bus import get_ui_event_bus
        from ui.events.events import EventType

        get_ui_event_bus().publish(EventType.MIC_LEVEL.value, {"rms": 0.5, "status": "RECEIVING"})
        app.processEvents()

        assert win.cmd_input.btn_mic_toggle.text() == "MIC: RECEIVING"
