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
    user_event_received = Signal(dict)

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

            # 0. Dedicated User Event Stream
            if event_type == "USER_EVENT":
                self.user_event_received.emit(payload)
                ev_type = str(payload.get("type", "")).upper()
                content = payload.get("content", "")
                meta = payload.get("metadata", {})
                if ev_type == "USER_MESSAGE":
                    self.activity_logged.emit(ts_str, "YOU", content)
                elif ev_type == "SAM_RESPONSE":
                    self.activity_logged.emit(ts_str, "SAM", content)
                elif ev_type == "TASK_STARTED":
                    self.activity_logged.emit(ts_str, "EXEC", f"▶ Starting: {content}")
                elif ev_type == "TASK_PROGRESS":
                    self.activity_logged.emit(ts_str, "EXEC", f"• {content}")
                elif ev_type == "TASK_COMPLETED":
                    self.activity_logged.emit(ts_str, "EXEC", f"✓ Completed: {content}")
                elif ev_type == "TASK_FAILED":
                    r = meta.get("reason", "")
                    suffix = f" — {r}" if r else ""
                    self.activity_logged.emit(ts_str, "ERROR", f"✗ Failed: {content}{suffix}")
                elif ev_type == "CONFIRMATION_REQUIRED":
                    self.activity_logged.emit(ts_str, "CONFIRM", f"⚠ Confirmation required: {content}")
                return

            # 1. Task lifecycle
            if event_type in ("TASK_QUEUED", "state:TASK_QUEUED"):
                task_dict = payload.get("data", payload)
                self.task_queued.emit(task_dict)
                # Filter out TASK_QUEUED from user activity console

            elif event_type in ("TASK_STARTED", "state:TASK_STARTED", "task_started"):
                task_dict = payload.get("data", payload)
                self.task_started.emit(task_dict)
                cmd = task_dict.get("command") or task_dict.get("task", "")
                if cmd:
                    self.activity_logged.emit(ts_str, "EXEC", f"▶ Starting: {cmd}")

            elif event_type in ("TASK_COMPLETED", "state:TASK_COMPLETED", "task_completed"):
                task_dict = payload.get("data", payload)
                self.task_completed.emit(task_dict)
                cmd = task_dict.get("command") or task_dict.get("task", "")
                if cmd:
                    self.activity_logged.emit(ts_str, "EXEC", f"✓ Completed: {cmd}")

            elif event_type in ("TASK_FAILED", "state:TASK_FAILED"):
                task_dict = payload.get("data", payload)
                self.task_failed.emit(task_dict)
                cmd = task_dict.get("command", "")
                err = task_dict.get("error", "Unknown error")
                if cmd:
                    self.activity_logged.emit(ts_str, "ERROR", f"✗ Failed: {cmd} — {err}")

            elif event_type in ("TASK_CANCELLED", "state:TASK_CANCELLED", "goal_cancelled"):
                task_dict = payload.get("data", payload)
                self.task_cancelled.emit(task_dict)
                cmd = task_dict.get("command", "")
                if cmd:
                    self.activity_logged.emit(ts_str, "EXEC", f"Cancelled: {cmd}")

            # 2. Input acceptance
            elif event_type in ("INPUT_ACCEPTED", "state:INPUT_ACCEPTED"):
                inp = payload.get("data", payload)
                text = inp.get("text", "")
                if text:
                    self.activity_logged.emit(ts_str, "YOU", text)

            # 3. Confirmation requests & resolutions
            elif event_type in ("confirmation_required", "CONFIRMATION_REQUIRED", "state:CONFIRMATION_REQUIRED"):
                conf_dict = payload.get("data", payload)
                self.confirmation_requested.emit(conf_dict)
                prompt = conf_dict.get("prompt", "User confirmation required")
                self.activity_logged.emit(ts_str, "CONFIRM", f"⚠ Confirmation required: {prompt}")

            elif event_type in ("confirmation_resolved", "state:confirmation_resolved"):
                conf_dict = payload.get("data", payload)
                self.confirmation_resolved.emit(conf_dict)

            # 4. Generic State changes (update visualizer/badges, but do NOT flood console)
            elif event_type == "system_state" or event_type.startswith("state:"):
                state = payload.get("state") or (event_type.split(":", 1)[1] if ":" in event_type else "IDLE")
                inner_data = payload.get("data") or payload
                amp = payload.get("amplitude", inner_data.get("amplitude", 0.0))
                if amp:
                    self.audio_rms_updated.emit(float(amp))

                # Route to state_changed signal for visualizer and state badges
                self.state_changed.emit(state, inner_data)

            # 5. Local model readiness (update status indicators silently)
            elif event_type == "fast_local_model_ready":
                st = payload.get("state", "READY")
                self.model_status_updated.emit("FAST", st)

            elif event_type == "local_model_ready":
                st = payload.get("state", "READY")
                self.model_status_updated.emit("HEAVY", st)

            # 6. Assistant textual responses
            elif event_type == "assistant_response":
                content = payload.get("content", "")
                if content:
                    self.activity_logged.emit(ts_str, "SAM", content)

        except Exception as err:
            logger.debug(f"[UIEventBridge] Error handling event '{event_type}': {err}")
