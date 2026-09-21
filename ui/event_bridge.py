"""
UI Event Bridge for Sam Desktop Control Center.

Thread-safe adapter bridging core Sam EventBus dispatches and system lifecycle events
directly into Qt Signals for safe consumption by GUI widgets on the Qt main thread.
"""

import time
from typing import Any, Dict, Optional
from PySide6.QtCore import QObject, Signal
from logs.logger import logger
from core.event_bus import get_event_bus


class UIEventBridge(QObject):
    """
    Subscribes to central EventBus and relays messages via Qt Signals.
    """

    # High-level state transitions (IDLE, LISTENING, THINKING, SPEAKING, EXECUTING, etc.)
    state_changed = Signal(str, dict)

    # Task lifecycle signals
    task_queued = Signal(dict)
    task_started = Signal(dict)
    task_completed = Signal(dict)
    task_failed = Signal(dict)
    task_cancelled = Signal(dict)

    # Structured activity console log: (timestamp_str, tag, message)
    activity_logged = Signal(str, str, str)

    # User confirmation dialogues
    confirmation_requested = Signal(dict)
    confirmation_resolved = Signal(dict)

    # Real-time audio waveform / RMS level
    audio_rms_updated = Signal(float)

    # Model readiness updates (e.g. ("FAST", "READY"), ("HEAVY", "LOADING"))
    model_status_updated = Signal(str, str)

    # Periodic system health / resource telemetry
    system_status_updated = Signal(dict)

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._subscribed = False
        self._connect_to_event_bus()

    def _connect_to_event_bus(self) -> None:
        """Subscribes bridge listener to the global EventBus."""
        try:
            bus = get_event_bus()
            bus.subscribe("*", self._on_bus_event)
            self._subscribed = True
            logger.info("[UIEventBridge] Connected to central EventBus successfully.")
        except Exception as exc:
            logger.error(f"[UIEventBridge] Failed to connect to EventBus: {exc}")

    def disconnect(self) -> None:
        """Unsubscribes from the EventBus to prevent deleted C++ signal emission."""
        if self._subscribed:
            try:
                bus = get_event_bus()
                bus.unsubscribe("*", self._on_bus_event)
                self._subscribed = False
            except Exception:
                pass

    def log_activity(self, tag: str, message: str) -> None:
        """Helper to post an activity entry directly to the UI console."""
        ts_str = time.strftime("%H:%M:%S")
        self.activity_logged.emit(ts_str, tag.upper().strip(), message.strip())

    def _on_bus_event(self, event_type: str, data: Any) -> None:
        """Handles wildcard event dispatch from EventBus on worker threads."""
        try:
            payload = data if isinstance(data, dict) else {"raw": data}
            ts_str = time.strftime("%H:%M:%S")

            # 1. Task lifecycle
            if event_type in ("TASK_QUEUED", "state:TASK_QUEUED"):
                task_dict = payload.get("data", payload)
                self.task_queued.emit(task_dict)
                cmd = task_dict.get("command", "")
                self.activity_logged.emit(ts_str, "TASK", f"Queued: \"{cmd}\"")

            elif event_type in ("TASK_STARTED", "state:TASK_STARTED", "task_started"):
                task_dict = payload.get("data", payload)
                self.task_started.emit(task_dict)
                cmd = task_dict.get("command") or task_dict.get("task", "")
                self.activity_logged.emit(ts_str, "TASK", f"Executing: \"{cmd}\"")

            elif event_type in ("TASK_COMPLETED", "state:TASK_COMPLETED", "task_completed"):
                task_dict = payload.get("data", payload)
                self.task_completed.emit(task_dict)
                cmd = task_dict.get("command") or task_dict.get("task", "")
                self.activity_logged.emit(ts_str, "TASK", f"Completed: \"{cmd}\"")

            elif event_type in ("TASK_FAILED", "state:TASK_FAILED"):
                task_dict = payload.get("data", payload)
                self.task_failed.emit(task_dict)
                cmd = task_dict.get("command", "")
                err = task_dict.get("error", "Unknown error")
                self.activity_logged.emit(ts_str, "ERROR", f"Failed: \"{cmd}\" — {err}")

            elif event_type in ("TASK_CANCELLED", "state:TASK_CANCELLED", "goal_cancelled"):
                task_dict = payload.get("data", payload)
                self.task_cancelled.emit(task_dict)
                cmd = task_dict.get("command", "")
                self.activity_logged.emit(ts_str, "TASK", f"Cancelled: \"{cmd}\"")

            # 2. Input acceptance
            elif event_type in ("INPUT_ACCEPTED", "state:INPUT_ACCEPTED"):
                inp = payload.get("data", payload)
                src = inp.get("source", "TEXT")
                text = inp.get("text", "")
                self.activity_logged.emit(ts_str, "INPUT", f"[{src}] \"{text}\"")

            # 3. Confirmation requests & resolutions
            elif event_type in ("confirmation_required", "CONFIRMATION_REQUIRED", "state:CONFIRMATION_REQUIRED"):
                conf_dict = payload.get("data", payload)
                self.confirmation_requested.emit(conf_dict)
                prompt = conf_dict.get("prompt", "User confirmation required")
                self.activity_logged.emit(ts_str, "ACTION", f"Confirmation required: {prompt}")

            elif event_type in ("confirmation_resolved", "state:confirmation_resolved"):
                conf_dict = payload.get("data", payload)
                self.confirmation_resolved.emit(conf_dict)
                outcome = conf_dict.get("outcome", "RESOLVED")
                self.activity_logged.emit(ts_str, "ACTION", f"Confirmation resolved: {outcome}")

            # 4. Generic State changes
            elif event_type == "system_state" or event_type.startswith("state:"):
                state = payload.get("state") or (event_type.split(":", 1)[1] if ":" in event_type else "IDLE")
                inner_data = payload.get("data") or payload
                amp = payload.get("amplitude", inner_data.get("amplitude", 0.0))
                if amp:
                    self.audio_rms_updated.emit(float(amp))

                # Route to state_changed signal
                self.state_changed.emit(state, inner_data)

                # Log important state changes to activity log
                if state in ("LISTENING", "SPEAKING", "EXECUTING", "ERROR", "WAITING_FOR_CONFIRMATION"):
                    action_desc = inner_data.get("action") or inner_data.get("command") or state
                    self.activity_logged.emit(ts_str, "STATE", f"State transition → {state} ({action_desc})")

            # 5. Local model readiness
            elif event_type == "fast_local_model_ready":
                st = payload.get("state", "READY")
                self.model_status_updated.emit("FAST", st)
                self.activity_logged.emit(ts_str, "MODEL", f"Fast model (Qwen3-1.7B): {st}")

            elif event_type == "local_model_ready":
                st = payload.get("state", "READY")
                self.model_status_updated.emit("HEAVY", st)
                self.activity_logged.emit(ts_str, "MODEL", f"Heavy model (Qwen2.5-VL): {st}")

            # 6. Assistant textual responses
            elif event_type == "assistant_response":
                content = payload.get("content", "")
                self.activity_logged.emit(ts_str, "VOICE", f"Sam: \"{content}\"")

        except Exception as err:
            logger.debug(f"[UIEventBridge] Error handling event '{event_type}': {err}")
