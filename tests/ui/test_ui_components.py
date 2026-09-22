"""
Unit tests for Sam Desktop UI components.
"""

import sys
import pytest
from PySide6.QtWidgets import QApplication
from ui.widgets.sam_visualizer import SamVisualizerWidget
from ui.widgets.command_input import CommandInputWidget
from ui.widgets.activity_log import ActivityLogWidget
from ui.widgets.task_queue import TaskQueueWidget
from ui.widgets.system_monitor import SystemMonitorWidget
from ui.widgets.audio_status import AudioStatusWidget
from ui.widgets.confirmation_panel import ConfirmationPanelWidget
from ui.widgets.status_bar import StatusBarWidget
from ui.diagnostics.audio_diagnostics import AudioDiagnosticsWidget
from ui.window import SamMainWindow
from ui.controllers.command_controller import CommandController
from ui.controllers.audio_controller import AudioController


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


def test_visualizer_states(qapp):
    vis = SamVisualizerWidget()
    vis.set_state("IDLE")
    assert vis._state == "IDLE"
    vis.set_state("SPEAKING")
    assert vis._state == "SPEAKING"
    vis.set_state("LISTENING")
    assert vis._state == "LISTENING"


def test_command_input_signals(qapp):
    widget = CommandInputWidget()
    received = []
    widget.sig_submit_text.connect(lambda t: received.append(t))
    widget.input_field.setText("hello sam")
    widget._on_send()
    assert len(received) == 1
    assert received[0] == "hello sam"
    assert widget.input_field.text() == ""


def test_activity_log(qapp):
    log = ActivityLogWidget()
    log.append_log("Test message", level="INFO")
    assert "Test message" in log.console.toHtml()
    log.clear_logs()
    assert log.console.toPlainText() == ""


def test_confirmation_panel(qapp):
    panel = ConfirmationPanelWidget()
    assert not panel.isVisible()
    panel.show_confirmation("conf_123", "Send message to Reddy?")
    assert panel.isVisible()
    assert "Send message" in panel.lbl_description.text()
    panel.hide_confirmation()
    assert not panel.isVisible()


def test_main_window_instantiation(qapp):
    win = SamMainWindow()
    assert win.windowTitle() == "Sam — Desktop AI Control Center"
    assert win.visualizer is not None
    assert win.cmd_input is not None
    assert win.activity_log is not None
    assert win.audio_diag is not None
    win.close()


def test_audio_diagnostics_button_clicks(qapp, monkeypatch):
    called = []
    monkeypatch.setattr(AudioController, "test_speaker", lambda self: called.append("SPEAKER"))
    monkeypatch.setattr(AudioController, "test_voice", lambda self, txt="": called.append("VOICE"))
    monkeypatch.setattr(AudioController, "stop_all_audio", lambda self: called.append("STOP"))

    win = SamMainWindow()

    win.audio_diag.btn_test_spk.click()
    assert "SPEAKER" in called

    win.audio_diag.btn_test_voc.click()
    assert "VOICE" in called

    win.audio_diag.btn_stop.click()
    assert "STOP" in called
    win.close()
