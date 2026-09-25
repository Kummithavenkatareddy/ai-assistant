"""
Activity Log Console Widget for Sam Desktop UI.

Terminal-like display showing execution trace, assistant thoughts, and system actions.
"""

from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QTextEdit, QLabel, QPushButton
from PySide6.QtCore import Qt


class ActivityLogWidget(QWidget):
    """
    Console log pane showing system actions, task progress, and speech transcripts.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        # Header bar
        header = QHBoxLayout()
        title = QLabel("ACTIVITY CONSOLE")
        title.setStyleSheet("color: #58a6ff; font-weight: bold; font-size: 11px; letter-spacing: 1px;")
        header.addWidget(title)
        header.addStretch()

        btn_clear = QPushButton("CLEAR")
        btn_clear.setStyleSheet("background: transparent; color: #8b949e; border: none; font-size: 11px; cursor: pointer;")
        btn_clear.clicked.connect(self.clear_logs)
        header.addWidget(btn_clear)
        layout.addLayout(header)

        # Text Console
        self.console = QTextEdit()
        self.console.setReadOnly(True)
        self.console.setStyleSheet(
            "QTextEdit { background-color: #090d13; color: #c9d1d9; border: 1px solid #21262d; "
            "border-radius: 6px; font-family: 'Consolas', 'Courier New'; font-size: 12px; line-height: 1.4; padding: 6px; }"
        )
        layout.addWidget(self.console, stretch=1)
        self._last_user_msg = ""
        self._last_user_msg_t = 0.0
        self._last_sam_msg = ""
        self._last_sam_msg_t = 0.0

    def append_user_message(self, text: str) -> None:
        """Renders user message in the activity log with deduplication."""
        import time
        now = time.time()
        clean = text.strip() if text else ""
        if not clean:
            return
        if clean == self._last_user_msg and (now - self._last_user_msg_t) < 1.0:
            return
        self._last_user_msg = clean
        self._last_user_msg_t = now
        html = f"<div style='margin: 3px 0;'><span style='color: #58a6ff; font-weight: bold;'>YOU:</span> <span style='color: #f0f6fc;'>{clean}</span></div>"
        self.console.append(html)
        self._scroll_to_bottom()

    def append_sam_response(self, text: str) -> None:
        """Renders Sam's response in the activity log with deduplication."""
        import time
        now = time.time()
        clean = text.strip() if text else ""
        if not clean:
            return
        if clean == self._last_sam_msg and (now - self._last_sam_msg_t) < 1.0:
            return
        self._last_sam_msg = clean
        self._last_sam_msg_t = now
        html = f"<div style='margin: 3px 0;'><span style='color: #bc8cff; font-weight: bold;'>SAM:</span> <span style='color: #e6edf3;'>{clean}</span></div>"
        self.console.append(html)
        self._scroll_to_bottom()

    def append_task_started(self, task: str) -> None:
        """Renders task start milestone."""
        html = f"<div style='margin: 2px 0; color: #79c0ff;'>▶ Starting: {task}</div>"
        self.console.append(html)
        self._scroll_to_bottom()

    def append_task_progress(self, detail: str) -> None:
        """Renders task progress detail."""
        html = f"<div style='margin: 1px 0 1px 12px; color: #8b949e;'>• {detail}</div>"
        self.console.append(html)
        self._scroll_to_bottom()

    def append_task_completed(self, task: str) -> None:
        """Renders task completion milestone."""
        html = f"<div style='margin: 2px 0; color: #56d364;'>✓ Completed: {task}</div>"
        self.console.append(html)
        self._scroll_to_bottom()

    def append_task_failed(self, task: str, reason: str = "") -> None:
        """Renders task failure milestone."""
        suffix = f" — {reason}" if reason else ""
        html = f"<div style='margin: 2px 0; color: #f85149;'>✗ Failed: {task}{suffix}</div>"
        self.console.append(html)
        self._scroll_to_bottom()

    def append_confirmation_required(self, prompt: str) -> None:
        """Renders confirmation prompt banner."""
        html = (
            f"<div style='margin: 4px 0; padding: 4px 8px; background: #2d1d05; "
            f"border-left: 3px solid #d29922; color: #e3b341; font-weight: 500;'>"
            f"⚠ Confirmation required: {prompt}</div>"
        )
        self.console.append(html)
        self._scroll_to_bottom()

    def handle_user_event(self, event_data: dict) -> None:
        """Routes a structured USER_EVENT dictionary to the appropriate widget renderer."""
        ev_type = str(event_data.get("type", "")).upper().strip()
        content = event_data.get("content", "")
        meta = event_data.get("metadata", {})

        if ev_type == "USER_MESSAGE":
            self.append_user_message(content)
        elif ev_type == "SAM_RESPONSE":
            self.append_sam_response(content)
        elif ev_type == "TASK_STARTED":
            self.append_task_started(content)
        elif ev_type == "TASK_PROGRESS":
            self.append_task_progress(content)
        elif ev_type == "TASK_COMPLETED":
            self.append_task_completed(content)
        elif ev_type == "TASK_FAILED":
            self.append_task_failed(content, reason=meta.get("reason", ""))
        elif ev_type == "CONFIRMATION_REQUIRED":
            self.append_confirmation_required(content)

    def append_log(self, text: str, level: str = "INFO"):
        """
        Backward-compatible log appender with strict low-level diagnostic filtering.
        Handles both append_log(msg, level) and append_log(tag, msg).
        """
        # If caller passed (tag, text) like ("USER", "hello") or ("SAM", "hi")
        KNOWN_TAGS = {"USER", "SAM", "TASK", "INPUT", "VOICE", "ERROR", "SUCCESS", "INFO", "WARNING", "WARN"}
        if text.upper().strip() in KNOWN_TAGS and level.upper().strip() not in KNOWN_TAGS:
            text, level = level, text

        lvl_upper = level.upper().strip()

        # Filter out noisy internal developer diagnostics completely
        if lvl_upper in ("STATE", "TTS", "AUDIO", "VAD", "LATENCY", "EVENT", "MODEL", "DEBUG", "TRACE"):
            return

        if lvl_upper in ("USER", "INPUT"):
            clean_txt = text[5:] if text.startswith("User:") else text
            self.append_user_message(clean_txt.strip())
            return
        elif lvl_upper in ("SAM", "VOICE"):
            clean_txt = text[4:] if text.startswith("Sam:") else text
            self.append_sam_response(clean_txt.strip())
            return
        elif lvl_upper == "TASK":
            self.append_task_progress(text.strip())
            return
        elif lvl_upper == "ERROR":
            self.append_task_failed(text)
            return
        elif lvl_upper == "SUCCESS":
            self.append_task_completed(text)
            return

        # General info fallback for high-level messages
        color_map = {
            "INFO": "#8b949e",
            "TASK": "#ffb86c",
        }
        color = color_map.get(lvl_upper, "#c9d1d9")
        formatted = f"<span style='color: {color};'>[{lvl_upper}]</span> {text}"
        self.console.append(formatted)
        self._scroll_to_bottom()

    def _scroll_to_bottom(self) -> None:
        self.console.verticalScrollBar().setValue(self.console.verticalScrollBar().maximum())

    def clear_logs(self):
        self.console.clear()

