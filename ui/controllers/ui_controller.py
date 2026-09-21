"""
UI Controller bridging EventBus background events to PySide6 Qt Signals.

Guarantees that all UI updates are marshalled safely onto the Qt GUI thread.
"""

from PySide6.QtCore import QObject, Signal
from ui.events.event_bus import get_ui_event_bus
from ui.events.events import EventType


class UIController(QObject):
    """
    Qt Signal Bridge connecting the UI EventBus to PySide6 widgets.
    """

    sig_state_changed = Signal(str, dict)
    sig_command_submitted = Signal(str, str)
    sig_tts_state = Signal(str, dict)
    sig_mic_level = Signal(float)
    sig_activity_log = Signal(str, str, str)  # (level, message, timestamp)
    sig_task_updated = Signal(str, dict)
    sig_confirmation_required = Signal(dict)
    sig_system_metrics = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._bus = get_ui_event_bus()
        self._subscribe_all()

    def _subscribe_all(self):
        self._bus.subscribe("*", self._on_bus_event)

    def _on_bus_event(self, event_type: str, event_data: dict):
        # Extract data payload
        data = event_data.data if hasattr(event_data, "data") else (event_data if isinstance(event_data, dict) else {})

        if event_type in (EventType.STATE_CHANGED.value, "system_state"):
            state = data.get("state", "IDLE")
            self.sig_state_changed.emit(state, data)

        elif event_type == EventType.COMMAND_SUBMITTED.value:
            req_id = data.get("request_id", "")
            text = data.get("text", "")
            self.sig_command_submitted.emit(req_id, text)

        elif event_type.startswith("TTS_"):
            self.sig_tts_state.emit(event_type, data)

        elif event_type == EventType.MIC_LEVEL.value:
            rms = float(data.get("rms", 0.0))
            self.sig_mic_level.emit(rms)

        elif event_type in (EventType.TASK_QUEUED.value, EventType.TASK_STARTED.value, EventType.TASK_COMPLETED.value, EventType.TASK_FAILED.value):
            self.sig_task_updated.emit(event_type, data)

        elif event_type == EventType.CONFIRMATION_REQUIRED.value:
            self.sig_confirmation_required.emit(data)

        elif event_type == EventType.SYSTEM_STATUS_CHANGED.value:
            self.sig_system_metrics.emit(data)
