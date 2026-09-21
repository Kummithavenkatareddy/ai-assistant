"""
Activity Log Console Widget for Sam Desktop UI.

Terminal-like display showing execution trace, assistant thoughts, and system actions.
"""

from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QTextEdit, QLabel, QPushButton
from PySide6.QtCore import Qt


class ActivityLogWidget(QWidget):
    """
    Console log pane showing system actions, task progress, and speech transcripts.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        # Header bar
        header = QHBoxLayout()
        title = QLabel("ACTIVITY CONSOLE")
        title.setStyleSheet("color: #58a6ff; font-weight: bold; font-size: 11px; letter-spacing: 1px;")
        header.addWidget(title)
        header.addStretch()

        btn_clear = QPushButton("CLEAR")
        btn_clear.setStyleSheet("background: transparent; color: #8b949e; border: none; font-size: 11px; cursor: pointer;")
        btn_clear.clicked.connect(self.clear_logs)
        header.addWidget(btn_clear)
        layout.addLayout(header)

        # Text Console
        self.console = QTextEdit()
        self.console.setReadOnly(True)
        self.console.setStyleSheet(
            "QTextEdit { background-color: #090d13; color: #c9d1d9; border: 1px solid #21262d; "
            "border-radius: 6px; font-family: 'Consolas', 'Courier New'; font-size: 12px; line-height: 1.4; padding: 6px; }"
        )
        layout.addWidget(self.console, stretch=1)

    def append_log(self, text: str, level: str = "INFO"):
        color_map = {
            "INFO": "#8b949e",
            "STATE": "#00f0ff",
            "TTS": "#bd93f9",
            "INPUT": "#00e676",
            "TASK": "#ffb86c",
            "ERROR": "#ff5555",
            "SUCCESS": "#50fa7b",
        }
        color = color_map.get(level.upper(), "#c9d1d9")
        formatted = f"<span style='color: {color};'>[{level.upper()}]</span> {text}"
        self.console.append(formatted)
        # Auto-scroll to bottom
        self.console.verticalScrollBar().setValue(self.console.verticalScrollBar().maximum())

    def clear_logs(self):
        self.console.clear()
