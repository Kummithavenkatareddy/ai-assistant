"""
Sam Central Visualizer Widget.

Custom Qt widget providing high-performance, low-CPU circular animated visuals
responding directly to authoritative Sam runtime states:
  - IDLE: slow breathing concentric rings with soft cyber-glow
  - LISTENING: circular waveform reacting to live microphone RMS amplitude
  - THINKING: rotating segmented processing ring with orbital particles
  - SPEAKING: state-driven rhythmic vocal pulse rings
  - EXECUTING: active radar sweep and processing progress rings
  - WAITING_FOR_CONFIRMATION: pulsing amber warning rings
  - ERROR: pulsing crimson hazard ring
"""

import math
import time
from typing import Optional
from PySide6.QtCore import Qt, QTimer, QRectF, QPointF
from PySide6.QtGui import QPainter, QColor, QPen, QBrush, QPainterPath, QFont, QRadialGradient
from PySide6.QtWidgets import QWidget


class SamVisualizerWidget(QWidget):
    """
    State-driven circular animated visualizer for Sam.
    """

    STATE_COLORS = {
        "IDLE": QColor(0, 229, 255),                     # Electric Cyan
        "LISTENING": QColor(0, 255, 200),                # Neon Mint/Cyan
        "THINKING": QColor(189, 147, 249),               # Neon Lavender/Purple
        "SPEAKING": QColor(80, 250, 123),                # Neon Emerald Green
        "EXECUTING": QColor(0, 229, 255),                # Cyber Blue/Cyan
        "WAITING_FOR_CONFIRMATION": QColor(255, 184, 108), # Cyber Amber
        "ERROR": QColor(255, 85, 85),                    # Crimson Red
    }

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setMinimumSize(220, 220)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)

        self._state: str = "IDLE"
        self._amplitude: float = 0.0
        self._target_amplitude: float = 0.0
        self._phase: float = 0.0
        self._rotation_angle: float = 0.0
        self._pulse_radius: float = 0.0

        # Animation timer at ~30 FPS for minimal CPU consumption (<2% CPU)
        self._timer = QTimer(self)
        self._timer.setInterval(33)  # ~30 FPS
        self._timer.timeout.connect(self._on_tick)
        self._timer.start()

    @property
    def state(self) -> str:
        return self._state

    def set_state(self, state: str) -> None:
        """Sets active visualizer state."""
        normalized = state.upper().strip()
        if normalized not in self.STATE_COLORS:
            normalized = "IDLE"
        if self._state != normalized:
            self._state = normalized
            self.update()

    def set_amplitude(self, amp: float) -> None:
        """Sets audio RMS amplitude (0.0 to 1.0) for reactive waveforms."""
        self._target_amplitude = max(0.0, min(1.0, float(amp)))

    def _on_tick(self) -> None:
        """Advances animation state."""
        self._phase += 0.05
        if self._phase > 2 * math.pi:
            self._phase -= 2 * math.pi

        # Rotate thinking & executing scanners
        if self._state in ("THINKING", "EXECUTING"):
            self._rotation_angle = (self._rotation_angle + 3.0) % 360.0
        else:
            self._rotation_angle = (self._rotation_angle + 0.8) % 360.0

        # Smoothly interpolate amplitude with decay
        self._amplitude += (self._target_amplitude - self._amplitude) * 0.35
        # Natural decay if no new amplitude arrives
        self._target_amplitude *= 0.85

        # Speaking ripple expansion
        if self._state == "SPEAKING":
            self._pulse_radius = (self._pulse_radius + 1.8) % 45.0
        else:
            self._pulse_radius = 0.0

        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        w = self.width()
        h = self.height()
        cx = w / 2.0
        cy = h / 2.0
        base_radius = min(w, h) * 0.32

        color = self.STATE_COLORS.get(self._state, self.STATE_COLORS["IDLE"])

        # 1. Subtle Radial Background Glow
        glow_radius = base_radius * 1.35
        radial_grad = QRadialGradient(cx, cy, glow_radius)
        glow_color = QColor(color)
        glow_color.setAlpha(35 if self._state != "IDLE" else 20)
        radial_grad.setColorAt(0.0, glow_color)
        radial_grad.setColorAt(0.7, QColor(color.red(), color.green(), color.blue(), 8))
        radial_grad.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setBrush(QBrush(radial_grad))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(cx, cy), glow_radius, glow_radius)

        # 2. Outer Technical Reticle Ring (dashed / segmented)
        outer_reticle_radius = base_radius * 1.18
        pen_reticle = QPen(QColor(color.red(), color.green(), color.blue(), 60), 1.0, Qt.PenStyle.DashLine)
        pen_reticle.setDashPattern([3, 6])
        painter.setPen(pen_reticle)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), outer_reticle_radius, outer_reticle_radius)

        # 3. State-Specific Core Visualization
        if self._state == "IDLE":
            self._draw_idle(painter, cx, cy, base_radius, color)
        elif self._state == "LISTENING":
            self._draw_listening(painter, cx, cy, base_radius, color)
        elif self._state == "THINKING":
            self._draw_thinking(painter, cx, cy, base_radius, color)
        elif self._state == "SPEAKING":
            self._draw_speaking(painter, cx, cy, base_radius, color)
        elif self._state == "EXECUTING":
            self._draw_executing(painter, cx, cy, base_radius, color)
        elif self._state == "WAITING_FOR_CONFIRMATION":
            self._draw_waiting(painter, cx, cy, base_radius, color)
        elif self._state == "ERROR":
            self._draw_error(painter, cx, cy, base_radius, color)

        # 4. Center Core Hub with state label
        self._draw_center_hub(painter, cx, cy, base_radius * 0.42, color)

    def _draw_idle(self, painter: QPainter, cx: float, cy: float, r: float, color: QColor) -> None:
        """Slow breathing concentric rings."""
        breath = math.sin(self._phase) * 4.0
        r_breath = r + breath

        # Outer breathing ring
        pen_outer = QPen(QColor(color.red(), color.green(), color.blue(), 130), 1.8)
        painter.setPen(pen_outer)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), r_breath, r_breath)

        # Inner pulsing ring
        r_inner = r * 0.72 - breath * 0.5
        pen_inner = QPen(QColor(color.red(), color.green(), color.blue(), 80), 1.2)
        painter.setPen(pen_inner)
        painter.drawEllipse(QPointF(cx, cy), r_inner, r_inner)

        # 4 small orbital ticks
        for i in range(4):
            ang = (i * 90.0 + self._rotation_angle) * (math.pi / 180.0)
            tx = cx + (r_breath + 6) * math.cos(ang)
            ty = cy + (r_breath + 6) * math.sin(ang)
            painter.setBrush(QBrush(color))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(tx, ty), 2.0, 2.0)

    def _draw_listening(self, painter: QPainter, cx: float, cy: float, r: float, color: QColor) -> None:
        """Circular waveform dynamically reacting to microphone RMS."""
        num_points = 36
        path = QPainterPath()
        amp_factor = max(self._amplitude, 0.05) * 28.0

        for i in range(num_points):
            angle = (i / num_points) * 2.0 * math.pi
            # Sine wave ripple combined with RMS
            wave = math.sin(angle * 6.0 + self._phase * 3.0) * amp_factor
            r_pt = r + wave
            px = cx + r_pt * math.cos(angle)
            py = cy + r_pt * math.sin(angle)
            if i == 0:
                path.moveTo(px, py)
            else:
                path.lineTo(px, py)
        path.closeSubpath()

        # Reactive waveform outline
        pen = QPen(QColor(color.red(), color.green(), color.blue(), 230), 2.2)
        painter.setPen(pen)
        painter.setBrush(QColor(color.red(), color.green(), color.blue(), 25))
        painter.drawPath(path)

        # Outer microphone energy aura
        extra_r = r + amp_factor * 1.4 + 5.0
        pen_extra = QPen(QColor(color.red(), color.green(), color.blue(), 70), 1.0, Qt.PenStyle.DotLine)
        painter.setPen(pen_extra)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), extra_r, extra_r)

    def _draw_thinking(self, painter: QPainter, cx: float, cy: float, r: float, color: QColor) -> None:
        """Dual counter-rotating segmented futuristic scanner rings."""
        rect = QRectF(cx - r, cy - r, r * 2.0, r * 2.0)

        # Primary rotating segment
        pen_arc1 = QPen(color, 3.2)
        pen_arc1.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen_arc1)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        start_angle = int(self._rotation_angle * 16)
        span_angle = int(120 * 16)
        painter.drawArc(rect, start_angle, span_angle)

        # Opposite segment
        painter.drawArc(rect, start_angle + int(180 * 16), int(60 * 16))

        # Inner counter-rotating ring
        r_inner = r * 0.72
        rect_inner = QRectF(cx - r_inner, cy - r_inner, r_inner * 2.0, r_inner * 2.0)
        pen_arc2 = QPen(QColor(0, 229, 255, 180), 2.0)
        pen_arc2.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen_arc2)
        start_inner = int(-self._rotation_angle * 1.6 * 16)
        painter.drawArc(rect_inner, start_inner, int(90 * 16))
        painter.drawArc(rect_inner, start_inner + int(180 * 16), int(90 * 16))

    def _draw_speaking(self, painter: QPainter, cx: float, cy: float, r: float, color: QColor) -> None:
        """Rhythmic acoustic ripples expanding outwards from the center hub."""
        # Main base ring
        pen_base = QPen(color, 2.0)
        painter.setPen(pen_base)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), r, r)

        # Expanding ripple 1
        r1 = r + self._pulse_radius
        alpha1 = max(0, int(190 * (1.0 - (self._pulse_radius / 45.0))))
        pen_rip1 = QPen(QColor(color.red(), color.green(), color.blue(), alpha1), 1.5)
        painter.setPen(pen_rip1)
        painter.drawEllipse(QPointF(cx, cy), r1, r1)

        # Expanding ripple 2 (offset)
        r2 = r + ((self._pulse_radius + 22.5) % 45.0)
        alpha2 = max(0, int(190 * (1.0 - (((self._pulse_radius + 22.5) % 45.0) / 45.0))))
        pen_rip2 = QPen(QColor(color.red(), color.green(), color.blue(), alpha2), 1.2)
        painter.setPen(pen_rip2)
        painter.drawEllipse(QPointF(cx, cy), r2, r2)

    def _draw_executing(self, painter: QPainter, cx: float, cy: float, r: float, color: QColor) -> None:
        """Target reticle with radar sweep and tech crosshairs."""
        # Radar circle
        pen_main = QPen(color, 2.0)
        painter.setPen(pen_main)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), r, r)

        # Crosshairs
        pen_cross = QPen(QColor(color.red(), color.green(), color.blue(), 70), 1.0)
        painter.setPen(pen_cross)
        painter.drawLine(int(cx - r - 8), int(cy), int(cx + r + 8), int(cy))
        painter.drawLine(int(cx), int(cy - r - 8), int(cx), int(cy + r + 8))

        # Radar sweep sector line
        ang_rad = self._rotation_angle * (math.pi / 180.0)
        sx = cx + r * math.cos(ang_rad)
        sy = cy + r * math.sin(ang_rad)
        pen_sweep = QPen(QColor(color.red(), color.green(), color.blue(), 220), 2.2)
        painter.setPen(pen_sweep)
        painter.drawLine(int(cx), int(cy), int(sx), int(sy))

    def _draw_waiting(self, painter: QPainter, cx: float, cy: float, r: float, color: QColor) -> None:
        """Pulsing amber confirmation alert ring."""
        pulse = math.sin(self._phase * 3.5) * 6.0
        r_pulse = r + pulse

        pen_alert = QPen(color, 2.8, Qt.PenStyle.DashLine)
        pen_alert.setDashPattern([6, 4])
        painter.setPen(pen_alert)
        painter.setBrush(QColor(color.red(), color.green(), color.blue(), 30))
        painter.drawEllipse(QPointF(cx, cy), r_pulse, r_pulse)

        # Warning beacon dots
        for i in range(8):
            ang = (i * 45.0) * (math.pi / 180.0)
            bx = cx + (r + 10) * math.cos(ang)
            by = cy + (r + 10) * math.sin(ang)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(color))
            painter.drawEllipse(QPointF(bx, by), 2.5, 2.5)

    def _draw_error(self, painter: QPainter, cx: float, cy: float, r: float, color: QColor) -> None:
        """Crimson warning pulse with exclamation alert."""
        pulse = math.sin(self._phase * 5.0) * 5.0
        r_err = r + pulse

        pen_err = QPen(color, 3.0)
        painter.setPen(pen_err)
        painter.setBrush(QColor(color.red(), color.green(), color.blue(), 35))
        painter.drawEllipse(QPointF(cx, cy), r_err, r_err)

    def _draw_center_hub(self, painter: QPainter, cx: float, cy: float, hub_r: float, color: QColor) -> None:
        """Draws the dark central hub with state label badge."""
        # Hub background circle
        painter.setPen(QPen(QColor(color.red(), color.green(), color.blue(), 160), 1.5))
        painter.setBrush(QBrush(QColor(13, 17, 23, 240)))
        painter.drawEllipse(QPointF(cx, cy), hub_r, hub_r)

        # Center pulse core
        core_r = hub_r * 0.35 + math.sin(self._phase * 2.0) * 1.5
        core_color = QColor(color)
        core_color.setAlpha(180)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(core_color))
        painter.drawEllipse(QPointF(cx, cy), core_r, core_r)

        # State text below hub
        painter.setPen(QColor(230, 240, 250))
        font = QFont("Segoe UI", 8, QFont.Weight.Bold)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.2)
        painter.setFont(font)
        display_text = self._state.replace("_", " ")
        text_rect = QRectF(cx - 80, cy + hub_r + 6, 160, 20)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, display_text)
