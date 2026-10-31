"""
Confirmation Panel Widget for Sam Desktop UI.

Presents human-in-the-loop approval requests (e.g. WhatsApp sends, external actions).
"""

from typing import Any
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFrame
)
from PySide6.QtCore import Qt, Signal


class ConfirmationPanelWidget(QWidget):
    """
    Floating or docked confirmation card for pending user approvals.
    """

    sig_confirmed = Signal(dict)
    sig_rejected = Signal(dict)
    sig_denied = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setVisible(False)
        self._current_id = None
        self._current_request_data = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        # Card container
        self.card = QFrame()
        self.card.setStyleSheet(
            "QFrame { background-color: #1c2128; border: 1px solid #d29922; border-radius: 8px; padding: 8px; }"
        )
        card_layout = QVBoxLayout(self.card)

        # Title
        self.lbl_title = QLabel("ACTION CONFIRMATION REQUIRED")
        self.lbl_title.setStyleSheet("color: #d29922; font-weight: bold; font-size: 12px; letter-spacing: 1px;")
        card_layout.addWidget(self.lbl_title)

        # Description
        self.lbl_description = QLabel("")
        self.lbl_description.setWordWrap(True)
        self.lbl_description.setStyleSheet("color: #f0f6fc; font-size: 13px;")
        card_layout.addWidget(self.lbl_description)

        # Buttons
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        self.btn_reject = QPushButton("CANCEL")
        self.btn_reject.setStyleSheet(
            "QPushButton { background-color: #21262d; color: #f85149; border: 1px solid #30363d; "
            "border-radius: 6px; padding: 6px 14px; font-weight: bold; }"
            "QPushButton:hover { background-color: #30363d; }"
        )
        self.btn_reject.setCursor(Qt.PointingHandCursor)
        self.btn_reject.clicked.connect(self._on_reject)
        btn_layout.addWidget(self.btn_reject)

        self.btn_confirm = QPushButton("CONFIRM & EXECUTE")
        self.btn_confirm.setStyleSheet(
            "QPushButton { background-color: #238636; color: white; border: none; "
            "border-radius: 6px; padding: 6px 16px; font-weight: bold; }"
            "QPushButton:hover { background-color: #2ea043; }"
        )
        self.btn_confirm.setCursor(Qt.PointingHandCursor)
        self.btn_confirm.clicked.connect(self._on_confirm)
        btn_layout.addWidget(self.btn_confirm)

        card_layout.addLayout(btn_layout)
        layout.addWidget(self.card)

    def show_confirmation(self, confirmation_id: str, prompt: str):
        self._current_id = str(confirmation_id)
        if not self._current_request_data:
            self._current_request_data = {
                "id": str(confirmation_id),
                "confirmation_id": str(confirmation_id),
                "prompt": prompt,
            }
        self.lbl_description.setText(prompt)
        self.setVisible(True)

    def display_request(self, request_data: Any):
        """Bridge method matching window.py signal convention."""
        if isinstance(request_data, dict):
            self._current_request_data = dict(request_data)
            cid = request_data.get("id") or request_data.get("confirmation_id") or "req-1"
            prompt = request_data.get("prompt") or request_data.get("message") or request_data.get("action") or str(request_data)
        else:
            cid = "req-1"
            prompt = str(request_data)
            self._current_request_data = {
                "id": cid,
                "confirmation_id": cid,
                "prompt": prompt,
            }
        self.show_confirmation(str(cid), prompt)

    def clear_request(self, *args, **kwargs):
        """Bridge method matching window.py signal convention."""
        self.hide_confirmation()

    def hide_confirmation(self):
        self.setVisible(False)
        self._current_id = None
        self._current_request_data = None

    def _on_confirm(self):
        if self._current_id or self._current_request_data:
            payload = dict(self._current_request_data or {})
            payload.setdefault("id", self._current_id or "req-1")
            payload.setdefault("confirmation_id", self._current_id or "req-1")
            payload.setdefault("action", "Confirmed")
            try:
                from core.confirmation_manager import get_confirmation_manager
                cm = get_confirmation_manager()
                cm.resolve_explicit("CONFIRMED", reason="UI_CONFIRMED")
            except Exception:
                pass
            self.sig_confirmed.emit(payload)
        self.hide_confirmation()

    def _on_reject(self):
        if self._current_id or self._current_request_data:
            payload = dict(self._current_request_data or {})
            payload.setdefault("id", self._current_id or "req-1")
            payload.setdefault("confirmation_id", self._current_id or "req-1")
            payload.setdefault("action", "Denied")
            try:
                from core.confirmation_manager import get_confirmation_manager
                cm = get_confirmation_manager()
                cm.resolve_explicit("REJECTED", reason="UI_REJECTED")
            except Exception:
                pass
            self.sig_rejected.emit(payload)
            self.sig_denied.emit(payload)
        self.hide_confirmation()
