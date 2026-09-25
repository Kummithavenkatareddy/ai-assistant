"""
Command Input Widget for Sam Desktop UI.

Provides text prompt bar, SEND button, HOLD TO TALK button, and MIC toggle.
"""

from PySide6.QtWidgets import (
    QWidget, QHBoxLayout, QLineEdit, QPushButton, QLabel
)
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeyEvent


class HoldToTalkButton(QPushButton):
    """Button triggering push-to-talk on press and transcribing on release."""

    sig_pressed = Signal()
    sig_released = Signal()

    def __init__(self, text="HOLD TO TALK", parent=None):
        super().__init__(text, parent)
        self.setCursor(Qt.PointingHandCursor)
        self._is_down = False

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._is_down = True
            self.sig_pressed.emit()
            self.setText("LISTENING...")
            self.setStyleSheet("background-color: #ff5555; color: white; font-weight: bold; border-radius: 6px; padding: 8px 16px;")
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._is_down:
            self._is_down = False
            self.sig_released.emit()
            self.setText("HOLD TO TALK")
            self.setStyleSheet("")
        super().mouseReleaseEvent(event)


class CommandInputWidget(QWidget):
    """
    Bottom input dock containing:
    - Text command entry
    - SEND button
    - HOLD TO TALK button
    - MIC toggle
    """

    sig_submit_text = Signal(str)
    sig_start_ptt = Signal()
    sig_stop_ptt = Signal()
    sig_toggle_mic = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(10)

        # Text line edit
        self.input_field = QLineEdit()
        self.input_field.setPlaceholderText("Enter command or ask Sam anything... (Press Enter)")
        self.input_field.returnPressed.connect(self._on_send)
        self.input_field.setStyleSheet(
            "QLineEdit { background-color: #161b22; color: #f0f6fc; border: 1px solid #30363d; "
            "border-radius: 6px; padding: 10px 14px; font-size: 14px; font-family: 'Consolas', 'Segoe UI'; }"
            "QLineEdit:focus { border: 1px solid #00f0ff; }"
        )
        layout.addWidget(self.input_field, stretch=1)

        # SEND button
        self.btn_send = QPushButton("SEND")
        self.btn_send.setCursor(Qt.PointingHandCursor)
        self.btn_send.setStyleSheet(
            "QPushButton { background-color: #238636; color: white; font-weight: bold; "
            "border-radius: 6px; padding: 10px 18px; font-size: 13px; }"
            "QPushButton:hover { background-color: #2ea043; }"
        )
        self.btn_send.clicked.connect(self._on_send)
        layout.addWidget(self.btn_send)

        # HOLD TO TALK button
        self.btn_ptt = HoldToTalkButton("HOLD TO TALK")
        self.btn_ptt.setStyleSheet(
            "QPushButton { background-color: #1f6feb; color: white; font-weight: bold; "
            "border-radius: 6px; padding: 10px 18px; font-size: 13px; }"
            "QPushButton:hover { background-color: #388bfd; }"
        )
        self.btn_ptt.sig_pressed.connect(self.sig_start_ptt)
        self.btn_ptt.sig_released.connect(self.sig_stop_ptt)
        layout.addWidget(self.btn_ptt)

        # MIC TOGGLE / STATUS button
        self._mic_enabled = True
        self._mic_status = "INITIALIZING"
        self.btn_mic_toggle = QPushButton("MIC: INITIALIZING")
        self.btn_mic_toggle.setCursor(Qt.PointingHandCursor)
        self.btn_mic_toggle.setStyleSheet(
            "QPushButton { background-color: #21262d; color: #e3b341; font-weight: bold; "
            "border: 1px solid #30363d; border-radius: 6px; padding: 10px 14px; font-size: 13px; }"
            "QPushButton:hover { background-color: #30363d; }"
        )
        self.btn_mic_toggle.clicked.connect(self._on_toggle_mic)
        layout.addWidget(self.btn_mic_toggle)

    def _on_send(self):
        text = self.input_field.text().strip()
        if text:
            self.sig_submit_text.emit(text)
            self.input_field.clear()

    def get_mic_status(self) -> str:
        """Returns the current mic status label string."""
        return self._mic_status

    def set_mic_status(self, status: str):
        """Updates mic status badge to reflect live hardware state."""
        st = status.upper().strip()
        self._mic_status = st

        if st in ("ON", "READY", "ACTIVE", "RUNNING"):
            self._mic_enabled = True
            self.btn_mic_toggle.setText("MIC: ON")
            self.btn_mic_toggle.setStyleSheet(
                "QPushButton { background-color: #12301c; color: #3fb950; font-weight: bold; "
                "border: 1px solid #238636; border-radius: 6px; padding: 10px 14px; font-size: 13px; }"
                "QPushButton:hover { background-color: #1a4226; }"
            )
        elif st in ("OFF", "STOPPED", "MUTED", "DISABLED"):
            self._mic_enabled = False
            self.btn_mic_toggle.setText("MIC: OFF")
            self.btn_mic_toggle.setStyleSheet(
                "QPushButton { background-color: #21262d; color: #8b949e; font-weight: bold; "
                "border: 1px solid #30363d; border-radius: 6px; padding: 10px 14px; font-size: 13px; }"
                "QPushButton:hover { background-color: #30363d; }"
            )
        elif st in ("INITIALIZING", "INITIALISING"):
            self.btn_mic_toggle.setText("MIC: INITIALIZING")
            self.btn_mic_toggle.setStyleSheet(
                "QPushButton { background-color: #21262d; color: #e3b341; font-weight: bold; "
                "border: 1px solid #d29922; border-radius: 6px; padding: 10px 14px; font-size: 13px; }"
                "QPushButton:hover { background-color: #2c2214; }"
            )
        elif st == "RECEIVING":
            self.btn_mic_toggle.setText("MIC: RECEIVING")
            self.btn_mic_toggle.setStyleSheet(
                "QPushButton { background-color: #12301c; color: #3fb950; font-weight: bold; "
                "border: 1px solid #238636; border-radius: 6px; padding: 10px 14px; font-size: 13px; }"
                "QPushButton:hover { background-color: #1a4226; }"
            )
        elif st == "NO_SIGNAL":
            self.btn_mic_toggle.setText("MIC: NO SIGNAL")
            self.btn_mic_toggle.setStyleSheet(
                "QPushButton { background-color: #2c2214; color: #d29922; font-weight: bold; "
                "border: 1px solid #9e6a03; border-radius: 6px; padding: 10px 14px; font-size: 13px; }"
                "QPushButton:hover { background-color: #382c18; }"
            )
        elif st == "ERROR":
            self.btn_mic_toggle.setText("MIC: ERROR")
            self.btn_mic_toggle.setStyleSheet(
                "QPushButton { background-color: #3d1418; color: #f85149; font-weight: bold; "
                "border: 1px solid #da3633; border-radius: 6px; padding: 10px 14px; font-size: 13px; }"
                "QPushButton:hover { background-color: #4a191e; }"
            )

    def _on_toggle_mic(self):
        target_enabled = not (self._mic_status in ("ON", "READY", "ACTIVE", "RUNNING", "RECEIVING"))
        self.sig_toggle_mic.emit(target_enabled)
