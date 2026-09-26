"""
Central Thread-Safe Event Bus for Sam UI & Voice Runtime.

Decouples UI widgets, voice runtimes, and background tasks.
All payloads must be pure data objects.
"""

import threading
from typing import Callable, Dict, List, Any, Optional
from logs.logger import logger
from ui.events.events import EventType, UIEvent


class UIEventBus:
    """Thread-safe central event bus for the desktop UI and voice runtime."""

    def __init__(self) -> None:
        self._subscribers: Dict[str, List[Callable[[str, Any], None]]] = {}
        self._lock = threading.Lock()

    def subscribe(self, event_type: str, callback: Callable[[str, Any], None]) -> None:
        """Register a callback for an event type (or '*' for all events)."""
        with self._lock:
            if event_type not in self._subscribers:
                self._subscribers[event_type] = []
            if callback not in self._subscribers[event_type]:
                self._subscribers[event_type].append(callback)

    def unsubscribe(self, event_type: str, callback: Callable[[str, Any], None]) -> None:
        """Remove a callback for a specific event type."""
        with self._lock:
            if event_type in self._subscribers and callback in self._subscribers[event_type]:
                self._subscribers[event_type].remove(callback)

    def publish(self, event_type: str, data: Any = None) -> None:
        """Publish an event to all registered subscribers."""
        if data is None:
            data = {}

        # Wrap in UIEvent if dict
        if isinstance(data, dict) and not isinstance(data, UIEvent):
            event_obj = UIEvent(event_type=event_type, data=data)
        else:
            event_obj = data

        with self._lock:
            callbacks = list(self._subscribers.get(event_type, []))
            wildcards = list(self._subscribers.get("*", []))

        for cb in callbacks + wildcards:
            try:
                cb(event_type, event_obj)
            except Exception as e:
                logger.error(f"[UIEventBus] Error dispatching '{event_type}': {e}", exc_info=True)

        # Bridge forward to core EventBus if not already in bridge dispatch
        try:
            from core.event_bus import _bridge_local, get_event_bus
            if not getattr(_bridge_local, "in_dispatch", False):
                _bridge_local.in_dispatch = True
                try:
                    c_bus = get_event_bus()
                    if c_bus is not None:
                        raw_data = data.data if hasattr(data, "data") else data
                        c_bus.publish(event_type, raw_data)
                except Exception as bridge_exc:
                    logger.debug(f"[UIEventBus] Bridge to core EventBus error: {bridge_exc}")
                finally:
                    _bridge_local.in_dispatch = False
        except Exception:
            pass


_global_ui_bus: Optional[UIEventBus] = None
_bus_init_lock = threading.Lock()


def get_ui_event_bus() -> UIEventBus:
    """Returns singleton UIEventBus instance."""
    global _global_ui_bus
    if _global_ui_bus is None:
        with _bus_init_lock:
            if _global_ui_bus is None:
                _global_ui_bus = UIEventBus()
    return _global_ui_bus
