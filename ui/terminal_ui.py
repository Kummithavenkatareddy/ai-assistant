import sys
import os
import threading
import json
import datetime
from typing import Any
from PySide6.QtCore import Qt, QObject, Signal, Slot, QTimer
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QTextEdit, QLineEdit, QPushButton, QLabel, QScrollArea, QSystemTrayIcon, QMenu,
    QComboBox
)
from PySide6.QtGui import QFont, QIcon, QKeySequence, QShortcut

from logs.logger import logger

# Global QObject to bridge backend events to Qt Signals
class UIEventsBridge(QObject):
    state_changed = Signal(str, dict)
    action_log = Signal(str)
    goal_event = Signal(str, dict)

ui_events = UIEventsBridge()

class ChatInputEdit(QTextEdit):
    """Custom input edit to support Enter (send) and Shift+Enter (new line)"""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.parent_window = parent
        self.setFixedHeight(45)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFont(QFont("Consolas", 11))
        
    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if event.modifiers() & Qt.ShiftModifier:
                # Shift+Enter: Insert newline
                self.insertPlainText("\n")
            else:
                # Enter: Send message
                self.parent_window.send_text()
        else:
            super().keyPressEvent(event)

class BuddyTerminalWindow(QMainWindow):
    def __init__(self, assistant_manager):
        super().__init__()
        self.assistant = assistant_manager
        self.active_waiting_goal_id = None
        
        self.setWindowTitle("Buddy AI Assistant")
        self.resize(950, 600)
        self.setMinimumSize(700, 450)
        
        # Dark theme stylesheet with rich aesthetics
        self.setStyleSheet("""
            QMainWindow {
                background-color: #0c0c0c;
            }
            QWidget {
                background-color: #0c0c0c;
                color: #e0e0e0;
                font-family: 'Consolas', 'Courier New', monospace;
                font-size: 13px;
            }
            QTextEdit {
                background-color: #0d0d0d;
                border: 1px solid #1a1a1a;
                color: #e0e0e0;
                padding: 10px;
            }
            ChatInputEdit {
                background-color: #121212;
                border: 1px solid #222222;
                color: #00FF66;
                padding: 5px;
            }
            ChatInputEdit:focus {
                border: 1px solid #00FF66;
            }
            QPushButton {
                background-color: #121212;
                border: 1px solid #222222;
                color: #e0e0e0;
                padding: 8px 15px;
                font-weight: bold;
            }
            QPushButton:hover {
                border: 1px solid #00FF66;
                color: #00FF66;
            }
            QPushButton:pressed {
                background-color: #1a1a1a;
            }
            QLabel {
                color: #888888;
            }
            QComboBox {
                background-color: #121212;
                border: 1px solid #222222;
                color: #00E5FF;
                padding: 3px 8px;
                font-weight: bold;
            }
            QComboBox:hover {
                border: 1px solid #00FF66;
            }
            QComboBox QAbstractItemView {
                background-color: #121212;
                color: #e0e0e0;
                selection-background-color: #222222;
            }
        """)
        
        # Central Widget Layout
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_v_layout = QVBoxLayout(central_widget)
        main_v_layout.setContentsMargins(15, 15, 15, 15)
        main_v_layout.setSpacing(10)
        
        # Top Header (Status Label + Model Selector + System Telemetry Bar)
        header_h_layout = QHBoxLayout()
        self.status_label = QLabel("> Status: Idle")
        self.status_label.setStyleSheet("color: #00FF66; font-weight: bold; font-size: 14px;")
        header_h_layout.addWidget(self.status_label)

        self.model_combo = QComboBox()
        self.model_combo.addItems(["Qwen2.5-VL-7B-int4", "CLOUD_ONLY"])
        self.model_combo.currentTextChanged.connect(self.on_model_profile_changed)
        header_h_layout.addWidget(self.model_combo)

        self.telemetry_label = QLabel("[Model: AUTO (Ready) | CPU: 0% | RAM: 0/0GB | GPU: 0/0GB]")
        self.telemetry_label.setStyleSheet("color: #00E5FF; font-size: 12px; font-weight: bold;")
        self.telemetry_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        header_h_layout.addWidget(self.telemetry_label)

        main_v_layout.addLayout(header_h_layout)

        divider = QLabel("-" * 110)
        main_v_layout.addWidget(divider)
        
        # Horizontal Split: Chat area on the Left, Goals sidebar on the Right
        main_h_layout = QHBoxLayout()
        main_h_layout.setSpacing(15)
        main_v_layout.addLayout(main_h_layout)
        
        # Left Side (Chat Area)
        chat_layout = QVBoxLayout()
        chat_layout.setSpacing(10)
        main_h_layout.addLayout(chat_layout, 3)  # Stretch factor 3
        
        # Conversation title
        conv_title = QLabel("Conversation")
        conv_title.setStyleSheet("color: #888888; font-weight: bold;")
        chat_layout.addWidget(conv_title)
        
        # Chat history text log
        self.chat_history = QTextEdit()
        self.chat_history.setReadOnly(True)
        chat_layout.addWidget(self.chat_history)
        
        divider2 = QLabel("-" * 75)
        chat_layout.addWidget(divider2)
        
        # Bottom controls (Mic button and multiline text input)
        bottom_layout = QHBoxLayout()
        bottom_layout.setSpacing(10)
        
        self.mic_btn = QPushButton("Mic: Idle 🎤")
        self.mic_btn.setFixedWidth(160)
        self.mic_btn.setFixedHeight(45)
        self.mic_btn.clicked.connect(self.toggle_mic)
        bottom_layout.addWidget(self.mic_btn)
        
        self.input_field = ChatInputEdit(self)
        self.input_field.setPlaceholderText("Type a command (Shift+Enter for newline, Enter to send)...")
        bottom_layout.addWidget(self.input_field)
        
        chat_layout.addLayout(bottom_layout)
        
        # Right Side (Active Goals Sidebar panel)
        goal_widget_area = QWidget()
        goal_widget_area.setFixedWidth(270)
        goal_widget_area.setStyleSheet("""
            QWidget {
                background-color: #0d0d0d;
                border: 1px solid #1c1c1c;
                border-radius: 4px;
            }
        """)
        goal_layout = QVBoxLayout(goal_widget_area)
        goal_layout.setContentsMargins(12, 12, 12, 12)
        goal_layout.setSpacing(8)
        
        goal_header = QLabel("ACTIVE GOALS")
        goal_header.setStyleSheet("color: #00FF66; font-weight: bold; font-size: 13px; border: none; background: transparent;")
        goal_layout.addWidget(goal_header)
        
        self.goal_progress_text = QTextEdit()
        self.goal_progress_text.setReadOnly(True)
        self.goal_progress_text.setStyleSheet("background-color: #0a0a0a; border: none; color: #a0a0a0;")
        goal_layout.addWidget(self.goal_progress_text)
        
        main_h_layout.addWidget(goal_widget_area)
        
        # Connect bridge events to slot handlers
        ui_events.state_changed.connect(self.handle_state_changed)
        ui_events.action_log.connect(self.handle_action_log)
        ui_events.goal_event.connect(self.handle_goal_event)
        
        # Subscribe to global Event Bus
        from core.event_bus import get_event_bus
        get_event_bus().subscribe("*", self._on_event_bus_event)
        
        # Setup shortcut keys
        self.setup_shortcuts()
        
        # Word/character stream timer
        self.typing_timer = QTimer(self)
        self.typing_timer.timeout.connect(self.process_typing)
        self.typing_queue = []
        
        # Welcome message lines
        self.append_system_msg("Starting Buddy...")
        self.append_system_msg("Loading models...")
        self.append_system_msg("Loading memories...")
        self.append_system_msg("Desktop context ready...")
        self.append_system_msg("Wake word active...")
        self.append_chat_msg("Buddy", "Good evening, Reddy.\nReady when you are.")
        
        # System Telemetry Polling Timer
        telemetry_interval = int(float(os.getenv("TELEMETRY_REFRESH_INTERVAL", "2.0")) * 1000)
        self.telemetry_timer = QTimer(self)
        self.telemetry_timer.timeout.connect(self.update_telemetry_bar)
        self.telemetry_timer.start(telemetry_interval)
        self.update_telemetry_bar()

        # Initialize goals sidebar content
        self.handle_goal_event("", {})

    def on_model_profile_changed(self, profile_name: str):
        try:
            from core.local_model_engine import get_local_model_engine
            engine = get_local_model_engine()
            if profile_name == "CLOUD_ONLY":
                engine.load_profile_async("CLOUD_ONLY")
            else:
                engine.load_profile_async(profile_name)
            self.update_telemetry_bar()
        except Exception as e:
            pass

    def update_telemetry_bar(self):
        """Polls real-time telemetry and model status, updating UI label."""
        try:
            from core.hardware_inspector import get_system_telemetry
            from core.local_model_engine import get_local_model_engine
            telem = get_system_telemetry()
            engine = get_local_model_engine()
            selected_prof = self.model_combo.currentText()
            eng_state = engine.state.value if hasattr(engine.state, "value") else str(engine.state)

            if selected_prof == "CLOUD_ONLY":
                model_tag = "Model: CLOUD_ONLY (Cloud Only)"
            else:
                if eng_state == "READY":
                    state_display = "Ready"
                elif eng_state == "LOADING":
                    state_display = "Loading..."
                elif eng_state == "FAILED":
                    state_display = "Failed"
                else:
                    state_display = eng_state.capitalize()
                model_tag = f"Model: {selected_prof} ({state_display})"

            cpu = telem.get("cpu_percent", 0.0)
            ram = telem.get("ram", {})
            ram_used = ram.get("used_gb", 0.0)
            ram_tot = ram.get("total_gb", 0.0)
            gpu = telem.get("gpu", {})
            gpu_name = gpu.get("name", "Intel Arc")
            if "Intel Arc" in gpu_name and "140V" not in gpu_name:
                gpu_name = f"{gpu_name} 140V"

            if gpu.get("has_cuda"):
                gpu_str = f"GPU: {gpu.get('used_vram_gb', 0.0)}/{gpu.get('total_vram_gb', 0.0)}GB"
            else:
                gpu_str = f"GPU: {gpu_name}"

            telemetry_text = f"[{model_tag} | CPU: {cpu:.1f}% | RAM: {ram_used}/{ram_tot}GB | {gpu_str}]"
            self.telemetry_label.setText(telemetry_text)
        except Exception as e:
            pass

    def setup_shortcuts(self):
        # Esc: Cancel active voice actions
        self.esc_shortcut = QShortcut(QKeySequence("Esc"), self)
        self.esc_shortcut.activated.connect(self.cancel_voice_actions)
        
        # Ctrl+C: Cancel ExecutiveAgent goals
        self.ctrl_c_shortcut = QShortcut(QKeySequence("Ctrl+C"), self)
        self.ctrl_c_shortcut.activated.connect(self.cancel_active_goal)
        
        # Ctrl+L: Clear conversation history
        self.ctrl_l_shortcut = QShortcut(QKeySequence("Ctrl+L"), self)
        self.ctrl_l_shortcut.activated.connect(self.clear_conversation)

    def _on_event_bus_event(self, event_type: str, data: Any) -> None:
        """Runs in background threads. Safely bridge to PySide thread using Qt Signals."""
        if hasattr(data, "to_dict"):
            data_dict = data.to_dict()
        elif isinstance(data, dict):
            data_dict = dict(data)
        else:
            data_dict = {"value": str(data)}
        ui_events.goal_event.emit(event_type, data_dict)

    def handle_goal_event(self, event_type: str, data: dict):
        """Runs in GUI thread. Triggers progress widget updates and handles waiting state events."""
        try:
            if event_type in ("assistant_response", "ASSISTANT_RESPONSE", "CHAT_RESPONSE"):
                resp_text = data.get("content") or data.get("text") or data.get("response") or data.get("value")
                if resp_text:
                    self.append_chat_msg("Buddy", resp_text)
                return

            if event_type == "goal_waiting_user_input":
                question = data.get("pending_question") or "I couldn't locate the target element on screen. Could you bring it into view?"
                self.active_waiting_goal_id = data.get("goal_id")
                self.status_label.setText("> Status: Waiting for User Input...")
                self.status_label.setStyleSheet("color: #FFCC00; font-weight: bold; font-size: 14px;")
                
                # Highlight in chat area
                self.chat_history.append(
                    f"<div><span style='color: #FFCC00; font-weight: bold;'>⚠️ [BUDDY WAITING FOR INPUT]:</span> "
                    f"<span style='color: #ffffff;'>{question}</span></div>"
                )
                self.chat_history.append("<div style='color: #1a1a1a;'>──────────────────────────────────────────────</div>")
                self.scroll_to_bottom()
                
                # Highlight input field prompt
                self.input_field.setPlaceholderText(f"Answer pending question: {question}")
            elif event_type in ("goal_running", "goal_completed", "goal_cancelled", "goal_failed"):
                if data.get("goal_id") == self.active_waiting_goal_id:
                    self.active_waiting_goal_id = None
                    self.status_label.setText("> Status: Running...")
                    self.status_label.setStyleSheet("color: #00FF66; font-weight: bold; font-size: 14px;")
                    self.input_field.setPlaceholderText("Type a command (Shift+Enter for newline, Enter to send)...")

            from core.executive_agent import get_executive_agent
            state = get_executive_agent().get_state()
            goals = state.get("goals", [])
            self.update_goal_progress_widget(goals)
        except Exception as e:
            logger.error(f"[UI] Error updating goals progress panel: {e}")


    def update_goal_progress_widget(self, goals: list):
        """Renders enqueued goals inside the Active Goals progress widget sidebar."""
        lines = []
        
        running = [g for g in goals if g["status"] == "RUNNING"]
        planning = [g for g in goals if g["status"] == "PLANNING"]
        waiting = [g for g in goals if g["status"] in ("WAITING", "PENDING")]
        completed = [g for g in goals if g["status"] == "COMPLETED"]
        failed = [g for g in goals if g["status"] == "FAILED"]
        
        if running or planning:
            lines.append("<span style='color: #00FF66; font-weight: bold;'>RUNNING / PLANNING</span>")
            for i, g in enumerate(running + planning, 1):
                prog = g.get("estimated_progress", 0.0)
                filled = int(prog / 10)
                bar = "█" * filled + "░" * (10 - filled)
                lines.append(f"<b>{i}. {g['goal_text']}</b>")
                lines.append(f"<span style='color: #00FF66;'>[{bar}] {prog:.0f}%</span>")
                if g.get("current_step"):
                    lines.append(f"<span style='color: #888888; font-size: 11px;'>Task: {g['current_step']}</span>")
                lines.append("")
                
        if waiting:
            lines.append("<span style='color: #FFCC00; font-weight: bold;'>PENDING / WAITING</span>")
            for i, g in enumerate(waiting, 1):
                lines.append(f"<span style='color: #cccccc;'>⏳ {g['goal_text']}</span>")
                if g.get("dependencies"):
                    lines.append(f"<span style='color: #888888; font-size: 11px;'>Deps: {len(g['dependencies'])} active</span>")
                lines.append("")
                
        if completed:
            lines.append("<span style='color: #888888; font-weight: bold;'>COMPLETED</span>")
            for g in completed[-3:]:
                lines.append(f"<span style='color: #888888;'>✅ {g['goal_text']}</span>")
            lines.append("")
            
        if failed:
            lines.append("<span style='color: #FF3B30; font-weight: bold;'>FAILED</span>")
            for g in failed[-3:]:
                lines.append(f"<span style='color: #FF3B30;'>❌ {g['goal_text']}</span>")
            lines.append("")
            
        self.goal_progress_text.setHtml("<br/>".join(lines))

    def append_system_msg(self, msg: str):
        self.chat_history.append(f"<span style='color:#555555;'>{msg}</span>")
        self.scroll_to_bottom()

    def append_chat_msg(self, role: str, text: str):
        """Proper markdown-friendly render with timestamp, speaker badge, and line dividers."""
        now_str = datetime.datetime.now().strftime("%H:%M")
        
        if role == "Buddy":
            role_header = f"<span style='color: #888888;'>[{now_str}]</span> <span style='color: #00FF66; font-weight: bold;'>🟢 Buddy</span>"
            text_style = "margin: 5px 0 10px 0; color: #00FF66;"
        else:
            role_header = f"<span style='color: #888888;'>[{now_str}]</span> <span style='color: #ffffff; font-weight: bold;'>👤 You</span>"
            text_style = "margin: 5px 0 10px 0; color: #ffffff;"
            
        html_text = text.replace('\n', '<br/>')
        
        self.chat_history.append(f"<div>{role_header}</div>")
        self.chat_history.append(f"<div style='{text_style}'>{html_text}</div>")
        self.chat_history.append("<div style='color: #1a1a1a;'>──────────────────────────────────────────────</div>")
        self.scroll_to_bottom()

    def start_typing_stream(self, role: str, text: str):
        """Typing stream utilizing timestamps and badges."""
        if self.typing_timer.isActive():
            self.typing_timer.stop()
            self.chat_history.insertHtml("</div><div style='color: #1a1a1a;'>──────────────────────────────────────────────</div>")
            self.scroll_to_bottom()
            
        now_str = datetime.datetime.now().strftime("%H:%M")
        role_header = f"<span style='color: #888888;'>[{now_str}]</span> <span style='color: #00FF66; font-weight: bold;'>🟢 Buddy</span>"
        self.chat_history.append(f"<div>{role_header}</div>")
        self.chat_history.append("<div style='margin: 5px 0 10px 0; color: #00FF66;'>")
        self.typing_queue = list(text)
        self.typing_timer.start(15)  # Append character every 15ms

    def process_typing(self):
        if self.typing_queue:
            char = self.typing_queue.pop(0)
            if char == '\n':
                self.chat_history.insertHtml("<br/>")
            elif char == '<':
                self.chat_history.insertHtml("&lt;")
            elif char == '>':
                self.chat_history.insertHtml("&gt;")
            elif char == '&':
                self.chat_history.insertHtml("&amp;")
            else:
                self.chat_history.insertHtml(char)
            self.scroll_to_bottom()
        else:
            self.typing_timer.stop()
            self.chat_history.insertHtml("</div><div style='color: #1a1a1a;'>──────────────────────────────────────────────</div>")
            self.scroll_to_bottom()

    def scroll_to_bottom(self):
        self.chat_history.verticalScrollBar().setValue(self.chat_history.verticalScrollBar().maximum())

    def send_text(self):
        text = self.input_field.toPlainText().strip()
        if not text:
            return
        self.input_field.clear()
        self._last_user_input = text
        self.append_chat_msg("You", text)

        from core.executive_agent import get_executive_agent
        from core.confirmation_manager import get_confirmation_manager
        from core.goal import GoalStatus
        agent = get_executive_agent()
        conf_mgr = get_confirmation_manager()

        if conf_mgr.has_pending():
            pending = conf_mgr.get_pending()
            target_goal_id = pending.goal_id if pending else None
            outcome = conf_mgr.resolve_with_answer(text)
            if outcome:
                if outcome == "CONFIRMED":
                    agent.resume_goal(goal_id=target_goal_id)
                elif outcome == "REJECTED":
                    agent.cancel_goal(goal_id=target_goal_id, reason="User rejected via UI")
                self.input_field.setPlaceholderText("Type a command (Shift+Enter for newline, Enter to send)...")
                self.status_label.setText("> Status: Running...")
                self.status_label.setStyleSheet("color: #00FF66; font-weight: bold; font-size: 14px;")
                return

        waiting_goal = None
        for g in agent.goals.values():
            if g.status in ("WAITING", "WAITING_FOR_USER", "WAITING_CONFIRMATION", "PAUSED", GoalStatus.WAITING, GoalStatus.WAITING_FOR_USER, GoalStatus.WAITING_CONFIRMATION, GoalStatus.PAUSED):
                waiting_goal = g
                break

        if waiting_goal or getattr(self, "active_waiting_goal_id", None):
            target_id = getattr(self, "active_waiting_goal_id", None) or (waiting_goal.goal_id if waiting_goal else None)
            resumed = agent.answer_waiting_goal(text, target_id)
            if not resumed and waiting_goal:
                agent.resume_goal(goal_id=waiting_goal.goal_id)
                resumed = True
            if resumed:
                self.active_waiting_goal_id = None
                self.input_field.setPlaceholderText("Type a command (Shift+Enter for newline, Enter to send)...")
                self.status_label.setText("> Status: Executing...")
                self.status_label.setStyleSheet("color: #00FF66; font-weight: bold; font-size: 14px;")
                return

        self.assistant.process_text(text)


    def toggle_mic(self):
        self.assistant.process_voice()

    def handle_state_changed(self, state: str, data: dict):
        self.status_label.setText(f"> Status: {state.replace('_', ' ').capitalize()}...")
        
        if state == "LISTENING":
            if data.get("status") == "recording":
                self.mic_btn.setText("Mic: Listening 🔴")
                self.mic_btn.setStyleSheet("border: 1px solid #FF3B30; color: #FF3B30;")
                self.status_label.setText("> Status: Listening...")
        elif state == "THINKING":
            self.mic_btn.setText("Mic: Processing ⚙️")
            self.mic_btn.setStyleSheet("border: 1px solid #FFCC00; color: #FFCC00;")
            self.status_label.setText("> Status: Thinking...")
            self.chat_history.append("<span style='color:#888888; font-style:italic;'>Thinking...</span>")
            self.scroll_to_bottom()
            user_text = data.get("text") or data.get("command")
            if user_text and user_text != getattr(self, "_last_user_input", None):
                self._last_user_input = user_text
                self.append_chat_msg("You", user_text)
        elif state == "SPEAKING":
            self.mic_btn.setText("Mic: Speaking 🔊")
            self.mic_btn.setStyleSheet("border: 1px solid #00FF66; color: #00FF66;")
            self.status_label.setText("> Status: Speaking...")
            speech_text = data.get("text")
            if speech_text:
                self.start_typing_stream("Buddy", speech_text)
        elif state == "PASSIVE_MODE":
            self.mic_btn.setText("Mic: Idle 🎤")
            self.mic_btn.setStyleSheet("")
            self.status_label.setText("> Status: Passive Mode")
        elif state == "CONVERSATION_SESSION":
            self.mic_btn.setText("Mic: Idle 🎤")
            self.mic_btn.setStyleSheet("")
            self.status_label.setText("> Status: Conversation Session")
        elif state == "PLANNING":
            self.mic_btn.setText("Mic: Processing ⚙️")
            self.mic_btn.setStyleSheet("border: 1px solid #FFCC00; color: #FFCC00;")
            self.status_label.setText("> Status: Planning...")
        elif state == "EXECUTING":
            self.mic_btn.setText("Mic: Processing ⚙️")
            self.mic_btn.setStyleSheet("border: 1px solid #FFCC00; color: #FFCC00;")
            self.status_label.setText("> Status: Executing...")

    def handle_action_log(self, text: str):
        self.chat_history.append(f"<span style='color:#888888; font-style:italic;'>{text}</span>")
        self.scroll_to_bottom()

    def cancel_voice_actions(self):
        logger.info("[UI] Esc pressed. Cancelling speech/recording.")
        try:
            from speech.speech_worker import get_speech_worker
            get_speech_worker().interrupt()
        except Exception as e:
            logger.error(f"Failed to interrupt speech: {e}")
            
        try:
            from speech.listen import cancel_listening
            cancel_listening()
        except Exception as e:
            logger.error(f"Failed to cancel listening: {e}")
            
        self.append_system_msg("Interrupted.")

    def cancel_active_goal(self):
        logger.info("[UI] Ctrl+C pressed. Cancelling active goal.")
        try:
            from core.executive_agent import get_executive_agent
            get_executive_agent().cancel_goal()
        except Exception as e:
            logger.error(f"Failed to cancel goal: {e}")

    def clear_conversation(self):
        self.chat_history.clear()
        self.append_system_msg("Conversation cleared.")

class LogViewerWindow(QWidget):
    """Qt-based log viewer window"""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Buddy Logs")
        self.resize(800, 600)
        
        layout = QVBoxLayout(self)
        self.text_area = QTextEdit()
        self.text_area.setReadOnly(True)
        self.text_area.setFont(QFont("Consolas", 10))
        self.text_area.setStyleSheet("background-color: #1e1e1e; color: #cccccc;")
        layout.addWidget(self.text_area)
        
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_logs)
        self.timer.start(1000)
        self.update_logs()
        
    def update_logs(self):
        try:
            log_path = "logs/assistant.log"
            if os.path.exists(log_path):
                with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
                    lines = f.readlines()
                    # Show last 200 lines
                    self.text_area.setPlainText("".join(lines[-200:]))
                    self.text_area.verticalScrollBar().setValue(self.text_area.verticalScrollBar().maximum())
        except Exception as e:
            self.text_area.setPlainText(f"Error reading log file: {e}")

def start_ui(assistant_manager) -> None:
    app = QApplication.instance()
    if not app:
        app = QApplication(sys.argv)
    window = BuddyTerminalWindow(assistant_manager)
    window.show()
    sys.exit(app.exec())

