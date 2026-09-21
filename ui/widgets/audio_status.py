"""
Audio Status Widget for Sam Desktop UI.

Displays live status of audio hardware, TTS synthesis, and mic level.
"""

from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QProgressBar
from PySide6.QtCore import Qt


class AudioStatusWidget(QWidget):
    """
    Renders real-time audio pipeline state.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)

        # Title
        title = QLabel("AUDIO STATUS")
        title.setStyleSheet("color: #58a6ff; font-weight: bold; font-size: 11px; letter-spacing: 1px;")
        layout.addWidget(title)

        # Speaker info
        self.lbl_speaker = QLabel("SPEAKER: Realtek Audio (DirectSound)")
        self.lbl_speaker.setStyleSheet("color: #8b949e; font-family: 'Consolas'; font-size: 11px;")
        layout.addWidget(self.lbl_speaker)

        # TTS state
        self.lbl_tts = QLabel("TTS: IDLE")
        self.lbl_tts.setStyleSheet("color: #7ee787; font-family: 'Consolas'; font-size: 11px;")
        layout.addWidget(self.lbl_tts)

        # Voice input state
        self.lbl_voice_in = QLabel("VOICE IN: IDLE")
        self.lbl_voice_in.setStyleSheet("color: #8b949e; font-family: 'Consolas'; font-size: 11px;")
        layout.addWidget(self.lbl_voice_in)

        # Mic Level Meter
        self.meter = QProgressBar()
        self.meter.setRange(0, 100)
        self.meter.setValue(0)
        self.meter.setFixedHeight(6)
        self.meter.setTextVisible(False)
        self.meter.setStyleSheet(
            "QProgressBar { background-color: #21262d; border: none; border-radius: 3px; }"
            "QProgressBar::chunk { background-color: #00e676; border-radius: 3px; }"
        )
        layout.addWidget(self.meter)

    def set_tts_state(self, state: str):
        color = "#00f0ff" if state in ("PLAYING", "DRAINING") else ("#ffb86c" if state == "SYNTHESIZING" else "#7ee787")
        self.lbl_tts.setText(f"TTS: {state}")
        self.lbl_tts.setStyleSheet(f"color: {color}; font-family: 'Consolas'; font-size: 11px;")

    def set_voice_in_state(self, state: str):
        color = "#ff5555" if state == "SUPPRESSED" else ("#00e676" if state in ("LISTENING", "CAPTURING") else "#8b949e")
        self.lbl_voice_in.setText(f"VOICE IN: {state}")
        self.lbl_voice_in.setStyleSheet(f"color: {color}; font-family: 'Consolas'; font-size: 11px;")

    def set_mic_level(self, rms: float):
        pct = int(min(1.0, rms * 4.0) * 100)
        self.meter.setValue(pct)
