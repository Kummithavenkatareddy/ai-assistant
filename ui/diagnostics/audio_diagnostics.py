"""
Audio Diagnostics Panel for Sam Desktop UI.

Exposes hardware metrics, endpoint configurations, and production diagnostic buttons:
[TEST SPEAKER], [TEST VOICE], [STOP AUDIO].
"""

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFrame, QGridLayout
)
from PySide6.QtCore import Qt, Signal
from services.audio.audio_runtime import get_audio_runtime
from pipelines.voice.tts_runtime import get_tts_runtime


class AudioDiagnosticsWidget(QWidget):
    """
    Dedicated audio diagnostic controls and live endpoint metrics.
    """

    sig_test_speaker = Signal()
    sig_test_voice = Signal()
    sig_stop_audio = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # Header
        title = QLabel("AUDIO DIAGNOSTICS")
        title.setStyleSheet("color: #58a6ff; font-weight: bold; font-size: 11px; letter-spacing: 1px;")
        layout.addWidget(title)

        # Metrics Card
        card = QFrame()
        card.setStyleSheet("background-color: #090d13; border: 1px solid #21262d; border-radius: 6px; padding: 6px;")
        grid = QGridLayout(card)
        grid.setSpacing(4)

        # Output info
        grid.addWidget(QLabel("Output:"), 0, 0)
        self.lbl_out_dev = QLabel("Speaker (Realtek(R) Audio)")
        self.lbl_out_dev.setStyleSheet("color: #7ee787; font-family: 'Consolas'; font-size: 11px;")
        grid.addWidget(self.lbl_out_dev, 0, 1)

        grid.addWidget(QLabel("Output API:"), 1, 0)
        self.lbl_out_api = QLabel("Windows DirectSound (idx: 10)")
        self.lbl_out_api.setStyleSheet("color: #8b949e; font-family: 'Consolas'; font-size: 11px;")
        grid.addWidget(self.lbl_out_api, 1, 1)

        # TTS Info
        grid.addWidget(QLabel("TTS Engine:"), 2, 0)
        self.lbl_tts_info = QLabel("Kokoro v1.0 ONNX (af_heart)")
        self.lbl_tts_info.setStyleSheet("color: #bd93f9; font-family: 'Consolas'; font-size: 11px;")
        grid.addWidget(self.lbl_tts_info, 2, 1)

        # Last playback
        grid.addWidget(QLabel("Last Request:"), 3, 0)
        self.lbl_last_req = QLabel("--")
        self.lbl_last_req.setStyleSheet("color: #c9d1d9; font-family: 'Consolas'; font-size: 11px;")
        grid.addWidget(self.lbl_last_req, 3, 1)

        layout.addWidget(card)

        # Diagnostic Buttons
        btn_box = QHBoxLayout()
        btn_box.setSpacing(6)

        self.btn_test_spk = QPushButton("TEST SPEAKER")
        self.btn_test_spk.setCursor(Qt.PointingHandCursor)
        self.btn_test_spk.setStyleSheet(
            "QPushButton { background-color: #21262d; color: #58a6ff; font-weight: bold; "
            "border: 1px solid #30363d; border-radius: 4px; padding: 6px 10px; font-size: 11px; }"
            "QPushButton:hover { background-color: #30363d; color: #79c0ff; }"
        )
        self.btn_test_spk.clicked.connect(self.sig_test_speaker)
        btn_box.addWidget(self.btn_test_spk)

        self.btn_test_voc = QPushButton("TEST VOICE")
        self.btn_test_voc.setCursor(Qt.PointingHandCursor)
        self.btn_test_voc.setStyleSheet(
            "QPushButton { background-color: #21262d; color: #bc8cff; font-weight: bold; "
            "border: 1px solid #30363d; border-radius: 4px; padding: 6px 10px; font-size: 11px; }"
            "QPushButton:hover { background-color: #30363d; color: #d2a8ff; }"
        )
        self.btn_test_voc.clicked.connect(self.sig_test_voice)
        btn_box.addWidget(self.btn_test_voc)

        self.btn_stop = QPushButton("STOP AUDIO")
        self.btn_stop.setCursor(Qt.PointingHandCursor)
        self.btn_stop.setStyleSheet(
            "QPushButton { background-color: #21262d; color: #f85149; font-weight: bold; "
            "border: 1px solid #30363d; border-radius: 4px; padding: 6px 10px; font-size: 11px; }"
            "QPushButton:hover { background-color: #b62324; color: white; }"
        )
        self.btn_stop.clicked.connect(self.sig_stop_audio)
        btn_box.addWidget(self.btn_stop)

        layout.addLayout(btn_box)

    def set_last_playback(self, req_id: str, status: str):
        self.lbl_last_req.setText(f"{req_id} ({status})")
