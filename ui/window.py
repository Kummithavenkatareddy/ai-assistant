"""
Sam Main Desktop Window.

Modular PySide6 Control Center adhering to the P0.14 architecture.
Cleanly decoupled from PortAudio, Kokoro, and STT internals.
"""

import sys
import threading
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QSplitter, QLabel, QFrame
)
from PySide6.QtCore import Qt, QKeyCombination
from PySide6.QtGui import QKeySequence, QShortcut
from logs.logger import logger

from ui.controllers.ui_controller import UIController
from ui.controllers.command_controller import CommandController
from ui.controllers.audio_controller import AudioController
from ui.widgets.sam_visualizer import SamVisualizerWidget
from ui.widgets.command_input import CommandInputWidget
from ui.widgets.activity_log import ActivityLogWidget
from ui.widgets.task_queue import TaskQueueWidget
from ui.widgets.system_monitor import SystemMonitorWidget
from ui.widgets.audio_status import AudioStatusWidget
from ui.widgets.confirmation_panel import ConfirmationPanelWidget
from ui.widgets.status_bar import StatusBarWidget
from ui.diagnostics.audio_diagnostics import AudioDiagnosticsWidget


class SamMainWindow(QMainWindow):
    """
    Primary Desktop Control Center for Sam AI Assistant.
    """

    def __init__(self, assistant=None, shutdown_event: threading.Event = None, parent=None):
        super().__init__(parent)
        self.assistant = assistant
        self.shutdown_event = shutdown_event or threading.Event()

        # Controllers
        self.ui_ctrl = UIController(self)
        self.cmd_ctrl = CommandController()
        self.audio_ctrl = AudioController()

        self._init_window()
        self._build_layout()
        self._bind_signals()
        self._setup_shortcuts()

    def _init_window(self):
        self.setWindowTitle("Sam — Desktop AI Control Center")
        self.resize(1100, 720)
        self.setMinimumSize(850, 550)
        self.setStyleSheet(
            "QMainWindow { background-color: #0d1117; color: #c9d1d9; }"
            "QLabel { color: #c9d1d9; font-family: 'Segoe UI', 'Consolas', sans-serif; }"
            "QSplitter::handle { background-color: #21262d; width: 2px; }"
        )

    def _build_layout(self):
        central = QWidget()
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(10, 10, 10, 6)
        root_layout.setSpacing(8)

        # Main splitter (Left: Visualizer & Audio, Right: Console & Tasks)
        splitter = QSplitter(Qt.Horizontal)

        # Left panel
        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(4, 4, 4, 4)
        left_layout.setSpacing(10)

        # Visualizer
        self.visualizer = SamVisualizerWidget()
        left_layout.addWidget(self.visualizer, alignment=Qt.AlignCenter)

        # State text
        self.lbl_current_state = QLabel("IDLE")
        self.lbl_current_state.setStyleSheet(
            "color: #00f0ff; font-weight: bold; font-size: 14px; letter-spacing: 2px;"
        )
        self.lbl_current_state.setAlignment(Qt.AlignCenter)
        left_layout.addWidget(self.lbl_current_state)

        # Spoken text banner
        self.lbl_speech = QLabel("")
        self.lbl_speech.setWordWrap(True)
        self.lbl_speech.setStyleSheet("color: #8b949e; font-size: 12px; font-style: italic; padding: 4px;")
        self.lbl_speech.setAlignment(Qt.AlignCenter)
        left_layout.addWidget(self.lbl_speech)

        # Diagnostics & Audio Status
        self.audio_diag = AudioDiagnosticsWidget()
        left_layout.addWidget(self.audio_diag)

        self.audio_status = AudioStatusWidget()
        left_layout.addWidget(self.audio_status)

        left_layout.addStretch()
        splitter.addWidget(left_panel)

        # Right panel
        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(4, 4, 4, 4)
        right_layout.setSpacing(8)

        # Confirmation card
        self.confirmation_panel = ConfirmationPanelWidget()
        right_layout.addWidget(self.confirmation_panel)

        # Split console and task queue
        right_splitter = QSplitter(Qt.Vertical)
        self.activity_log = ActivityLogWidget()
        right_splitter.addWidget(self.activity_log)

        self.task_queue = TaskQueueWidget()
        right_splitter.addWidget(self.task_queue)
        right_splitter.setSizes([450, 150])

        right_layout.addWidget(right_splitter, stretch=1)
        splitter.addWidget(right_panel)

        splitter.setSizes([340, 760])
        root_layout.addWidget(splitter, stretch=1)

        # Bottom Input Dock
        self.cmd_input = CommandInputWidget()
        root_layout.addWidget(self.cmd_input)

        # Bottom Strip (System monitor + Status bar)
        bottom_strip = QHBoxLayout()
        self.status_bar = StatusBarWidget()
        bottom_strip.addWidget(self.status_bar, stretch=1)

        self.sys_monitor = SystemMonitorWidget()
        bottom_strip.addWidget(self.sys_monitor)
        root_layout.addLayout(bottom_strip)

        self.setCentralWidget(central)

    def _bind_signals(self):
        # Command Input
        self.cmd_input.sig_submit_text.connect(self._on_text_command)
        self.cmd_input.sig_start_ptt.connect(self.audio_ctrl.start_push_to_talk)
        self.cmd_input.sig_stop_ptt.connect(self.audio_ctrl.stop_push_to_talk)

        # Audio Diagnostics Buttons
        self.audio_diag.sig_test_speaker.connect(self.audio_ctrl.test_speaker)
        self.audio_diag.sig_test_voice.connect(lambda: self.audio_ctrl.test_voice("Hello. This is Sam."))
        self.audio_diag.sig_stop_audio.connect(self.audio_ctrl.stop_all_audio)

        # UIController Bridge -> Widgets
        self.ui_ctrl.sig_state_changed.connect(self._on_state_changed)
        self.ui_ctrl.sig_tts_state.connect(self._on_tts_state)
        self.ui_ctrl.sig_mic_level.connect(self._on_mic_level)
        self.ui_ctrl.sig_command_submitted.connect(self._on_command_logged)
        self.ui_ctrl.sig_task_updated.connect(self._on_task_updated)
        self.ui_ctrl.sig_confirmation_required.connect(self._on_confirmation_required)

    def _setup_shortcuts(self):
        # Esc to stop all audio
        esc_shortcut = QShortcut(QKeySequence(Qt.Key_Escape), self)
        esc_shortcut.activated.connect(self.audio_ctrl.stop_all_audio)

    def _on_text_command(self, text: str):
        self.activity_log.append_log(f"User: {text}", level="INPUT")
        self.cmd_ctrl.submit_text_command(text)

    def _on_state_changed(self, state: str, data: dict):
        self.lbl_current_state.setText(state.upper())
        self.visualizer.set_state(state)
        color = "#00f0ff" if state in ("IDLE", "SPEAKING") else ("#00e676" if state == "LISTENING" else "#bd93f9")
        self.lbl_current_state.setStyleSheet(f"color: {color}; font-weight: bold; font-size: 14px; letter-spacing: 2px;")
        self.activity_log.append_log(f"System state -> {state.upper()}", level="STATE")

    def _on_tts_state(self, event_type: str, data: dict):
        state = data.get("state", event_type.replace("TTS_", ""))
        req_id = data.get("request_id", "")
        text = data.get("text", "")

        self.audio_status.set_tts_state(state)
        self.audio_diag.set_last_playback(req_id, state)

        if state in ("PLAYING", "DRAINING"):
            self.visualizer.set_state("SPEAKING")
            if text:
                self.lbl_speech.setText(f"“{text}”")
        elif state == "COMPLETED":
            self.visualizer.set_state("IDLE")

        self.activity_log.append_log(f"TTS [{req_id}] {state}", level="TTS")

    def _on_mic_level(self, rms: float):
        self.audio_status.set_mic_level(rms)
        self.visualizer.set_mic_level(rms)

    def _on_command_logged(self, req_id: str, text: str):
        self.activity_log.append_log(f"Command [{req_id}]: {text}", level="TASK")

    def _on_task_updated(self, event_type: str, data: dict):
        task_id = data.get("task_id", "")
        status = data.get("status", event_type.replace("TASK_", ""))
        cmd = data.get("command", "")
        self.task_queue.update_task(task_id, cmd, status)
        self.activity_log.append_log(f"Task [{task_id}] -> {status}", level="TASK")

    def _on_confirmation_required(self, data: dict):
        conf_id = data.get("confirmation_id", "")
        prompt = data.get("prompt", "Please confirm execution of this action.")
        self.confirmation_panel.show_confirmation(conf_id, prompt)

    def closeEvent(self, event):
        """Clean application shutdown."""
        logger.info("[MAIN] Close event received on SamMainWindow.")
        self.shutdown_event.set()
        self.audio_ctrl.stop_all_audio()
        super().closeEvent(event)
