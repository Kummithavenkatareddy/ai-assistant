"""
System Monitor Widget for Sam Desktop UI.

Monitors CPU, RAM, Battery, and host metrics.
"""

from PySide6.QtWidgets import QWidget, QHBoxLayout, QVBoxLayout, QLabel, QProgressBar
from PySide6.QtCore import Qt, QTimer
import psutil


class SystemMonitorWidget(QWidget):
    """
    Renders CPU, RAM, and Battery indicators.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(16)

        # CPU
        self.lbl_cpu = QLabel("CPU: 0%")
        self.lbl_cpu.setStyleSheet("color: #7ee787; font-family: 'Consolas'; font-size: 11px;")
        layout.addWidget(self.lbl_cpu)

        # RAM
        self.lbl_ram = QLabel("RAM: 0%")
        self.lbl_ram.setStyleSheet("color: #58a6ff; font-family: 'Consolas'; font-size: 11px;")
        layout.addWidget(self.lbl_ram)

        # Battery
        self.lbl_bat = QLabel("BAT: --")
        self.lbl_bat.setStyleSheet("color: #ffa657; font-family: 'Consolas'; font-size: 11px;")
        layout.addWidget(self.lbl_bat)

        # Refresh Timer (every 2.5s)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh_metrics)
        self._timer.start(2500)
        self._refresh_metrics()

    def _refresh_metrics(self):
        try:
            cpu = psutil.cpu_percent()
            ram = psutil.virtual_memory().percent
            bat = psutil.sensors_battery()
            bat_str = f"{int(bat.percent)}%" if bat else "AC"

            self.lbl_cpu.setText(f"CPU: {cpu:.0f}%")
            self.lbl_ram.setText(f"RAM: {ram:.0f}%")
            self.lbl_bat.setText(f"BAT: {bat_str}")
        except Exception:
            pass
