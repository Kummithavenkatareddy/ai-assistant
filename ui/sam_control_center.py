"""
Sam Desktop Control Center (Canonical Desktop GUI).

Standalone PySide6 application providing a futuristic developer-console interface
with central animated visualizer, activity stream, task queue, system telemetry,
unified text input, push-to-talk, and non-blocking confirmation cards.
"""

import sys
import time
from typing import Optional, Any, List, Dict

from PySide6.QtCore import Qt, QTimer, Slot, QSize
from PySide6.QtGui import QFont, QIcon, QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QGridLayout, QLabel, QLineEdit, QPushButton, QTextEdit,
    QTableWidget, QTableWidgetItem, QHeaderView, QFrame,
    QSplitter, QDialog, QMessageBox, QScrollArea
)

from logs.logger import logger
from core.events import emit_event
from core.unified_input_pipeline import get_unified_pipeline
from core.confirmation_manager import get_confirmation_manager
from ui.visualizer import SamVisualizerWidget
from ui.event_bridge import UIEventBridge
from ui.audio_bridge import PushToTalkController
from ui.system_monitor import SystemMonitorWorker


# ── Futuristic Cyber Theme Palette ──────────────────────────────────────────
THEME_QSS = """
QMainWindow {
    background-color: #090d12;
}

QWidget {
    color: #c9d1d9;
    font-family: 'Consolas', 'JetBrains Mono', 'Segoe UI', monospace;
    font-size: 12px;
}

QFrame.terminal-card {
    background-color: #0d1117;
    border: 1px solid #21262d;
    border-radius: 6px;
}

QFrame.terminal-card:hover {
    border: 1px solid #30363d;
}

QLabel.section-header {
    color: #58a6ff;
    font-size: 11px;
    font-weight: bold;
    letter-spacing: 1.5px;
}

QLabel.title-brand {
    color: #00e5ff;
    font-size: 16px;
    font-weight: bold;
    letter-spacing: 2px;
}

QLabel.badge-online {
    background-color: #0e2f1a;
    color: #3fb950;
    border: 1px solid #238636;
    border-radius: 10px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: bold;
}

QLabel.badge-state {
    background-color: #161b22;
    color: #00e5ff;
    border: 1px solid #30363d;
    border-radius: 10px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: bold;
}

QLineEdit.cmd-input {
    background-color: #161b22;
    color: #f0f6fc;
    border: 1px solid #30363d;
    border-radius: 6px;
    padding: 10px 14px;
    font-size: 13px;
    selection-background-color: #1f6feb;
}

QLineEdit.cmd-input:focus {
    border: 1px solid #00e5ff;
    background-color: #0d1117;
}

QPushButton.btn-primary {
    background-color: #1f6feb;
    color: #ffffff;
    border: 1px solid #388bfd;
    border-radius: 6px;
    padding: 10px 18px;
    font-weight: bold;
    font-size: 12px;
}

QPushButton.btn-primary:hover {
    background-color: #388bfd;
}

QPushButton.btn-primary:pressed {
    background-color: #1158c7;
}

QPushButton.btn-ptt {
    background-color: #21262d;
    color: #00e5ff;
    border: 1px solid #00e5ff;
    border-radius: 6px;
    padding: 10px 18px;
    font-weight: bold;
    font-size: 12px;
}

QPushButton.btn-ptt:hover {
    background-color: #0e2a38;
}

QPushButton.btn-ptt:pressed {
    background-color: #00e5ff;
    color: #090d12;
}

QPushButton.btn-mic-toggle {
    background-color: #161b22;
    color: #3fb950;
    border: 1px solid #30363d;
    border-radius: 6px;
    padding: 10px 14px;
    font-weight: bold;
}

QPushButton.btn-mic-toggle[micOff="true"] {
    color: #f85149;
    border: 1px solid #da3633;
}

QTextEdit.activity-console {
    background-color: #0d1117;
    color: #c9d1d9;
    border: none;
    font-family: 'Consolas', 'Cascadia Code', monospace;
    font-size: 12px;
    line-height: 1.4;
}

QTableWidget {
    background-color: #0d1117;
    color: #c9d1d9;
    border: none;
    gridline-color: #161b22;
    selection-background-color: #161b22;
}

QTableWidget::item {
    padding: 6px 8px;
    border-bottom: 1px solid #161b22;
}

QTableWidget::item:selected {
    background-color: #1c2128;
    color: #00e5ff;
}

QHeaderView::section {
    background-color: #161b22;
    color: #8b949e;
    border: none;
    border-bottom: 1px solid #30363d;
    padding: 6px 8px;
    font-weight: bold;
    font-size: 11px;
}

QScrollBar:vertical {
    border: none;
    background: #0d1117;
    width: 8px;
}

QScrollBar::handle:vertical {
    background: #21262d;
    border-radius: 4px;
    min-height: 20px;
}

QScrollBar::handle:vertical:hover {
    background: #30363d;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}

QFrame.confirm-box {
    background-color: #1c1500;
    border: 1px solid #d29922;
    border-radius: 6px;
    padding: 12px;
}

QPushButton.btn-confirm {
    background-color: #238636;
    color: #ffffff;
    border: 1px solid #2ea043;
    border-radius: 4px;
    padding: 6px 14px;
    font-weight: bold;
}

QPushButton.btn-confirm:hover {
    background-color: #2ea043;
}

QPushButton.btn-cancel {
    background-color: #21262d;
    color: #c9d1d9;
    border: 1px solid #30363d;
    border-radius: 4px;
    padding: 6px 14px;
}

QPushButton.btn-cancel:hover {
    background-color: #30363d;
}
"""


class SamMainWindow(QMainWindow):
    """
    Canonical Desktop Control Center window for Sam.
    """

    def __init__(
        self,
        assistant_manager: Any = None,
        shutdown_event: Optional[Any] = None,
        auto_start_monitor: bool = True
    ):
        super().__init__()
        self.assistant = assistant_manager
        self.shutdown_event = shutdown_event
        self._command_history: List[str] = []
        self._history_index: int = -1

        self.setWindowTitle("Sam AI Assistant — Control Center")
        self.resize(1180, 780)
        self.setMinimumSize(920, 620)
        self.setStyleSheet(THEME_QSS)

        # 1. Event Bridge & Subsystems
        self.event_bridge = UIEventBridge(self)
        self.ptt_controller = PushToTalkController(self.assistant, self.event_bridge, self)
        self.sys_monitor = SystemMonitorWorker(self.assistant, self)

        # 2. Build UI Layout
        self._build_ui()

        # 3. Connect Signals & Slots
        self._connect_signals()

        # 4. Global Push-to-Talk Shortcut (Ctrl+Space)
        self._setup_shortcuts()

        # 5. Start Telemetry Thread
        if auto_start_monitor:
            self.sys_monitor.start()

        # Initial greeting / activity log
        self.event_bridge.log_activity("SYSTEM", "Sam Desktop Control Center initialized and ready.")

    def _build_ui(self) -> None:
        """Constructs the full futuristic terminal layout."""
        central_widget = QWidget(self)
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(14, 14, 14, 14)
        main_layout.setSpacing(12)

        # ── Top Header ──────────────────────────────────────────────────────
        header_layout = QHBoxLayout()
        header_layout.setSpacing(10)

        title_lbl = QLabel("SAM // CONTROL CENTER", self)
        title_lbl.setProperty("class", "title-brand")
        header_layout.addWidget(title_lbl)

        version_lbl = QLabel("v0.7-DESKTOP", self)
        version_lbl.setStyleSheet("color: #8b949e; font-size: 11px;")
        header_layout.addWidget(version_lbl)

        header_layout.addStretch()

        self.mic_status_badge = QLabel("🎙 CONNECTED", self)
        self.mic_status_badge.setStyleSheet("color: #3fb950; font-size: 11px; padding-right: 8px;")
        header_layout.addWidget(self.mic_status_badge)

        self.state_badge = QLabel("IDLE", self)
        self.state_badge.setProperty("class", "badge-state")
        header_layout.addWidget(self.state_badge)

        self.online_badge = QLabel("● ONLINE", self)
        self.online_badge.setProperty("class", "badge-online")
        header_layout.addWidget(self.online_badge)

        main_layout.addLayout(header_layout)

        # ── Confirmation Panel (Hidden until required) ──────────────────────
        self.confirmation_frame = QFrame(self)
        self.confirmation_frame.setProperty("class", "confirm-box")
        self.confirmation_frame.setVisible(False)
        conf_layout = QHBoxLayout(self.confirmation_frame)
        conf_layout.setContentsMargins(10, 8, 10, 8)

        self.conf_icon_lbl = QLabel("⚠", self)
        self.conf_icon_lbl.setStyleSheet("color: #d29922; font-size: 18px; font-weight: bold;")
        conf_layout.addWidget(self.conf_icon_lbl)

        self.conf_text_lbl = QLabel("Confirmation required for action.", self)
        self.conf_text_lbl.setStyleSheet("color: #f0f6fc; font-weight: bold;")
        conf_layout.addWidget(self.conf_text_lbl, stretch=1)

        self.btn_cancel_conf = QPushButton("CANCEL", self)
        self.btn_cancel_conf.setProperty("class", "btn-cancel")
        self.btn_cancel_conf.clicked.connect(self._on_cancel_confirmation)
        conf_layout.addWidget(self.btn_cancel_conf)

        self.btn_accept_conf = QPushButton("CONFIRM", self)
        self.btn_accept_conf.setProperty("class", "btn-confirm")
        self.btn_accept_conf.clicked.connect(self._on_accept_confirmation)
        conf_layout.addWidget(self.btn_accept_conf)

        main_layout.addWidget(self.confirmation_frame)

        # ── Central Splitter (Left: Visualizer + Queue | Right: Activity Log) ─
        main_splitter = QSplitter(Qt.Orientation.Horizontal, self)
        main_splitter.setHandleWidth(8)

        # Left Column
        left_widget = QWidget(main_splitter)
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(10)

        # Visualizer Card
        viz_card = QFrame(left_widget)
        viz_card.setProperty("class", "terminal-card")
        viz_layout = QVBoxLayout(viz_card)
        viz_layout.setContentsMargins(12, 12, 12, 12)

        self.visualizer = SamVisualizerWidget(viz_card)
        viz_layout.addWidget(self.visualizer, alignment=Qt.AlignmentFlag.AlignCenter)

        self.active_cmd_lbl = QLabel("Ready for commands", viz_card)
        self.active_cmd_lbl.setStyleSheet("color: #8b949e; font-size: 11px;")
        self.active_cmd_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        viz_layout.addWidget(self.active_cmd_lbl)

        left_layout.addWidget(viz_card)

        # Task Queue Card
        queue_card = QFrame(left_widget)
        queue_card.setProperty("class", "terminal-card")
        queue_layout = QVBoxLayout(queue_card)
        queue_layout.setContentsMargins(10, 10, 10, 10)
        queue_layout.setSpacing(6)

        queue_hdr = QHBoxLayout()
        queue_title = QLabel("TASK QUEUE", queue_card)
        queue_title.setProperty("class", "section-header")
        queue_hdr.addWidget(queue_title)
        queue_hdr.addStretch()

        self.queue_count_lbl = QLabel("0 active", queue_card)
        self.queue_count_lbl.setStyleSheet("color: #8b949e; font-size: 10px;")
        queue_hdr.addWidget(self.queue_count_lbl)
        queue_layout.addLayout(queue_hdr)

        self.task_table = QTableWidget(0, 3, queue_card)
        self.task_table.setHorizontalHeaderLabels(["STATUS", "COMMAND", "TIME"])
        self.task_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.task_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.task_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.task_table.verticalHeader().setVisible(False)
        self.task_table.setShowGrid(False)
        self.task_table.itemDoubleClicked.connect(self._on_task_double_clicked)
        queue_layout.addWidget(self.task_table)

        left_layout.addWidget(queue_card, stretch=1)
        main_splitter.addWidget(left_widget)

        # Right Column: Activity Console
        right_card = QFrame(main_splitter)
        right_card.setProperty("class", "terminal-card")
        right_layout = QVBoxLayout(right_card)
        right_layout.setContentsMargins(10, 10, 10, 10)
        right_layout.setSpacing(6)

        act_hdr = QHBoxLayout()
        act_title = QLabel("ACTIVITY CONSOLE", right_card)
        act_title.setProperty("class", "section-header")
        act_hdr.addWidget(act_title)
        act_hdr.addStretch()

        clear_btn = QPushButton("CLEAR", right_card)
        clear_btn.setStyleSheet("background: transparent; color: #8b949e; border: none; font-size: 10px;")
        clear_btn.clicked.connect(self._clear_activity_log)
        act_hdr.addWidget(clear_btn)
        right_layout.addLayout(act_hdr)

        self.activity_log = QTextEdit(right_card)
        self.activity_log.setReadOnly(True)
        self.activity_log.setProperty("class", "activity-console")
        right_layout.addWidget(self.activity_log)

        main_splitter.addWidget(right_card)
        main_splitter.setSizes([460, 680])
        main_layout.addWidget(main_splitter, stretch=1)

        # ── System Monitor Status Bar ───────────────────────────────────────
        sys_card = QFrame(self)
        sys_card.setProperty("class", "terminal-card")
        sys_layout = QHBoxLayout(sys_card)
        sys_layout.setContentsMargins(12, 6, 12, 6)
        sys_layout.setSpacing(14)

        self.cpu_lbl = QLabel("CPU: 0%", sys_card)
        self.ram_lbl = QLabel("RAM: 0.0/0.0GB", sys_card)
        self.gpu_lbl = QLabel("GPU: AUTO", sys_card)
        self.fast_model_lbl = QLabel("Fast: READY", sys_card)
        self.heavy_model_lbl = QLabel("Heavy: READY", sys_card)
        self.stt_lbl = QLabel("STT: READY", sys_card)
        self.tts_lbl = QLabel("TTS: READY", sys_card)
        self.wake_lbl = QLabel("Wake: READY", sys_card)

        for w in [self.cpu_lbl, self.ram_lbl, self.gpu_lbl, self.fast_model_lbl,
                  self.heavy_model_lbl, self.stt_lbl, self.tts_lbl, self.wake_lbl]:
            w.setStyleSheet("color: #8b949e; font-size: 11px;")
            sys_layout.addWidget(w)

        sys_layout.addStretch()
        main_layout.addWidget(sys_card)

        # ── Command Input & Push to Talk Bar ────────────────────────────────
        input_layout = QHBoxLayout()
        input_layout.setSpacing(8)

        # Text input box
        self.cmd_input = QLineEdit(self)
        self.cmd_input.setPlaceholderText("Type a command to Sam (e.g. 'open youtube', 'status')...")
        self.cmd_input.setProperty("class", "cmd-input")
        self.cmd_input.returnPressed.connect(self._submit_command)
        input_layout.addWidget(self.cmd_input, stretch=1)

        # Send Button
        self.btn_send = QPushButton("SEND", self)
        self.btn_send.setProperty("class", "btn-primary")
        self.btn_send.clicked.connect(self._submit_command)
        input_layout.addWidget(self.btn_send)

        # Push to talk button
        self.btn_ptt = QPushButton("HOLD TO TALK", self)
        self.btn_ptt.setProperty("class", "btn-ptt")
        self.btn_ptt.pressed.connect(self._on_ptt_pressed)
        self.btn_ptt.released.connect(self._on_ptt_released)
        input_layout.addWidget(self.btn_ptt)

        # Mic Toggle button
        self.btn_mic_toggle = QPushButton("🎙 MIC ON", self)
        self.btn_mic_toggle.setProperty("class", "btn-mic-toggle")
        self.btn_mic_toggle.clicked.connect(self._on_toggle_mic)
        input_layout.addWidget(self.btn_mic_toggle)

        main_layout.addLayout(input_layout)

    def _connect_signals(self) -> None:
        """Wires up event bridge signals to Qt slots."""
        self.event_bridge.state_changed.connect(self._on_state_changed)
        self.event_bridge.task_queued.connect(self._on_task_queued)
        self.event_bridge.task_started.connect(self._on_task_started)
        self.event_bridge.task_completed.connect(self._on_task_completed)
        self.event_bridge.task_failed.connect(self._on_task_failed)
        self.event_bridge.task_cancelled.connect(self._on_task_cancelled)
        self.event_bridge.activity_logged.connect(self._append_activity_entry)
        self.event_bridge.confirmation_requested.connect(self._on_confirmation_requested)
        self.event_bridge.confirmation_resolved.connect(self._on_confirmation_resolved)
        self.event_bridge.audio_rms_updated.connect(self.visualizer.set_amplitude)
        self.event_bridge.model_status_updated.connect(self._on_model_status_updated)

        self.sys_monitor.metrics_updated.connect(self._on_system_metrics)
        self.ptt_controller.status_changed.connect(self._on_mic_status_text)

    def _setup_shortcuts(self) -> None:
        """Binds Ctrl+Space shortcut to Push-to-Talk action."""
        self.shortcut_ptt = QShortcut(QKeySequence("Ctrl+Space"), self)
        self.shortcut_ptt.activated.connect(self._on_ptt_shortcut_toggle)

    # ── Command Input Handling ──────────────────────────────────────────────

    def _submit_command(self) -> None:
        """Submits text in command box to the canonical UnifiedInputPipeline."""
        text = self.cmd_input.text().strip()
        if not text:
            return

        self._command_history.append(text)
        self._history_index = len(self._command_history)
        self.cmd_input.clear()

        # Direct submit to existing authoritative UnifiedInputPipeline
        pipeline = get_unified_pipeline()
        req_id = pipeline.submit(source="TEXT", text=text)
        logger.info(f"[SamMainWindow] Submitted text command: '{text}' -> request_id={req_id}")

    def _on_ptt_pressed(self) -> None:
        """Handles push-to-talk button press."""
        self.btn_ptt.setText("● LISTENING...")
        self.ptt_controller.start_push_to_talk()

    def _on_ptt_released(self) -> None:
        """Handles push-to-talk button release."""
        self.btn_ptt.setText("HOLD TO TALK")
        self.ptt_controller.stop_push_to_talk()

    def _on_ptt_shortcut_toggle(self) -> None:
        """Toggles push-to-talk state when Ctrl+Space is pressed."""
        if not self.ptt_controller._is_recording:
            self._on_ptt_pressed()
            # Auto release after 4.0 seconds if user used momentary shortcut toggle
            QTimer.singleShot(4000, self._on_ptt_released)
        else:
            self._on_ptt_released()

    def _on_toggle_mic(self) -> None:
        """Toggles physical mic monitoring on or off."""
        is_on = self.ptt_controller.toggle_mic()
        if is_on:
            self.btn_mic_toggle.setText("🎙 MIC ON")
            self.btn_mic_toggle.setProperty("micOff", "false")
            self.mic_status_badge.setText("🎙 CONNECTED")
            self.mic_status_badge.setStyleSheet("color: #3fb950; font-size: 11px; padding-right: 8px;")
        else:
            self.btn_mic_toggle.setText("🔇 MIC OFF")
            self.btn_mic_toggle.setProperty("micOff", "true")
            self.mic_status_badge.setText("🔇 MUTED")
            self.mic_status_badge.setStyleSheet("color: #f85149; font-size: 11px; padding-right: 8px;")
        self.btn_mic_toggle.style().unpolish(self.btn_mic_toggle)
        self.btn_mic_toggle.style().polish(self.btn_mic_toggle)

    def _on_mic_status_text(self, text: str) -> None:
        """Updates mic status badge from PushToTalkController."""
        if "listening" in text.lower():
            self.mic_status_badge.setText("🎙 LISTENING")
            self.mic_status_badge.setStyleSheet("color: #00e5ff; font-size: 11px; padding-right: 8px;")
        elif "stt" in text.lower():
            self.mic_status_badge.setText("⚡ TRANSCRIBING")
            self.mic_status_badge.setStyleSheet("color: #bd93f9; font-size: 11px; padding-right: 8px;")
        elif "disabled" in text.lower():
            self.mic_status_badge.setText("🔇 DISABLED")
            self.mic_status_badge.setStyleSheet("color: #f85149; font-size: 11px; padding-right: 8px;")
        elif "error" in text.lower():
            self.mic_status_badge.setText("⚠ MIC ERROR")
            self.mic_status_badge.setStyleSheet("color: #ff5555; font-size: 11px; padding-right: 8px;")
        else:
            self.mic_status_badge.setText("🎙 CONNECTED")
            self.mic_status_badge.setStyleSheet("color: #3fb950; font-size: 11px; padding-right: 8px;")

    # ── State & Visualizer Handling ─────────────────────────────────────────

    @Slot(str, dict)
    def _on_state_changed(self, state: str, data: dict) -> None:
        """Updates visualizer and header badge to match system state."""
        self.visualizer.set_state(state)
        self.state_badge.setText(state)

        # Update active command label
        cmd = data.get("command") or data.get("text") or data.get("action")
        if cmd:
            self.active_cmd_lbl.setText(f"{state}: \"{cmd}\"")
        elif state == "IDLE":
            self.active_cmd_lbl.setText("Ready for commands")

    # ── Task Queue Table ────────────────────────────────────────────────────

    @Slot(dict)
    def _on_task_queued(self, task_dict: dict) -> None:
        task_id = task_dict.get("task_id", "")
        cmd = task_dict.get("command", "")
        row = self.task_table.rowCount()
        self.task_table.insertRow(row)

        status_item = QTableWidgetItem("QUEUED")
        status_item.setForeground(QColor(0, 229, 255))
        cmd_item = QTableWidgetItem(cmd)
        cmd_item.setData(Qt.ItemDataRole.UserRole, task_dict)
        time_item = QTableWidgetItem(time.strftime("%H:%M:%S"))
        time_item.setForeground(QColor(139, 148, 158))

        self.task_table.setItem(row, 0, status_item)
        self.task_table.setItem(row, 1, cmd_item)
        self.task_table.setItem(row, 2, time_item)
        self._update_queue_count()

    @Slot(dict)
    def _on_task_started(self, task_dict: dict) -> None:
        self._update_task_row(task_dict, "RUNNING", QColor(189, 147, 249))

    @Slot(dict)
    def _on_task_completed(self, task_dict: dict) -> None:
        self._update_task_row(task_dict, "COMPLETED", QColor(63, 185, 80))

    @Slot(dict)
    def _on_task_failed(self, task_dict: dict) -> None:
        self._update_task_row(task_dict, "FAILED", QColor(248, 81, 73))

    @Slot(dict)
    def _on_task_cancelled(self, task_dict: dict) -> None:
        self._update_task_row(task_dict, "CANCELLED", QColor(139, 148, 158))

    def _update_task_row(self, task_dict: dict, status_str: str, color: QColor) -> None:
        target_id = task_dict.get("task_id")
        target_cmd = task_dict.get("command") or task_dict.get("task")

        for row in range(self.task_table.rowCount()):
            cmd_item = self.task_table.item(row, 1)
            stored = cmd_item.data(Qt.ItemDataRole.UserRole) if cmd_item else {}
            if (stored and stored.get("task_id") == target_id) or (cmd_item and cmd_item.text() == target_cmd):
                status_item = self.task_table.item(row, 0)
                if status_item:
                    status_item.setText(status_str)
                    status_item.setForeground(color)
                if cmd_item:
                    cmd_item.setData(Qt.ItemDataRole.UserRole, task_dict)
                break
        self._update_queue_count()

    def _update_queue_count(self) -> None:
        active = 0
        for row in range(self.task_table.rowCount()):
            st_item = self.task_table.item(row, 0)
            if st_item and st_item.text() in ("QUEUED", "RUNNING"):
                active += 1
        self.queue_count_lbl.setText(f"{active} active")

    def _on_task_double_clicked(self, item: QTableWidgetItem) -> None:
        """Displays task details dialog on double click."""
        row = item.row()
        cmd_item = self.task_table.item(row, 1)
        data = cmd_item.data(Qt.ItemDataRole.UserRole) if cmd_item else {}
        if not data:
            return

        detail_text = (
            f"Task ID: {data.get('task_id', 'N/A')}\n"
            f"Request ID: {data.get('request_id', 'N/A')}\n"
            f"Command: {data.get('command', 'N/A')}\n"
            f"Status: {data.get('status', 'N/A')}\n"
            f"Intent: {data.get('intent', 'N/A')}\n"
            f"Classification: {data.get('classification', 'N/A')}\n"
            f"Required Resources: {data.get('required_resources', [])}\n"
            f"Error: {data.get('error', 'None')}\n"
        )
        QMessageBox.information(self, "Task Details", detail_text)

    # ── Activity Log Console ────────────────────────────────────────────────

    @Slot(str, str, str)
    def _append_activity_entry(self, ts: str, tag: str, message: str) -> None:
        """Appends colorized, user-focused styled entry to the activity console."""
        norm_tag = tag.upper().strip()
        # Drop internal developer diagnostics
        if norm_tag in ("STATE", "MODEL", "SYSTEM", "TTS", "VAD", "AUDIO", "LATENCY", "DEBUG", "TRACE"):
            return

        if norm_tag in ("YOU", "INPUT"):
            html = (
                f'<div style="margin-bottom: 4px;">'
                f'<span style="color: #484f58; font-size: 11px;">{ts}</span> '
                f'<span style="color: #58a6ff; font-weight: bold;">YOU:</span> '
                f'<span style="color: #f0f6fc;">{message}</span>'
                f'</div>'
            )
        elif norm_tag in ("SAM", "VOICE"):
            html = (
                f'<div style="margin-bottom: 4px;">'
                f'<span style="color: #484f58; font-size: 11px;">{ts}</span> '
                f'<span style="color: #bc8cff; font-weight: bold;">SAM:</span> '
                f'<span style="color: #e6edf3;">{message}</span>'
                f'</div>'
            )
        elif norm_tag == "CONFIRM":
            html = (
                f'<div style="margin-bottom: 4px; padding: 4px 8px; background: #2d1d05; '
                f'border-left: 3px solid #d29922; color: #e3b341; font-weight: 500;">'
                f'<span style="color: #8b949e; font-size: 11px;">{ts}</span> '
                f'{message}'
                f'</div>'
            )
        elif norm_tag == "ERROR":
            html = (
                f'<div style="margin-bottom: 3px; color: #f85149;">'
                f'<span style="color: #484f58; font-size: 11px;">{ts}</span> '
                f'{message}'
                f'</div>'
            )
        elif norm_tag in ("EXEC", "TASK", "ACTION"):
            if message.startswith("✓") or "Completed" in message:
                col = "#56d364"
            elif message.startswith("•"):
                col = "#8b949e"
            else:
                col = "#79c0ff"
            html = (
                f'<div style="margin-bottom: 3px; color: {col};">'
                f'<span style="color: #484f58; font-size: 11px;">{ts}</span> '
                f'{message}'
                f'</div>'
            )
        else:
            html = (
                f'<div style="margin-bottom: 3px;">'
                f'<span style="color: #484f58; font-size: 11px;">{ts}</span> '
                f'<span style="color: #8b949e; font-weight: bold;">[{norm_tag}]</span> '
                f'<span style="color: #c9d1d9;">{message}</span>'
                f'</div>'
            )

        self.activity_log.append(html)
        sb = self.activity_log.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _clear_activity_log(self) -> None:
        self.activity_log.clear()

    # ── Confirmation Dialog Handling ────────────────────────────────────────

    @Slot(dict)
    def _on_confirmation_requested(self, conf_dict: dict) -> None:
        """Shows the floating confirmation alert banner."""
        prompt = conf_dict.get("prompt", "Confirm action?")
        action = conf_dict.get("action", "")
        self.conf_text_lbl.setText(f"{action.upper()}: {prompt}")
        self.confirmation_frame.setVisible(True)
        self.visualizer.set_state("WAITING_FOR_CONFIRMATION")
        self.state_badge.setText("CONFIRMATION REQUIRED")

    @Slot(dict)
    def _on_confirmation_resolved(self, conf_dict: dict) -> None:
        """Hides the confirmation alert banner."""
        self.confirmation_frame.setVisible(False)
        self.visualizer.set_state("IDLE")
        self.state_badge.setText("IDLE")

    def _on_accept_confirmation(self) -> None:
        """User clicked CONFIRM button."""
        conf_mgr = get_confirmation_manager()
        pending = conf_mgr.get_pending()
        target_goal_id = pending.goal_id if pending else None
        conf_mgr.resolve_explicit("CONFIRMED", reason="User clicked CONFIRM in GUI")

        if target_goal_id:
            try:
                from core.executive_agent import get_executive_agent
                get_executive_agent().resume_goal(goal_id=target_goal_id)
            except Exception as e:
                logger.warning(f"[SamMainWindow] Resume goal error: {e}")

        self.confirmation_frame.setVisible(False)
        self.event_bridge.log_activity("ACTION", "User confirmed action via GUI button.")

    def _on_cancel_confirmation(self) -> None:
        """User clicked CANCEL button."""
        conf_mgr = get_confirmation_manager()
        pending = conf_mgr.get_pending()
        target_goal_id = pending.goal_id if pending else None
        conf_mgr.resolve_explicit("REJECTED", reason="User clicked CANCEL in GUI")

        if target_goal_id:
            try:
                from core.executive_agent import get_executive_agent
                get_executive_agent().cancel_goal(goal_id=target_goal_id, reason="User rejected via GUI")
            except Exception as e:
                logger.warning(f"[SamMainWindow] Cancel goal error: {e}")

        self.confirmation_frame.setVisible(False)
        self.event_bridge.log_activity("ACTION", "User cancelled action via GUI button.")

    # ── Telemetry & Model Status Updates ────────────────────────────────────

    @Slot(dict)
    def _on_system_metrics(self, m: dict) -> None:
        self.cpu_lbl.setText(f"CPU: {m.get('cpu_percent', 0):.0f}%")
        self.ram_lbl.setText(f"RAM: {m.get('ram_used_gb', 0):.1f}/{m.get('ram_total_gb', 0):.1f}GB")
        self.gpu_lbl.setText(f"GPU: {m.get('gpu_status', 'AUTO')}")
        self.fast_model_lbl.setText(f"Fast: {m.get('fast_model', 'READY')}")
        self.heavy_model_lbl.setText(f"Heavy: {m.get('heavy_model', 'READY')}")
        self.stt_lbl.setText(f"STT: {m.get('stt_status', 'READY')}")
        self.tts_lbl.setText(f"TTS: {m.get('tts_status', 'READY')}")
        self.wake_lbl.setText(f"Wake: {m.get('wake_status', 'Listening')}")

    @Slot(str, str)
    def _on_model_status_updated(self, tier: str, status: str) -> None:
        if tier == "FAST":
            self.fast_model_lbl.setText(f"Fast: {status}")
        elif tier == "HEAVY":
            self.heavy_model_lbl.setText(f"Heavy: {status}")

    # ── Backward Compatibility Method ───────────────────────────────────────

    def cancel_active_goal(self, reason: str = "User cancelled from UI") -> None:
        """
        Cancels currently active goal in ExecutiveAgent without raising NameError.
        Required for backward compatibility with existing tests.
        """
        try:
            from core.executive_agent import get_executive_agent
            agent = get_executive_agent()
            active_g = agent._get_active_goal()
            if active_g:
                agent.cancel_goal(active_g.goal_id, reason=reason)
                logger.info(f"[SamMainWindow] Cancelled active goal '{active_g.goal_id}'")
        except Exception as exc:
            logger.warning(f"[SamMainWindow] Error in cancel_active_goal: {exc}")

    # ── Application Close & Clean Shutdown ──────────────────────────────────

    def closeEvent(self, event) -> None:
        """Handles user closing window by cleanly signaling assistant shutdown."""
        logger.info("[SamMainWindow] Close event triggered. Shutting down Sam assistant...")
        self.sys_monitor.stop()
        self.event_bridge.disconnect()

        if self.shutdown_event:
            self.shutdown_event.set()

        event.accept()


def start_gui(assistant_manager: Any, shutdown_event: Optional[Any] = None) -> None:
    """Convenience entry point to launch and execute the desktop GUI application."""
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)

    app.setApplicationName("Sam AI Assistant")
    window = SamMainWindow(assistant_manager, shutdown_event=shutdown_event)
    window.show()
    app.exec()
