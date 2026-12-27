"""EventBus Visualization Backend (Phase V3-C).

Publishes sanitized, read-only `VISUALIZATION_UPDATE` and `VISUALIZATION_CLEAR`
events onto SAM's canonical `events.bus.get_event_bus()`, which `server/ws.py`
already fans out to authenticated UI clients (floating dock / React dashboard).

Strict guarantees:
- Passive consumer ONLY: zero execution authority, zero DOM mutation, zero OS clicks.
- Never publishes speculative/planned coordinates (`status == 'planned'`).
- Fails softly if EventBus is unavailable or shut down.
"""

from __future__ import annotations

from typing import Optional

from contracts.visualization import (
    ExecutionVisualizationEvent,
    IVisualizationBackend,
    VisualizationPreferences,
)


class EventBusVisualizationBackend(IVisualizationBackend):
    """Bridges `ExecutionVisualizationController` → canonical `EventBus` → authenticated WS UI."""

    def __init__(self, event_bus: Optional[object] = None) -> None:
        self._explicit_bus = event_bus
        self._prefs = VisualizationPreferences()
        self._published_updates = 0
        self._published_clears = 0

    def _get_bus(self):
        if self._explicit_bus is not None:
            return self._explicit_bus
        try:
            from events.bus import get_event_bus  # noqa: PLC0415
            return get_event_bus()
        except Exception:
            return None

    def emit(self, event: ExecutionVisualizationEvent, prefs: VisualizationPreferences) -> None:
        self._prefs = prefs
        if prefs.performance_mode:
            return
        bus = self._get_bus()
        if bus is None:
            return
        payload = event.to_dict()
        # Defense-in-depth: never expose planned coordinates on the wire
        if str(payload.get("status") or "").lower() == "planned":
            payload["bounds"] = None
            payload["is_coordinate_backed"] = False
        payload["preferences"] = prefs.to_dict()
        try:
            bus.publish("VISUALIZATION_UPDATE", payload)
            self._published_updates += 1
        except Exception:
            pass

    def clear(self, task_id: Optional[str] = None, reason: str = "") -> None:
        bus = self._get_bus()
        if bus is None:
            return
        try:
            bus.publish(
                "VISUALIZATION_CLEAR",
                {"task_id": str(task_id or ""), "reason": str(reason or "cleared")},
            )
            self._published_clears += 1
        except Exception:
            pass

    def update_preferences(self, prefs: VisualizationPreferences) -> None:
        self._prefs = prefs

    def shutdown(self) -> None:
        self.clear(reason="shutdown")


__all__ = ["EventBusVisualizationBackend"]
