import sys
import os
import threading
import json
from PySide6.QtCore import Qt, QObject, Signal, Slot, QTimer
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QTextEdit, QLineEdit, QPushButton, QLabel, QScrollArea, QSystemTrayIcon, QMenu
)
from PySide6.QtGui import QFont, QIcon, QKeySequence, QShortcut

# Global QObject to bridge backend events to Qt Signals
class UIEventsBridge(QObject):
    state_changed = Signal(str, dict)
    action_log = Signal(str)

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
        
        self.setWindowTitle("Buddy AI Assistant")
        self.resize(700, 550)
        self.setMinimumSize(500, 400)
        
        # Dark theme stylesheet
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
        """)
        
        # Central Widget Layout
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        layout = QVBoxLayout(central_widget)
        layout.setContentsMargins(15, 15, 15, 15)
        layout.setSpacing(10)
        
        # Status Label
        self.status_label = QLabel("> Status: Idle")
        self.status_label.setStyleSheet("color: #00FF66; font-weight: bold; font-size: 14px;")
        layout.addWidget(self.status_label)
        
        divider = QLabel("-" * 75)
        layout.addWidget(divider)
        
        # Conversation title
        conv_title = QLabel("Conversation")
        conv_title.setStyleSheet("color: #888888; font-weight: bold;")
        layout.addWidget(conv_title)
        
        # Chat history text log
        self.chat_history = QTextEdit()
        self.chat_history.setReadOnly(True)
        layout.addWidget(self.chat_history)
        
        divider2 = QLabel("-" * 75)
        layout.addWidget(divider2)
        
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
        
        layout.addLayout(bottom_layout)
        
        # Connect bridge events to slot handlers
        ui_events.state_changed.connect(self.handle_state_changed)
        ui_events.action_log.connect(self.handle_action_log)
        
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

    def append_system_msg(self, msg: str):
        self.chat_history.append(f"<span style='color:#555555;'>{msg}</span>")
        self.scroll_to_bottom()

    def append_chat_msg(self, role: str, text: str):
        color = "#00FF66" if role == "Buddy" else "#FFFFFF"
        self.chat_history.append(f"<p style='margin: 0; padding: 0; color:{color}; font-weight:bold;'>{role}:</p>")
        html_text = text.replace('\n', '<br/>')
        self.chat_history.append(f"<p style='margin: 0 0 10px 0; padding: 0; color:#e0e0e0;'>{html_text}</p>")
        self.scroll_to_bottom()

    def start_typing_stream(self, role: str, text: str):
        # If timer is running, stop and complete it instantly
        if self.typing_timer.isActive():
            self.typing_timer.stop()
            self.chat_history.insertHtml("".join(self.typing_queue) + "</span><br/><br/>")
            self.scroll_to_bottom()
            
        color = "#00FF66" if role == "Buddy" else "#FFFFFF"
        self.chat_history.append(f"<p style='margin: 0; padding: 0; color:{color}; font-weight:bold;'>{role}:</p>")
        self.chat_history.append("<span style='color:#e0e0e0;'>")
        self.typing_queue = list(text)
        self.typing_timer.start(15)  # append character every 15ms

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
            self.chat_history.insertHtml("</span><br/><br/>")
            self.scroll_to_bottom()

    def scroll_to_bottom(self):
        self.chat_history.verticalScrollBar().setValue(self.chat_history.verticalScrollBar().maximum())

    def send_text(self):
        text = self.input_field.toPlainText().strip()
        if not text:
            return
        self.input_field.clear()
        self.append_chat_msg("You", text)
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
            # Append user spoken transcription if available
            user_text = data.get("text") or data.get("command")
            if user_text:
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
        log_file = "logs/buddy.log"
        if os.path.exists(log_file):
            try:
                with open(log_file, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read()
                if self.text_area.toPlainText() != content:
                    self.text_area.setPlainText(content)
                    self.text_area.verticalScrollBar().setValue(self.text_area.verticalScrollBar().maximum())
            except Exception:
                pass

class SettingsWindow(QWidget):
    """Qt-based settings JSON configuration window"""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Buddy Settings")
        self.resize(600, 450)
        self.settings_path = "config/settings.json"
        
        layout = QVBoxLayout(self)
        lbl = QLabel("Settings JSON Configuration:")
        layout.addWidget(lbl)
        
        self.text_area = QTextEdit()
        self.text_area.setFont(QFont("Consolas", 10))
        self.text_area.setStyleSheet("background-color: #1e1e1e; color: #cccccc;")
        layout.addWidget(self.text_area)
        
        if os.path.exists(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    self.text_area.setPlainText(f.read())
            except Exception:
                self.text_area.setPlainText("{}")
        else:
            self.text_area.setPlainText("{}")
            
        btn_layout = QHBoxLayout()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.close)
        btn_layout.addWidget(cancel_btn)
        
        save_btn = QPushButton("Save & Close")
        save_btn.clicked.connect(self.save)
        btn_layout.addWidget(save_btn)
        
        layout.addLayout(btn_layout)
        
    def save(self):
        content = self.text_area.toPlainText()
        try:
            parsed = json.loads(content)
            with open(self.settings_path, "w", encoding="utf-8") as f:
                json.dump(parsed, f, indent=2)
            self.close()
        except Exception as exc:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.critical(self, "Error", f"Invalid JSON:\n{exc}")

def start_ui(assistant_manager):
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    
    window = BuddyTerminalWindow(assistant_manager)
    window.show()
    
    # System Tray
    tray = QSystemTrayIcon(window)
    if os.path.exists("assets/icon.ico"):
        tray.setIcon(QIcon("assets/icon.ico"))
    else:
        tray.setIcon(QIcon())
        
    menu = QMenu()
    settings_action = menu.addAction("Settings")
    logs_action = menu.addAction("Logs")
    show_action = menu.addAction("Show Chat")
    quit_action = menu.addAction("Quit")
    
    def open_settings():
        window.settings_win = SettingsWindow()
        window.settings_win.show()
        
    def open_logs():
        window.logs_win = LogViewerWindow()
        window.logs_win.show()
        
    settings_action.triggered.connect(open_settings)
    logs_action.triggered.connect(open_logs)
    show_action.triggered.connect(window.showNormal)
    
    def on_quit():
        assistant_manager.stop()
        tray.hide()
        QApplication.quit()
        
    quit_action.triggered.connect(on_quit)
    
    tray.setContextMenu(menu)
    tray.show()
    
    def tray_activated(reason):
        if reason == QSystemTrayIcon.DoubleClick or reason == QSystemTrayIcon.Trigger:
            window.showNormal()
            window.activateWindow()
            
    tray.activated.connect(tray_activated)
    
    sys.exit(app.exec())
