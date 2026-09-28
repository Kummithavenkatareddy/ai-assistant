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
    sig_audio_rms = Signal(float)
    sig_mic_status = Signal(str)
    sig_activity_log = Signal(str, str, str)  # (level, message, timestamp)
    sig_activity_logged = Signal(str, str)    # (source/tag, message)
    sig_agent_state = Signal(str, dict)       # (role, data)
    sig_task_updated = Signal(str, dict)
    sig_task_queued = Signal(dict)
    sig_task_started = Signal(dict)
    sig_task_completed = Signal(dict)
    sig_task_failed = Signal(dict)
    sig_confirmation_required = Signal(dict)
    sig_confirmation_requested = Signal(dict)
    sig_confirmation_resolved = Signal(dict)
    sig_system_metrics = Signal(dict)
    sig_user_event = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._bus = get_ui_event_bus()
        self._subscribed = False
        self._subscribe_all()

    def _subscribe_all(self):
        if not self._subscribed:
            self._bus.subscribe("*", self._on_bus_event)
            self._subscribed = True

    def cleanup(self):
        """Unsubscribe from event bus to prevent invoking signals on destroyed QObject."""
        if self._subscribed:
            try:
                self._bus.unsubscribe("*", self._on_bus_event)
            except Exception:
                pass
            self._subscribed = False

    def _on_bus_event(self, event_type: str, event_data: dict):
        try:
            # Extract data payload
            data = event_data.data if hasattr(event_data, "data") else (event_data if isinstance(event_data, dict) else {})

            if event_type in (EventType.STATE_CHANGED.value, "SESSION_STATE_CHANGED", "system_state"):
                inner = data.get("data") if isinstance(data.get("data"), dict) else {}
                raw_st = data.get("state", "IDLE")
                state = inner.get("state") if (raw_st in ("SESSION_STATE_CHANGED", "STATE") and "state" in inner) else raw_st
                self.sig_state_changed.emit(state, data)

            elif event_type == EventType.COMMAND_SUBMITTED.value:
                req_id = data.get("request_id", "")
                text = data.get("text", "")
                self.sig_command_submitted.emit(req_id, text)

            elif event_type.startswith("TTS_"):
                self.sig_tts_state.emit(event_type, data)
                if event_type in ("TTS_STARTED", "TTS_PLAYING"):
                    self.sig_state_changed.emit("SPEAKING", data)
                    text = data.get("text", "") or data.get("content", "")
                    if text:
                        self.sig_user_event.emit({
                            "type": "SAM_RESPONSE",
                            "content": text,
                            "metadata": data
                        })

            elif event_type in (EventType.MIC_LEVEL.value, "AUDIO_ACTIVITY"):
                rms = float(data.get("rms", data.get("level", 0.0)))
                self.sig_mic_level.emit(rms)
                self.sig_audio_rms.emit(rms)
                status = data.get("status")
                if status:
                    self.sig_mic_status.emit(status)

            elif event_type in (
                EventType.TASK_QUEUED.value, 
                EventType.TASK_STARTED.value, 
                EventType.TASK_COMPLETED.value, 
                EventType.TASK_FAILED.value,
                EventType.TASK_CANCELLED.value
            ):
                self.sig_task_updated.emit(event_type, data)
                if event_type == EventType.TASK_QUEUED.value:
                    self.sig_task_queued.emit(data)
                elif event_type == EventType.TASK_STARTED.value:
                    self.sig_task_started.emit(data)
                elif event_type == EventType.TASK_COMPLETED.value:
                    self.sig_task_completed.emit(data)
                elif event_type in (EventType.TASK_FAILED.value, EventType.TASK_CANCELLED.value):
                    self.sig_task_failed.emit(data)

            elif event_type.startswith("state:TASK_"):
                unprefixed = event_type.replace("state:", "")
                task_data = data.get("data", data)
                self.sig_task_updated.emit(unprefixed, task_data)
                if "QUEUED" in unprefixed:
                    self.sig_task_queued.emit(task_data)
                elif "RUNNING" in unprefixed or "STARTED" in unprefixed:
                    self.sig_task_started.emit(task_data)
                elif "COMPLETED" in unprefixed:
                    self.sig_task_completed.emit(task_data)
                elif "FAILED" in unprefixed or "CANCELLED" in unprefixed:
                    self.sig_task_failed.emit(task_data)

            elif event_type.startswith("goal_"):
                status_map = {
                    "goal_created": EventType.TASK_QUEUED.value,
                    "goal_planning": EventType.TASK_PLANNING.value,
                    "goal_running": EventType.TASK_EXECUTING.value,
                    "goal_paused": EventType.TASK_WAITING.value,
                    "goal_waiting_user_input": EventType.TASK_WAITING.value,
                    "goal_failed": EventType.TASK_FAILED.value,
                    "goal_completed": EventType.TASK_COMPLETED.value,
                    "goal_cancelled": EventType.TASK_CANCELLED.value,
                }
                if event_type in status_map:
                    mapped_type = status_map[event_type]
                    task_data = {
                        "task_id": data.get("goal_id", ""),
                        "command": data.get("goal_text", ""),
                        "status": mapped_type,
                        "required_resources": data.get("required_resources", []),
                    }
                    self.sig_task_updated.emit(mapped_type, task_data)
                    if event_type == "goal_created":
                        self.sig_task_queued.emit(task_data)
                    elif event_type in ("goal_planning", "goal_running"):
                        self.sig_task_started.emit(task_data)
                    elif event_type == "goal_completed":
                        self.sig_task_completed.emit(task_data)
                    elif event_type in ("goal_failed", "goal_cancelled"):
                        self.sig_task_failed.emit(task_data)

            elif event_type in ("task_started", "task_completed"):
                mapped_type = EventType.TASK_STARTED.value if event_type == "task_started" else EventType.TASK_COMPLETED.value
                self.sig_task_updated.emit(mapped_type, data)
                if event_type == "task_started":
                    self.sig_task_started.emit(data)
                else:
                    self.sig_task_completed.emit(data)

            elif event_type in (EventType.CONFIRMATION_REQUIRED.value, "confirmation_required"):
                self.sig_confirmation_required.emit(data)
                self.sig_confirmation_requested.emit(data)

            elif event_type in ("confirmation_resolved", "confirmation_clear"):
                self.sig_confirmation_resolved.emit(data)

            elif event_type == EventType.SYSTEM_STATUS_CHANGED.value:
                self.sig_system_metrics.emit(data)

            elif event_type == "USER_EVENT":
                self.sig_user_event.emit(data)

            elif event_type in ("assistant_response", "SAM_RESPONSE"):
                content = data.get("content", "") or data.get("text", "")
                if content:
                    self.sig_user_event.emit({
                        "type": "SAM_RESPONSE",
                        "content": content,
                        "metadata": data
                    })
                    self.sig_activity_logged.emit("SAM", content)

            elif event_type in ("VOICE_TRANSCRIPT", "STT_COMPLETED", "user_transcript"):
                transcript = data.get("text", "") or data.get("transcript", "") or data.get("normalized_text", "")
                if transcript:
                    self.sig_user_event.emit({
                        "type": "USER_MESSAGE",
                        "content": transcript,
                        "metadata": data
                    })
                    self.sig_activity_logged.emit("USER", transcript)

            elif event_type == "USER_MESSAGE":
                content = data.get("content", "") or data.get("text", "")
                if content:
                    self.sig_user_event.emit({
                        "type": "USER_MESSAGE",
                        "content": content,
                        "metadata": data
                    })
                    self.sig_activity_logged.emit("USER", content)

            elif event_type in (EventType.AGENT_STATE.value, "AGENT_STATE", "state:AGENT_STATE"):
                payload = data.get("data", data) if isinstance(data, dict) and "data" in data and isinstance(data.get("data"), dict) else data
                role = str(payload.get("role", "COORDINATOR")).upper()
                self.sig_agent_state.emit(role, payload)

        except RuntimeError:
            # Underlying C++ QObject deleted upon window closure
            pass
