"""
Core UI-neutral system event dispatcher and state tracking for Sam.

Provides thread-safe system state management, VAD metrics, and event dispatching
via the central EventBus without WebSocket-specific coupling or logging noise.
"""

import time
import threading
from typing import Optional, Dict, Any
from logs.logger import logger
from core.request_context import get_request_id
from core.event_bus import get_event_bus

# Current global system state
_current_system_state: str = "IDLE"
_state_lock = threading.Lock()

# Dynamic metrics for health reporting
audio_frames_received: int = 0
_frames_lock = threading.Lock()
vad_active: bool = False


def get_system_state() -> str:
    """Returns the current system state."""
    global _current_system_state
    with _state_lock:
        return _current_system_state


def increment_audio_frames() -> None:
    """Increments the count of received audio frames in a thread-safe manner."""
    global audio_frames_received
    with _frames_lock:
        audio_frames_received += 1


def set_vad_active(active: bool) -> None:
    """Sets whether Voice Activity Detection is actively processing."""
    global vad_active
    with _frames_lock:
        vad_active = active


def get_vad_active() -> bool:
    """Returns whether VAD is currently active."""
    with _frames_lock:
        return vad_active


def emit_event(state: str, data: Optional[Dict[str, Any]] = None) -> None:
    """
    Standardized State Event Emitter.
    Dispatches state changes to the EventBus and logs clean transitions.
    """
    global _current_system_state
    data = data or {}

    # High-frequency telemetry events do not alter conversational system state
    if state in ("AUDIO_LEVEL", "MIC_LEVEL", "HEARTBEAT"):
        direct_payload = {
            "event": state,
            "state": get_system_state(),
            "data": data,
            "timestamp": time.time(),
            "request_id": get_request_id(),
        }
        for k, v in data.items():
            if k not in direct_payload:
                direct_payload[k] = v
        get_event_bus().publish(state, direct_payload)
        return

    with _state_lock:
        is_transition = (_current_system_state != state)
        prev_state = _current_system_state
        _current_system_state = state

    payload = {
        "event": "STATE",
        "state": state,
        "previous_state": prev_state,
        "amplitude": data.get("amplitude", 0.0),
        "action": data.get("action", ""),
        "command": data.get("text") or data.get("command", ""),
        "data": data,
        "timestamp": int(time.time()),
        "request_id": get_request_id(),
    }

    if is_transition:
        logger.info(f"[STATE] STATE_CHANGE → {state} | data={data}")
        if state == "IDLE":
            logger.info("[Timing] Returning to IDLE")
    else:
        logger.debug(f"[STATE] STATE_CHANGE (update) → {state} | data={data}")

    # Publish to central EventBus
    get_event_bus().publish(f"state:{state}", payload)
    get_event_bus().publish("system_state", payload)
    get_event_bus().publish(state, payload)


def emit_chain_event(event_type: str, data: Optional[Dict[str, Any]] = None) -> None:
    """
    Emits structured workflow events (e.g. WORKFLOW_STARTED, CHAIN_STEP, WORKFLOW_COMPLETE, ERROR).
    """
    data = data or {}
    current_state = get_system_state()

    payload = {
        "event": event_type,
        "state": current_state,
        "data": data,
        "timestamp": int(time.time()),
        "request_id": get_request_id(),
    }

    logger.info(f"[EVENT] {event_type} | state={current_state} | data={data}")
    get_event_bus().publish(f"workflow:{event_type}", payload)
    get_event_bus().publish("workflow_event", payload)
