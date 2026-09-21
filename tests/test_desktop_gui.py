"""
Tests for Sam Desktop Control Center (PySide6 GUI).
Validates GUI launch, command submission, push-to-talk, task queue updates,
visualizer transitions, confirmation flow, telemetry, and clean shutdown.
"""

import os
import sys
import threading
from unittest.mock import MagicMock, patch

import pytest

# Ensure Qt runs offscreen for deterministic test execution
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt

# Ensure a single QApplication instance for test process
app = QApplication.instance() or QApplication(sys.argv)

from ui.sam_control_center import SamMainWindow
from ui.visualizer import SamVisualizerWidget
from ui.event_bridge import UIEventBridge


@pytest.fixture
def mock_assistant():
    mock = MagicMock()
    mock.shutdown_event = threading.Event()
    mock.wake_word = MagicMock()
    mock.wake_word.engine = MagicMock()
    return mock


@pytest.fixture
def gui_window(mock_assistant):
    window = SamMainWindow(
        assistant_manager=mock_assistant,
        shutdown_event=mock_assistant.shutdown_event,
        auto_start_monitor=False
    )
    window.show()
    app.processEvents()
    yield window
    window.close()
    app.processEvents()


def test_gui_launches_and_initializes(gui_window):
    """Verifies that SamMainWindow initializes cleanly with all sub-widgets."""
    assert gui_window.isVisible()
    assert "Sam AI Assistant" in gui_window.windowTitle()
    assert gui_window.visualizer is not None
    assert isinstance(gui_window.visualizer, SamVisualizerWidget)
    assert gui_window.task_table is not None
    assert gui_window.activity_log is not None
    assert gui_window.cmd_input is not None
    assert gui_window.btn_send is not None
    assert gui_window.btn_ptt is not None
    assert gui_window.btn_mic_toggle is not None
    assert gui_window.confirmation_frame is not None
    assert not gui_window.confirmation_frame.isVisible()


def test_text_command_enter_submits_to_unified_pipeline(gui_window):
    """Verifies typing command and pressing Enter submits to UnifiedInputPipeline."""
    with patch("core.unified_input_pipeline.UnifiedInputPipeline.submit") as mock_submit:
        mock_submit.return_value = "req_test123"
        gui_window.cmd_input.setText("open youtube")
        # Trigger returnPressed signal
        gui_window.cmd_input.returnPressed.emit()
        app.processEvents()

        mock_submit.assert_called_once_with(source="TEXT", text="open youtube")
        # Textbox should be cleared
        assert gui_window.cmd_input.text() == ""


def test_text_command_send_button_submits(gui_window):
    """Verifies typing command and clicking Send button submits to UnifiedInputPipeline."""
    with patch("core.unified_input_pipeline.UnifiedInputPipeline.submit") as mock_submit:
        mock_submit.return_value = "req_test456"
        gui_window.cmd_input.setText("status")
        gui_window.btn_send.click()
        app.processEvents()

        mock_submit.assert_called_once_with(source="TEXT", text="status")
        assert gui_window.cmd_input.text() == ""


def test_push_to_talk_workflow(gui_window):
    """Verifies Push-to-Talk button press starts recording and release stops."""
    with patch.object(gui_window.ptt_controller, "start_push_to_talk") as mock_start, \
         patch.object(gui_window.ptt_controller, "stop_push_to_talk") as mock_stop:
        # Mouse down simulation
        gui_window.btn_ptt.pressed.emit()
        app.processEvents()
        mock_start.assert_called_once()
        assert "LISTENING" in gui_window.btn_ptt.text()

        # Mouse up simulation
        gui_window.btn_ptt.released.emit()
        app.processEvents()
        mock_stop.assert_called_once()
        assert gui_window.btn_ptt.text() == "HOLD TO TALK"


def test_task_queue_and_lifecycle_updates(gui_window):
    """Verifies that task lifecycle events update rows in the task queue table."""
    # 1. TASK_QUEUED
    task_data = {"task_id": "t_101", "command": "send message to Harshith", "status": "QUEUED"}
    gui_window.event_bridge.task_queued.emit(task_data)
    app.processEvents()

    assert gui_window.task_table.rowCount() == 1
    assert gui_window.task_table.item(0, 0).text() == "QUEUED"
    assert gui_window.task_table.item(0, 1).text() == "send message to Harshith"

    # 2. TASK_STARTED
    gui_window.event_bridge.task_started.emit({"task_id": "t_101", "command": "send message to Harshith"})
    app.processEvents()
    assert gui_window.task_table.item(0, 0).text() == "RUNNING"

    # 3. TASK_COMPLETED
    gui_window.event_bridge.task_completed.emit({"task_id": "t_101", "command": "send message to Harshith"})
    app.processEvents()
    assert gui_window.task_table.item(0, 0).text() == "COMPLETED"


def test_task_failure_updates_ui(gui_window):
    """Verifies failed task is marked as FAILED in queue."""
    task_data = {"task_id": "t_102", "command": "open invalid_app", "status": "QUEUED"}
    gui_window.event_bridge.task_queued.emit(task_data)
    app.processEvents()

    gui_window.event_bridge.task_failed.emit({"task_id": "t_102", "command": "open invalid_app", "error": "APP_NOT_FOUND"})
    app.processEvents()
    assert gui_window.task_table.item(0, 0).text() == "FAILED"


def test_task_cancelled_updates_ui(gui_window):
    """Verifies cancelled task is marked as CANCELLED in queue."""
    task_data = {"task_id": "t_103", "command": "cancelable task", "status": "QUEUED"}
    gui_window.event_bridge.task_queued.emit(task_data)
    app.processEvents()

    gui_window.event_bridge.task_cancelled.emit({"task_id": "t_103", "command": "cancelable task"})
    app.processEvents()
    assert gui_window.task_table.item(0, 0).text() == "CANCELLED"


def test_visualizer_state_transitions(gui_window):
    """Verifies visualizer and header state badges update across states."""
    states = ["IDLE", "LISTENING", "THINKING", "SPEAKING", "EXECUTING", "WAITING_FOR_CONFIRMATION", "ERROR"]
    for st in states:
        gui_window.event_bridge.state_changed.emit(st, {"action": "test"})
        app.processEvents()
        assert gui_window.visualizer.state == st
        assert gui_window.state_badge.text() == st

    # Amplitude update
    gui_window.event_bridge.audio_rms_updated.emit(0.75)
    app.processEvents()
    assert gui_window.visualizer._target_amplitude == pytest.approx(0.75, rel=1e-2)


def test_confirmation_dialog_appear_and_confirm(gui_window):
    """Verifies confirmation dialog appears and clicking CONFIRM calls ConfirmationManager."""
    with patch("core.confirmation_manager.ConfirmationManager.resolve_explicit") as mock_resolve:
        conf_data = {
            "confirmation_id": "c_999",
            "goal_id": "g_123",
            "action": "send_whatsapp",
            "prompt": "Send WhatsApp message to Harshith?",
            "parameters": {"message": "hello"}
        }
        gui_window.event_bridge.confirmation_requested.emit(conf_data)
        app.processEvents()

        assert gui_window.confirmation_frame.isVisible()
        assert "Send WhatsApp message" in gui_window.conf_text_lbl.text()

        # Click confirm button
        gui_window.btn_accept_conf.click()
        app.processEvents()

        mock_resolve.assert_called_once_with("CONFIRMED", reason="User clicked CONFIRM in GUI")
        assert not gui_window.confirmation_frame.isVisible()


def test_confirmation_dialog_cancel(gui_window):
    """Verifies confirmation dialog appears and clicking CANCEL calls ConfirmationManager with REJECTED."""
    with patch("core.confirmation_manager.ConfirmationManager.resolve_explicit") as mock_resolve:
        conf_data = {
            "confirmation_id": "c_998",
            "goal_id": "g_456",
            "action": "terminal_run",
            "prompt": "Execute command: rm -rf?",
            "parameters": {}
        }
        gui_window.event_bridge.confirmation_requested.emit(conf_data)
        app.processEvents()

        assert gui_window.confirmation_frame.isVisible()

        # Click cancel button
        gui_window.btn_cancel_conf.click()
        app.processEvents()

        mock_resolve.assert_called_once_with("REJECTED", reason="User clicked CANCEL in GUI")
        assert not gui_window.confirmation_frame.isVisible()


def test_mic_toggle_updates_ui(gui_window):
    """Verifies MIC toggle button flips state and changes badges."""
    # Default is ON
    assert "MIC ON" in gui_window.btn_mic_toggle.text()

    gui_window.btn_mic_toggle.click()
    app.processEvents()
    assert "MIC OFF" in gui_window.btn_mic_toggle.text()
    assert "MUTED" in gui_window.mic_status_badge.text()

    # Toggle back ON
    gui_window.btn_mic_toggle.click()
    app.processEvents()
    assert "MIC ON" in gui_window.btn_mic_toggle.text()
    assert "CONNECTED" in gui_window.mic_status_badge.text()


def test_system_telemetry_updates(gui_window):
    """Verifies system metrics signals update the status bar labels."""
    metrics = {
        "cpu_percent": 35.0,
        "ram_used_gb": 8.5,
        "ram_total_gb": 32.0,
        "gpu_status": "RTX 4090",
        "fast_model": "READY",
        "heavy_model": "LOADING",
        "stt_status": "READY",
        "tts_status": "SPEAKING",
        "mic_status": "Connected",
        "wake_status": "Listening",
    }
    gui_window.sys_monitor.metrics_updated.emit(metrics)
    app.processEvents()

    assert "35%" in gui_window.cpu_lbl.text()
    assert "8.5/32.0GB" in gui_window.ram_lbl.text()
    assert "RTX 4090" in gui_window.gpu_lbl.text()
    assert "READY" in gui_window.fast_model_lbl.text()
    assert "LOADING" in gui_window.heavy_model_lbl.text()
    assert "SPEAKING" in gui_window.tts_lbl.text()


def test_cancel_active_goal_compatibility(gui_window):
    """Verifies cancel_active_goal does not raise NameError and delegates to ExecutiveAgent."""
    with patch("core.executive_agent.get_executive_agent") as mock_get_agent:
        mock_agent = MagicMock()
        mock_goal = MagicMock()
        mock_goal.goal_id = "goal_test_99"
        mock_agent._get_active_goal.return_value = mock_goal
        mock_get_agent.return_value = mock_agent

        gui_window.cancel_active_goal("testing")
        mock_agent.cancel_goal.assert_called_once_with("goal_test_99", reason="testing")


def test_clean_shutdown_on_close(gui_window, mock_assistant):
    """Verifies closing window stops monitor and sets shutdown_event."""
    gui_window.close()
    app.processEvents()
    assert mock_assistant.shutdown_event.is_set()


def test_end_to_end_real_pipeline_submission(gui_window):
    """Verifies end-to-end flow: GUI textbox -> UnifiedInputPipeline -> TaskScheduler -> UI Task Queue."""
    import time
    with patch("core.task_scheduler.TaskScheduler._dispatch_task_execution"):
        gui_window.cmd_input.setText("hello sam")
        gui_window.btn_send.click()
        app.processEvents()

        for _ in range(25):
            app.processEvents()
            if gui_window.task_table.rowCount() > 0:
                break
            time.sleep(0.05)

        assert gui_window.task_table.rowCount() >= 1
        found = False
        for row in range(gui_window.task_table.rowCount()):
            item = gui_window.task_table.item(row, 1)
            if item and "hello sam" in item.text():
                found = True
                break
        assert found is True
