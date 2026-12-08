"""Canonical UI-neutral Runtime Event Dispatcher & Independent State Dimensions.

Relocated from ``core/events.py`` during Phase 9R-C6.
Preserves system state, VAD metrics, and EventBus emission while maintaining explicit
separation between transient voice/conversation state and durable task execution state.
"""

from __future__ import annotations

import contextlib
import contextvars
import logging
import threading
import time
from typing import Any, Callable, Dict, Iterator, Optional

from contracts.events import extract_event_payload
from events.bus import EventBus, get_event_bus

logger = logging.getLogger("sam")


class RuntimeState:
    """Isolated container for UI/voice transient state and independent dimensions."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.system_state: str = "IDLE"
        self.audio_frames_received: int = 0
        self.vad_active: bool = False
        self.dimensions: Dict[str, Any] = {
            "voice_input_state": "IDLE",
            "speech_playback_state": "IDLE",
            "conversation_state": "IDLE",
            "pending_clarification": False,
        }

    def reset(self) -> None:
        with self._lock:
            self.system_state = "IDLE"
            self.audio_frames_received = 0
            self.vad_active = False
            self.dimensions.update({
                "voice_input_state": "IDLE",
                "speech_playback_state": "IDLE",
                "conversation_state": "IDLE",
                "pending_clarification": False,
            })


_SCOPED_RUNTIME_STATE: contextvars.ContextVar[Optional[RuntimeState]] = contextvars.ContextVar(
    "sam_scoped_runtime_state",
    default=None,
)


@contextlib.contextmanager
def runtime_state_scope(state_obj: Optional[RuntimeState]) -> Iterator[None]:
    """Bind a runtime-scoped RuntimeState via ContextVar without mutating process globals."""
    token = _SCOPED_RUNTIME_STATE.set(state_obj)
    try:
        yield
    finally:
        _SCOPED_RUNTIME_STATE.reset(token)

_request_id_resolver: Optional[Callable[[], Optional[str]]] = None
_SCOPED_REQUEST_ID_RESOLVER: contextvars.ContextVar[Optional[Callable[[], Optional[str]]]] = contextvars.ContextVar(
    "sam_scoped_request_id_resolver",
    default=None,
)


def register_request_id_resolver(resolver: Optional[Callable[[], Optional[str]]]) -> None:
    """Register optional thread/request correlation ID provider without importing core/."""
    global _request_id_resolver
    _request_id_resolver = resolver


@contextlib.contextmanager
def request_id_resolver_scope(resolver: Optional[Callable[[], Optional[str]]]) -> Iterator[None]:
    """Bind a runtime-scoped request ID resolver via ContextVar."""
    token = _SCOPED_REQUEST_ID_RESOLVER.set(resolver)
    try:
        yield
    finally:
        _SCOPED_REQUEST_ID_RESOLVER.reset(token)


def _resolve_request_id() -> Optional[str]:
    resolver = _SCOPED_REQUEST_ID_RESOLVER.get() or _request_id_resolver
    if callable(resolver):
        try:
            return resolver()
        except Exception:
            return None
    return None

_GLOBAL_RUNTIME_STATE = RuntimeState()

# Legacy module-level mirrors kept synchronized when unscoped
audio_frames_received: int = 0
vad_active: bool = False


def _active_state() -> RuntimeState:
    return _SCOPED_RUNTIME_STATE.get() or _GLOBAL_RUNTIME_STATE


def get_system_state() -> str:
    """Return current global UI/voice state label."""
    st = _active_state()
    with st._lock:
        return st.system_state


def set_system_state(state: str) -> None:
    st = _active_state()
    with st._lock:
        st.system_state = state


def increment_audio_frames() -> None:
    """Increment count of received audio frames thread-safely."""
    global audio_frames_received
    st = _active_state()
    with st._lock:
        st.audio_frames_received += 1
        if st is _GLOBAL_RUNTIME_STATE:
            audio_frames_received = st.audio_frames_received


def get_audio_frames_received() -> int:
    """Return current count of received audio frames."""
    st = _active_state()
    with st._lock:
        return st.audio_frames_received


def set_vad_active(active: bool) -> None:
    """Set whether Voice Activity Detection is actively processing."""
    global vad_active
    st = _active_state()
    with st._lock:
        st.vad_active = bool(active)
        if st is _GLOBAL_RUNTIME_STATE:
            vad_active = st.vad_active


def get_vad_active() -> bool:
    """Return whether VAD is currently active."""
    st = _active_state()
    with st._lock:
        return st.vad_active


def update_runtime_dimension(name: str, value: Any) -> None:
    """Update an independent runtime state dimension without mutating task state."""
    st = _active_state()
    with st._lock:
        st.dimensions[name] = value


def get_runtime_dimensions() -> Dict[str, Any]:
    """Return a snapshot of independent runtime dimensions."""
    st = _active_state()
    with st._lock:
        return dict(st.dimensions)


def reset_runtime_state() -> None:
    """Reset transient runtime state dimensions (for test isolation)."""
    global audio_frames_received, vad_active
    st = _active_state()
    st.reset()
    if st is _GLOBAL_RUNTIME_STATE:
        audio_frames_received = 0
        vad_active = False


def emit_event(
    state: str,
    data: Optional[Dict[str, Any]] = None,
    *,
    event_bus: Optional[EventBus] = None,
) -> None:
    """Standardized State Event Emitter via canonical EventBus."""
    data = data or {}
    bus = event_bus or get_event_bus()
    st = _active_state()

    # Track independent voice/conversation transitions without conflating with tasks
    if state in ("LISTENING", "CAPTURING", "TRANSCRIBING", "IDLE"):
        update_runtime_dimension("voice_input_state", state)
    elif state in ("SPEAKING", "TTS", "INTERRUPTED"):
        update_runtime_dimension("speech_playback_state", state)
    elif state in ("THINKING", "RESPONDING"):
        update_runtime_dimension("conversation_state", state)

    if state in ("AUDIO_LEVEL", "MIC_LEVEL", "HEARTBEAT"):
        direct_payload = {
            "event": state,
            "state": get_system_state(),
            "data": data,
            "timestamp": time.time(),
            "request_id": _resolve_request_id(),
        }
        for k, v in data.items():
            if k not in direct_payload:
                direct_payload[k] = v
        bus.publish(state, direct_payload)
        return

    with st._lock:
        is_transition = st.system_state != state
        prev_state = st.system_state
        st.system_state = state

    payload = {
        "event": "STATE",
        "state": state,
        "previous_state": prev_state,
        "amplitude": data.get("amplitude", 0.0),
        "action": data.get("action", ""),
        "command": data.get("text") or data.get("command", ""),
        "data": data,
        "timestamp": int(time.time()),
        "request_id": _resolve_request_id(),
    }

    if is_transition:
        logger.info(f"[STATE] STATE_CHANGE → {state} | data={data}")
        if state == "IDLE":
            logger.info("[Timing] Returning to IDLE")
    else:
        logger.debug(f"[STATE] STATE_CHANGE (update) → {state} | data={data}")

    bus.publish(f"state:{state}", payload)
    bus.publish("system_state", payload)
    bus.publish(state, payload)


def emit_chain_event(
    event_type: str,
    data: Optional[Dict[str, Any]] = None,
    *,
    event_bus: Optional[EventBus] = None,
) -> None:
    """Emit structured workflow events through the canonical EventBus."""
    data = data or {}
    current_state = get_system_state()
    bus = event_bus or get_event_bus()

    payload = {
        "event": event_type,
        "state": current_state,
        "data": data,
        "timestamp": int(time.time()),
        "request_id": _resolve_request_id(),
    }

    logger.info(f"[EVENT] {event_type} | state={current_state} | data={data}")
    bus.publish(f"workflow:{event_type}", payload)
    bus.publish("workflow_event", payload)


__all__ = [
    "audio_frames_received",
    "emit_chain_event",
    "emit_event",
    "extract_event_payload",
    "get_audio_frames_received",
    "get_runtime_dimensions",
    "get_system_state",
    "get_vad_active",
    "increment_audio_frames",
    "register_request_id_resolver",
    "reset_runtime_state",
    "set_system_state",
    "set_vad_active",
    "update_runtime_dimension",
    "vad_active",
]
