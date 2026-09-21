"""
Status Bar Widget for Sam Desktop UI.

Bottom information strip displaying model status, audio device, and system state.
"""

from PySide6.QtWidgets import QWidget, QHBoxLayout, QLabel
from PySide6.QtCore import Qt


class StatusBarWidget(QWidget):
    """
    Bottom dock bar displaying engine health and active device.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 4, 12, 4)
        layout.setSpacing(20)

        # Status badge
        self.lbl_status = QLabel("STATUS: ONLINE")
        self.lbl_status.setStyleSheet("color: #7ee787; font-family: 'Consolas'; font-size: 11px; font-weight: bold;")
        layout.addWidget(self.lbl_status)

        # AI Engine
        self.lbl_ai = QLabel("AI: Qwen3 Local (Cascade: Cloud Gemini)")
        self.lbl_ai.setStyleSheet("color: #8b949e; font-family: 'Consolas'; font-size: 11px;")
        layout.addWidget(self.lbl_ai)

        # Audio Output
        self.lbl_audio = QLabel("AUDIO: Realtek Speaker (DirectSound)")
        self.lbl_audio.setStyleSheet("color: #8b949e; font-family: 'Consolas'; font-size: 11px;")
        layout.addWidget(self.lbl_audio)

        layout.addStretch()

        # Version
        self.lbl_ver = QLabel("Sam v2.0-P0.14")
        self.lbl_ver.setStyleSheet("color: #484f58; font-family: 'Consolas'; font-size: 11px;")
        layout.addWidget(self.lbl_ver)

    def set_system_status(self, status: str, color: str = "#7ee787"):
        self.lbl_status.setText(f"STATUS: {status.upper()}")
        self.lbl_status.setStyleSheet(f"color: {color}; font-family: 'Consolas'; font-size: 11px; font-weight: bold;")
