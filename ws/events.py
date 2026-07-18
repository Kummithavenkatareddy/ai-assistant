import asyncio
import time
import threading
from typing import Optional, Dict, Any
from logs.logger import logger
from core.request_context import get_request_id

# Global asynchronous event queue for streaming state updates
event_queue = asyncio.Queue()

# Reference to the running asyncio loop of the FastAPI/Uvicorn server
_running_loop: Optional[asyncio.AbstractEventLoop] = None
_loop_lock = threading.Lock()

# Thread lock to guarantee sequential event payload formatting and scheduling
_event_emit_lock = threading.Lock()

# Current global system state
_current_system_state: str = "IDLE"

# Dynamic metrics for health reporting
audio_frames_received: int = 0
_frames_lock = threading.Lock()
vad_active: bool = False

def get_system_state() -> str:
    """Returns the current system state."""
    global _current_system_state
    return _current_system_state

def increment_audio_frames() -> None:
    """Increments the count of received audio frames in a thread-safe manner."""
    global audio_frames_received
    with _frames_lock:
        audio_frames_received += 1

def set_vad_active(active: bool) -> None:
    """Sets whether the Voice Activity Detection pipeline is actively processing."""
    global vad_active
    with _frames_lock:
        vad_active = active

def get_vad_active() -> bool:
    """Returns whether VAD is currently active (thread-safe)."""
    with _frames_lock:
        return vad_active

def set_loop(loop: asyncio.AbstractEventLoop) -> None:
    """Sets the active asyncio loop for cross-thread event dispatching."""
    global _running_loop
    with _loop_lock:
        _running_loop = loop

def _push_event(payload: Dict[str, Any]) -> None:
    """Schedule the coroutine in the running FastAPI event loop thread-safely."""
    import os
    if os.getenv("ENABLE_FRONTEND", "true").lower().strip() == "false":
        return
    global _running_loop
    with _loop_lock:
        loop = _running_loop
        
    if loop is not None:
        try:
            asyncio.run_coroutine_threadsafe(event_queue.put(payload), loop)
        except Exception as e:
            logger.error(f"[WS] Error scheduling event queue task: {e}")
    else:
        logger.debug(f"[WS] Event loop not active. Event discarded: {payload.get('event')}")

def emit_event(state: str, data: Optional[Dict[str, Any]] = None) -> None:
    """
    Standardized State Event Emitter.
    Emits state transitions to the frontend visualizer.
    """
    global _current_system_state
    data = data or {}
    
    with _event_emit_lock:
        is_state_transition = (_current_system_state != state)
        _current_system_state = state
        payload = {
            "event": "STATE",  # Keep "STATE" for visualizer compatibility
            "state": state,
            "amplitude": data.get("amplitude", 0.0),
            "action": data.get("action", ""),
            "command": data.get("text") or data.get("command", ""),
            "data": data,
            "timestamp": int(time.time()),
            "request_id": get_request_id()
        }
        if is_state_transition:
            logger.info(f"[WS] STATE_CHANGE → {state} | data={data}")
            if state == "IDLE":
                logger.info("[Timing] Returning to IDLE")
            logger.info("[WS] Event Emitted")
        else:
            logger.debug(f"[WS] STATE_CHANGE (update) → {state} | data={data}")
            
        _push_event(payload)
        try:
            from ui.terminal_ui import ui_events
            ui_events.state_changed.emit(state, data or {})
        except Exception:
            pass

def emit_chain_event(event_type: str, data: Optional[Dict[str, Any]] = None) -> None:
    """
    Emits specific structured event schemas: WORKFLOW_STARTED, CHAIN_STEP, WORKFLOW_COMPLETE, ERROR, LOG.
    """
    data = data or {}
    
    with _event_emit_lock:
        payload = {
            "event": event_type,
            "state": _current_system_state,
            "data": data,
            "timestamp": int(time.time()),
            "request_id": get_request_id()
        }
        logger.info(f"[WS] EVENT_EMIT → {event_type} | state={_current_system_state} | data={data}")
        logger.info("[WS] Event Emitted")
        _push_event(payload)
        try:
            from ui.terminal_ui import ui_events
            desc = ""
            if event_type == "WORKFLOW_STARTED":
                desc = "Starting workflow..."
            elif event_type == "CHAIN_STEP":
                step = data.get("step", "")
                action = data.get("action", "")
                desc = f"Executing: {action}..."
            elif event_type == "WORKFLOW_COMPLETE":
                desc = "Workflow complete."
            elif event_type == "ERROR":
                desc = f"Error: {data.get('error', '')}"
                
            if desc:
                ui_events.action_log.emit(desc)
        except Exception:
            pass

