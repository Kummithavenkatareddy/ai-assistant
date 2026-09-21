"""
Task Queue Widget for Sam Desktop UI.

Displays currently executing goals and scheduled tasks.
"""

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QListWidget, QListWidgetItem, QLabel, QPushButton
)
from PySide6.QtCore import Qt, Signal


class TaskQueueWidget(QWidget):
    """
    Shows active, queued, and completed tasks with status badges.
    """

    sig_cancel_task = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        title = QLabel("TASK QUEUE")
        title.setStyleSheet("color: #58a6ff; font-weight: bold; font-size: 11px; letter-spacing: 1px;")
        layout.addWidget(title)

        self.list_widget = QListWidget()
        self.list_widget.setStyleSheet(
            "QListWidget { background-color: #090d13; border: 1px solid #21262d; border-radius: 6px; "
            "color: #c9d1d9; font-family: 'Consolas', 'Segoe UI'; font-size: 12px; padding: 4px; }"
            "QListWidget::item { padding: 6px 8px; border-bottom: 1px solid #161b22; }"
        )
        layout.addWidget(self.list_widget, stretch=1)

    def update_task(self, task_id: str, command: str, status: str):
        # Check if item already exists
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item.data(Qt.UserRole) == task_id:
                item.setText(f"[{status.upper()}] {command[:40]}")
                return

        item = QListWidgetItem(f"[{status.upper()}] {command[:40]}")
        item.setData(Qt.UserRole, task_id)
        self.list_widget.addItem(item)
