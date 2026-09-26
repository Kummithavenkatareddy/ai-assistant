import threading
from typing import Callable, Dict, List, Any, Optional
from logs.logger import logger

_bridge_local = threading.local()

class EventBus:
    """Thread-safe central event bus for publishing and subscribing to goal lifecycle events."""
    
    def __init__(self) -> None:
        self._subscribers: Dict[str, List[Callable[[str, Any], None]]] = {}
        self._lock = threading.Lock()

    def subscribe(self, event_type: str, callback: Callable[[str, Any], None]) -> None:
        """Register a callback for a specific event type, or '*' for all events."""
        with self._lock:
            if event_type not in self._subscribers:
                self._subscribers[event_type] = []
            if callback not in self._subscribers[event_type]:
                self._subscribers[event_type].append(callback)
            logger.debug(f"[EventBus] Subscriber registered for event: '{event_type}'")

    def unsubscribe(self, event_type: str, callback: Callable[[str, Any], None]) -> None:
        """Remove a callback for a specific event type."""
        with self._lock:
            if event_type in self._subscribers and callback in self._subscribers[event_type]:
                self._subscribers[event_type].remove(callback)
                logger.debug(f"[EventBus] Subscriber removed from event: '{event_type}'")

    def publish(self, event_type: str, data: Any) -> None:
        """Publish an event to all registered subscribers."""
        logger.debug(f"[EventBus] Publishing event: '{event_type}'")
        with self._lock:
            # Match specific event type subscribers
            callbacks = list(self._subscribers.get(event_type, []))
            # Match wildcard '*' subscribers
            wildcards = list(self._subscribers.get('*', []))
            
        for cb in callbacks + wildcards:
            try:
                cb(event_type, data)
            except Exception as e:
                logger.error(f"[EventBus] Callback error during publish '{event_type}': {e}", exc_info=True)

        # Bridge forward to UIEventBus if not already in bridge dispatch
        if not getattr(_bridge_local, "in_dispatch", False):
            _bridge_local.in_dispatch = True
            try:
                from ui.events.event_bus import get_ui_event_bus
                ui_bus = get_ui_event_bus()
                if ui_bus is not None:
                    ui_bus.publish(event_type, data)
            except Exception as bridge_exc:
                logger.debug(f"[EventBus] Bridge to UIEventBus error: {bridge_exc}")
            finally:
                _bridge_local.in_dispatch = False

_bus: Optional[EventBus] = None
_bus_lock = threading.Lock()

def get_event_bus() -> EventBus:
    """Returns the global EventBus singleton."""
    global _bus
    if _bus is None:
        with _bus_lock:
            if _bus is None:
                _bus = EventBus()
    return _bus
