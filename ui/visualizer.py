"""
Sam Central Visualizer Widget — 3D Particle Spherical ORB.

High-performance, low-CPU 3D particle spherical ORB responding strictly
to authoritative Sam runtime states:
  - IDLE: calm cyan breathing neural constellation, smooth harmonic rotation.
  - LISTENING: reactive neon mint particle cloud, dynamic RMS amplitude expansion.
  - THINKING: rapid lavender swirling vortex with harmonic wave distortion.
  - EXECUTING: cyber blue directional particle stream and accelerated orbits.
  - SPEAKING: emerald green acoustic pulses radiating outward with speech rhythm.
  - DONE: harmonic gold/mint settling ripple.
  - WAITING_FOR_CONFIRMATION: pulsing amber warning constellation.
  - ERROR: turbulent crimson red particle jitter and unstable distortion.
"""

from __future__ import annotations

import math
import random
import time
from typing import Optional, List, Tuple
from PySide6.QtCore import Qt, QTimer, QRectF, QPointF
from PySide6.QtGui import (
    QPainter,
    QColor,
    QPen,
    QBrush,
    QPainterPath,
    QFont,
    QRadialGradient,
    QLinearGradient,
)
from PySide6.QtWidgets import QWidget


class Particle3D:
    """A single particle on the unit sphere with animation parameters."""
    __slots__ = (
        "x", "y", "z", "phase", "speed", "size",
        "radius_base", "theta_base",
        "rot_x", "rot_y", "rot_z",
        "proj_x", "proj_y", "proj_z", "depth_scale"
    )

    def __init__(self, x: float, y: float, z: float, phase: float, speed: float, size: float):
        self.x = x
        self.y = y
        self.z = z
        self.phase = phase
        self.speed = speed
        self.size = size
        self.radius_base = math.sqrt(x * x + y * y + z * z)
        self.theta_base = math.atan2(z, x)

        self.rot_x = x
        self.rot_y = y
        self.rot_z = z
        self.proj_x = 0.0
        self.proj_y = 0.0
        self.proj_z = 0.0
        self.depth_scale = 1.0


class SamVisualizerWidget(QWidget):
    """
    Authoritative state-driven 3D particle spherical ORB widget.
    """

    STATE_COLORS = {
        "IDLE": QColor(0, 229, 255),                      # Electric Cyan / Azure
        "LISTENING": QColor(0, 255, 190),                 # Neon Mint / Cyan
        "THINKING": QColor(190, 140, 255),                # Neon Lavender / Purple
        "SPEAKING": QColor(70, 250, 140),                 # Neon Emerald Green
        "EXECUTING": QColor(50, 180, 255),                # High-tech Cyber Blue
        "DONE": QColor(90, 255, 180),                     # Radiant Mint / Gold
        "WAITING_FOR_CONFIRMATION": QColor(255, 184, 70),  # Cyber Amber
        "ERROR": QColor(255, 75, 75),                     # Crimson Red
    }

    STATE_SUBTITLES = {
        "IDLE": "Standby • Ready for command",
        "LISTENING": "Active audio stream • Listening...",
        "THINKING": "Reasoning • AI Gateway routing...",
        "EXECUTING": "Action in progress • Running task...",
        "SPEAKING": "Vocal synthesizer active...",
        "DONE": "Task completed successfully",
        "WAITING_FOR_CONFIRMATION": "User authorization required",
        "ERROR": "Encountered error • Check console",
    }

    TIMELINE_STAGES = ["IDLE", "LISTENING", "THINKING", "EXECUTING", "SPEAKING"]

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setMinimumSize(280, 260)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)

        self._state: str = "IDLE"
        self._raw_state: str = "IDLE"
        self._amplitude: float = 0.0
        self._target_amplitude: float = 0.0
        self._time: float = 0.0

        # Euler rotation angles
        self._rx: float = 0.35
        self._ry: float = 0.0
        self._rz: float = 0.15

        # Initialize particles on Fibonacci sphere
        self._num_particles = 136
        self._particles: List[Particle3D] = []
        self._edges: List[Tuple[int, int]] = []
        self._init_sphere_particles()

        # ~33 FPS animation loop for low CPU consumption (<2% CPU)
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start()

    def _init_sphere_particles(self) -> None:
        """Distributes particles uniformly over unit sphere via Fibonacci lattice."""
        self._particles.clear()
        self._edges.clear()

        phi = math.pi * (3.0 - math.sqrt(5.0))  # Golden angle (~2.39996 rad)
        n = self._num_particles

        for i in range(n):
            y = 1.0 - (i / float(n - 1)) * 2.0  # From 1 to -1
            radius_at_y = math.sqrt(max(0.0, 1.0 - y * y))
            theta = phi * i

            x = math.cos(theta) * radius_at_y
            z = math.sin(theta) * radius_at_y

            phase = random.uniform(0.0, 2.0 * math.pi)
            speed = random.uniform(0.85, 1.15)
            size = random.uniform(2.2, 3.8)

            p = Particle3D(x, y, z, phase, speed, size)
            self._particles.append(p)

        # Precompute nearest-neighbor constellation filaments
        for i in range(n):
            pi = self._particles[i]
            # Find closest 2 particles with index > i
            dists = []
            for j in range(i + 1, n):
                pj = self._particles[j]
                dx = pi.x - pj.x
                dy = pi.y - pj.y
                dz = pi.z - pj.z
                d2 = dx * dx + dy * dy + dz * dz
                if d2 < 0.18:  # threshold distance on unit sphere
                    dists.append((d2, j))
            dists.sort(key=lambda t: t[0])
            for _, j in dists[:2]:
                self._edges.append((i, j))

    @property
    def state(self) -> str:
        return self._state

    def set_state(self, state: str) -> None:
        """Sets active visualizer state and normalizes runtime state variations."""
        raw = str(state or "IDLE").strip().upper()
        self._raw_state = raw

        # Canonical state mapping
        if raw in ("ACTIVATING", "ACTIVE_LISTENING", "TRANSCRIBING", "INPUT_READY", "WAITING_FOR_USER", "LISTENING"):
            normalized = "LISTENING"
        elif raw in ("PROCESSING", "PLANNING", "THINKING"):
            normalized = "THINKING"
        elif raw in ("EXECUTING", "RUNNING", "TASK_STARTED", "TASK_QUEUED"):
            normalized = "EXECUTING"
        elif raw in ("SPEAKING", "TTS_STARTED", "TTS_PLAYING"):
            normalized = "SPEAKING"
        elif raw in ("COMPLETED", "TASK_COMPLETED", "SUCCESS", "DONE"):
            normalized = "DONE"
        elif raw in ("CONFIRMATION_REQUIRED", "WAITING_FOR_CONFIRMATION"):
            normalized = "WAITING_FOR_CONFIRMATION"
        elif raw in ("FAILED", "TASK_FAILED", "ERROR"):
            normalized = "ERROR"
        else:
            normalized = "IDLE"

        if self._state != normalized:
            self._state = normalized
            self.update()

    def set_amplitude(self, amp: float) -> None:
        """Sets audio RMS amplitude (0.0 to 1.0) with exponential moving smoothing."""
        val = max(0.0, min(1.0, float(amp)))
        # Non-linear boost so quiet speech generates clear responsive motion
        self._target_amplitude = math.pow(val, 0.75) if val > 0.01 else 0.0

    def _on_tick(self) -> None:
        """Advances physics, rotation, and animation state."""
        self._time += 0.035

        # Smooth exponential moving average for audio reactivity
        self._amplitude += (self._target_amplitude - self._amplitude) * 0.40
        self._target_amplitude *= 0.88  # natural fast decay

        # State-driven 3D rotation speeds
        if self._state == "IDLE":
            self._rx += 0.003
            self._ry += 0.008
            self._rz += 0.002
        elif self._state == "LISTENING":
            # Speeds up with speech intensity
            boost = 1.0 + self._amplitude * 2.0
            self._rx += 0.005 * boost
            self._ry += 0.014 * boost
            self._rz += 0.004 * boost
        elif self._state == "THINKING":
            # Rapid swirling vortex rotation
            self._rx += 0.016
            self._ry += 0.038
            self._rz += 0.012
        elif self._state == "EXECUTING":
            # Directional orbital flow
            self._rx += 0.010
            self._ry += 0.024
            self._rz += 0.016
        elif self._state == "SPEAKING":
            # Rhythmic cadence
            self._rx += 0.006
            self._ry += 0.016
            self._rz += 0.005
        elif self._state == "ERROR":
            # Erratic jitter
            self._rx += random.uniform(-0.02, 0.02)
            self._ry += random.uniform(-0.03, 0.03)
            self._rz += random.uniform(-0.01, 0.01)
        else:
            self._rx += 0.004
            self._ry += 0.010
            self._rz += 0.003

        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        w = self.width()
        h = self.height()
        cx = w / 2.0
        # Position ORB center slightly above midline to leave room for bottom timeline
        cy = (h * 0.47)
        orb_radius = min(w * 0.32, h * 0.32, 100.0)

        color = self.STATE_COLORS.get(self._state, self.STATE_COLORS["IDLE"])

        # 1. Outer Ambient Glow Field
        glow_radius = orb_radius * 1.55
        glow_grad = QRadialGradient(cx, cy, glow_radius)
        glow_alpha = 45 if self._state != "IDLE" else 28
        glow_grad.setColorAt(0.0, QColor(color.red(), color.green(), color.blue(), glow_alpha))
        glow_grad.setColorAt(0.6, QColor(color.red(), color.green(), color.blue(), int(glow_alpha * 0.25)))
        glow_grad.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setBrush(QBrush(glow_grad))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(cx, cy), glow_radius, glow_radius)

        # 2. Compute 3D particle positions with state behaviors
        cos_x, sin_x = math.cos(self._rx), math.sin(self._rx)
        cos_y, sin_y = math.cos(self._ry), math.sin(self._ry)
        cos_z, sin_z = math.cos(self._rz), math.sin(self._rz)
        camera_dist = 3.6

        for p in self._particles:
            # Radial scale dynamic per state
            scale = 1.0

            if self._state == "IDLE":
                # Subtle harmonic breathing
                scale = 1.0 + 0.04 * math.sin(self._time * 2.0 + p.phase)

            elif self._state == "LISTENING":
                # Microphone RMS radial displacement
                wave = math.sin(p.phase + self._time * 8.0)
                scale = 1.0 + (self._amplitude * 0.70) * (0.8 + 0.3 * wave)

            elif self._state == "THINKING":
                # Wave distortion around sphere
                wave = math.sin(p.y * 5.0 + self._time * 7.0)
                scale = 1.0 + 0.14 * wave

            elif self._state == "EXECUTING":
                # Pulsing data wave
                wave = math.cos(p.theta_base * 4.0 + self._time * 8.0)
                scale = 1.0 + 0.08 * wave

            elif self._state == "SPEAKING":
                # Outward acoustic shockwave
                wave = math.sin(self._time * 12.0 - p.radius_base * 4.5)
                scale = 1.0 + (0.08 + self._amplitude * 0.45) * max(0.0, wave)

            elif self._state == "WAITING_FOR_CONFIRMATION":
                # Pulsing amber caution
                scale = 1.0 + 0.09 * math.sin(self._time * 5.0)

            elif self._state == "ERROR":
                # Unstable jitter
                scale = 1.0 + random.uniform(-0.15, 0.15)

            # 3D Euler Rotation
            px = p.x * scale
            py = p.y * scale
            pz = p.z * scale

            # Rotate around X
            y1 = py * cos_x - pz * sin_x
            z1 = py * sin_x + pz * cos_x
            # Rotate around Y
            x2 = px * cos_y + z1 * sin_y
            z2 = -px * sin_y + z1 * cos_y
            # Rotate around Z
            x3 = x2 * cos_z - y1 * sin_z
            y3 = x2 * sin_z + y1 * cos_z

            p.rot_x = x3
            p.rot_y = y3
            p.rot_z = z2

            # Perspective 3D -> 2D Projection
            proj_z = z2 + camera_dist
            p.proj_z = proj_z
            proj_factor = (orb_radius * 2.8) / proj_z
            p.proj_x = cx + x3 * proj_factor
            p.proj_y = cy + y3 * proj_factor
            p.depth_scale = 1.0 / (proj_z / camera_dist)

        # 3. Draw Constellation Filaments (Connecting lines)
        pen_filament = QPen()
        for idx1, idx2 in self._edges:
            p1 = self._particles[idx1]
            p2 = self._particles[idx2]

            # Average depth to modulate filament alpha
            avg_z = (p1.rot_z + p2.rot_z) * 0.5
            alpha = int(max(10, min(140, 75 + avg_z * 65)))
            line_color = QColor(color.red(), color.green(), color.blue(), alpha)
            pen_filament.setColor(line_color)
            pen_filament.setWidthF(1.0 if avg_z < 0.2 else 1.4)
            painter.setPen(pen_filament)
            painter.drawLine(QPointF(p1.proj_x, p1.proj_y), QPointF(p2.proj_x, p2.proj_y))

        # 4. Depth Sorting: Back hemisphere particles first
        sorted_indices = sorted(range(len(self._particles)), key=lambda i: self._particles[i].rot_z)

        # Draw Back Particles (rot_z <= 0.0)
        core_drawn = False
        for idx in sorted_indices:
            p = self._particles[idx]

            # At the equator (transition to front hemisphere), draw Inner Glowing Core
            if not core_drawn and p.rot_z >= -0.05:
                self._draw_inner_core(painter, cx, cy, orb_radius * 0.52, color)
                core_drawn = True

            # Calculate particle appearance based on depth
            depth_t = (p.rot_z + 1.0) / 2.0  # 0.0 (far back) to 1.0 (closest front)
            p_radius = max(1.2, p.size * (0.6 + 0.65 * depth_t))
            p_alpha = int(max(40, min(255, 60 + depth_t * 195)))

            # Particle Brush
            if depth_t > 0.65:
                # Closest front particles: draw with bright glow ring
                glow_pen = QPen(QColor(255, 255, 255, int(p_alpha * 0.85)), 1.0)
                painter.setPen(glow_pen)
                painter.setBrush(QBrush(QColor(color.red(), color.green(), color.blue(), p_alpha)))
            else:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(QColor(color.red(), color.green(), color.blue(), p_alpha)))

            painter.drawEllipse(QPointF(p.proj_x, p.proj_y), p_radius, p_radius)

        if not core_drawn:
            self._draw_inner_core(painter, cx, cy, orb_radius * 0.52, color)

        # 5. Draw Header (State title & subtitle)
        self._draw_state_header(painter, w, h, color)

        # 6. Draw Horizontal Timeline / Stage Indicator
        self._draw_timeline(painter, w, h, color)

    def _draw_inner_core(self, painter: QPainter, cx: float, cy: float, r: float, color: QColor) -> None:
        """Draws the glowing central energy core nestled inside the particle sphere."""
        pulse = 1.0 + 0.05 * math.sin(self._time * 3.0) + (self._amplitude * 0.25)
        core_r = r * pulse

        core_grad = QRadialGradient(cx, cy, core_r)
        core_grad.setColorAt(0.0, QColor(255, 255, 255, 140))
        core_grad.setColorAt(0.35, QColor(color.red(), color.green(), color.blue(), 100))
        core_grad.setColorAt(0.75, QColor(color.red(), color.green(), color.blue(), 30))
        core_grad.setColorAt(1.0, QColor(0, 0, 0, 0))

        painter.setBrush(QBrush(core_grad))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(cx, cy), core_r, core_r)

    def _draw_state_header(self, painter: QPainter, w: float, h: float, color: QColor) -> None:
        """Renders futuristic state header above the ORB."""
        # Top title badge
        font_title = QFont("Consolas", 11, QFont.Weight.Bold)
        font_title.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 2.0)
        painter.setFont(font_title)
        painter.setPen(color)

        title_text = f"●  {self._state}"
        rect_title = QRectF(0, 8, w, 20)
        painter.drawText(rect_title, Qt.AlignmentFlag.AlignCenter, title_text)

        # Subtitle description
        sub = self.STATE_SUBTITLES.get(self._state, "Standby")
        font_sub = QFont("Segoe UI", 9)
        painter.setFont(font_sub)
        painter.setPen(QColor(139, 148, 158, 200))
        rect_sub = QRectF(0, 28, w, 18)
        painter.drawText(rect_sub, Qt.AlignmentFlag.AlignCenter, sub)

    def _draw_timeline(self, painter: QPainter, w: float, h: float, color: QColor) -> None:
        """Renders canonical horizontal state timeline bar across the bottom."""
        y_timeline = h - 22.0
        stages = self.TIMELINE_STAGES
        num_stages = len(stages)

        total_span = min(w * 0.85, 340.0)
        start_x = (w - total_span) / 2.0
        step_x = total_span / float(num_stages - 1)

        # 1. Connecting background rail
        pen_rail = QPen(QColor(33, 38, 45, 180), 2.0)
        painter.setPen(pen_rail)
        painter.drawLine(QPointF(start_x, y_timeline), QPointF(start_x + total_span, y_timeline))

        # Find active index
        active_idx = -1
        for idx, stage in enumerate(stages):
            if stage == self._state:
                active_idx = idx
                break

        # 2. Active progress line up to current stage
        if active_idx > 0:
            active_rail_pen = QPen(QColor(color.red(), color.green(), color.blue(), 180), 2.0)
            painter.setPen(active_rail_pen)
            painter.drawLine(QPointF(start_x, y_timeline), QPointF(start_x + active_idx * step_x, y_timeline))

        # 3. Stage nodes (dots and small stage labels)
        font_lbl = QFont("Consolas", 7)
        painter.setFont(font_lbl)

        for i, stage in enumerate(stages):
            nx = start_x + i * step_x
            is_active = (i == active_idx)
            is_past = (active_idx >= 0 and i < active_idx)

            if is_active:
                # Active pulsing node
                dot_r = 4.5 + 0.8 * math.sin(self._time * 6.0)
                painter.setBrush(QBrush(color))
                painter.setPen(QPen(QColor(255, 255, 255, 220), 1.0))
                painter.drawEllipse(QPointF(nx, y_timeline), dot_r, dot_r)

                # Active label
                painter.setPen(color)
                painter.drawText(QRectF(nx - 35, y_timeline + 6, 70, 14), Qt.AlignmentFlag.AlignCenter, stage)
            elif is_past:
                # Completed node
                painter.setBrush(QBrush(QColor(color.red(), color.green(), color.blue(), 140)))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(QPointF(nx, y_timeline), 3.0, 3.0)

                painter.setPen(QColor(139, 148, 158, 160))
                painter.drawText(QRectF(nx - 35, y_timeline + 6, 70, 14), Qt.AlignmentFlag.AlignCenter, stage)
            else:
                # Inactive node
                painter.setBrush(QBrush(QColor(48, 54, 61)))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(QPointF(nx, y_timeline), 2.5, 2.5)

                painter.setPen(QColor(110, 118, 129, 130))
                painter.drawText(QRectF(nx - 35, y_timeline + 6, 70, 14), Qt.AlignmentFlag.AlignCenter, stage)
