"""
Sam Visualizer Widget.

Futuristic orb/wave visualizer driven strictly by EventBus states (IDLE, LISTENING, THINKING, SPEAKING, ERROR).
Renders smoothly with QPainter.
"""

import math
from PySide6.QtWidgets import QWidget
from PySide6.QtGui import QPainter, QColor, QPen, QBrush, QRadialGradient
from PySide6.QtCore import Qt, QTimer


class SamVisualizerWidget(QWidget):
    """
    Renders the assistant's visual presence.
    Colors and motion reflect system state:
    - IDLE: Subtle cyan glow
    - LISTENING: Active emerald ring
    - THINKING: Violet / cyan rotating wave
    - SPEAKING: Dynamic pulsing cyan orb
    - EXECUTING: Amber orbit
    - ERROR: Crimson glow
    """

    STATE_COLORS = {
        "IDLE": (0, 240, 255),                  # Cyan
        "PASSIVE": (0, 240, 255),               # Cyan
        "ACTIVATING": (0, 230, 118),            # Emerald Green
        "LISTENING": (0, 230, 118),             # Emerald Green
        "ACTIVE_LISTENING": (0, 230, 118),      # Emerald Green
        "TRANSCRIBING": (0, 230, 118),          # Emerald Green
        "WAITING_FOR_USER": (0, 230, 118),      # Emerald Green
        "INPUT_READY": (189, 147, 249),         # Purple / Lavender
        "THINKING": (189, 147, 249),            # Purple / Lavender
        "PROCESSING": (189, 147, 249),          # Purple / Lavender
        "EXECUTING": (255, 184, 108),           # Amber
        "SPEAKING": (0, 240, 255),              # Bright Cyan
        "WAITING_FOR_CONFIRMATION": (255, 170, 0),
        "ERROR": (255, 85, 85),                 # Crimson
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(220, 220)
        self._state = "IDLE"
        self._phase = 0.0
        self._amplitude = 0.2
        self._mic_level = 0.0

        # Animation timer (30 FPS for smooth, efficient rendering)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start(33)

    def set_state(self, state: str):
        norm = state.upper().strip()
        if norm in self.STATE_COLORS:
            self._state = norm
        else:
            self._state = "IDLE"
        self.update()

    def set_mic_level(self, level: float):
        self._mic_level = max(0.0, min(1.0, level * 3.0))

    def _on_tick(self):
        self._phase += 0.06
        if self._phase > 2 * math.pi:
            self._phase -= 2 * math.pi
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        w = self.width()
        h = self.height()
        cx = w / 2.0
        cy = h / 2.0
        base_r = min(w, h) * 0.32

        r, g, b = self.STATE_COLORS.get(self._state, (0, 240, 255))

        # Dynamic pulse offset
        if self._state == "SPEAKING":
            pulse = math.sin(self._phase * 3) * 12.0 + 8.0
        elif self._state == "LISTENING":
            pulse = self._mic_level * 25.0 + math.sin(self._phase * 2) * 5.0
        elif self._state == "THINKING":
            pulse = math.sin(self._phase * 2.5) * 8.0
        else:
            pulse = math.sin(self._phase) * 3.0

        radius = base_r + pulse

        # Outer radial glow
        grad = QRadialGradient(cx, cy, radius * 1.5)
        grad.setColorAt(0.0, QColor(r, g, b, 90))
        grad.setColorAt(0.5, QColor(r, g, b, 30))
        grad.setColorAt(1.0, QColor(r, g, b, 0))
        painter.setBrush(QBrush(grad))
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(cx - radius * 1.5, cy - radius * 1.5, radius * 3.0, radius * 3.0)

        # Core Orb
        core_grad = QRadialGradient(cx, cy, radius)
        core_grad.setColorAt(0.0, QColor(255, 255, 255, 220))
        core_grad.setColorAt(0.35, QColor(r, g, b, 180))
        core_grad.setColorAt(0.9, QColor(r, g, b, 70))
        core_grad.setColorAt(1.0, QColor(r, g, b, 20))
        painter.setBrush(QBrush(core_grad))
        painter.drawEllipse(cx - radius, cy - radius, radius * 2.0, radius * 2.0)

        # Orbiting ring
        pen = QPen(QColor(r, g, b, 200), 2.0)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)

        orbit_r = radius * 1.15
        painter.drawArc(
            int(cx - orbit_r),
            int(cy - orbit_r),
            int(orbit_r * 2),
            int(orbit_r * 2),
            int((self._phase * 57.3) * 16),
            int(120 * 16)
        )
        painter.drawArc(
            int(cx - orbit_r),
            int(cy - orbit_r),
            int(orbit_r * 2),
            int(orbit_r * 2),
            int(((self._phase + math.pi) * 57.3) * 16),
            int(120 * 16)
        )
