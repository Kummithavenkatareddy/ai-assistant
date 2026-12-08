"""Canonical User-Facing Event Stream for SAM Desktop Assistant.

Relocated from ``core/user_event_stream.py`` during Phase 9R-C6.
Emits strictly structured user-visible events to the canonical EventBus.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional

from events.bus import EventBus, get_event_bus

logger = logging.getLogger("sam")

VALID_USER_EVENT_TYPES = {
    "USER_MESSAGE",
    "SAM_RESPONSE",
    "TASK_STARTED",
    "TASK_PROGRESS",
    "TASK_COMPLETED",
    "TASK_FAILED",
    "CONFIRMATION_REQUIRED",
}


def emit_user_event(
    event_type: str,
    content: str,
    metadata: Optional[Dict[str, Any]] = None,
    *,
    session_id: Optional[str] = None,
    event_bus: Optional[EventBus] = None,
) -> None:
    """Emit a structured user-facing event to the canonical EventBus under ``USER_EVENT``."""
    event_upper = event_type.upper().strip()
    if event_upper not in VALID_USER_EVENT_TYPES:
        logger.debug(f"[UserEventStream] Ignored invalid event type: {event_type}")
        return

    meta = dict(metadata or {})
    eff_session = session_id or meta.get("session_id")
    payload: Dict[str, Any] = {
        "type": event_upper,
        "content": content,
        "timestamp": time.time(),
        "time_str": time.strftime("%H:%M:%S"),
        "metadata": meta,
    }
    if eff_session:
        payload["session_id"] = str(eff_session)

    try:
        (event_bus or get_event_bus()).publish("USER_EVENT", payload)
    except Exception as exc:
        logger.debug(f"[UserEventStream] Error publishing user event: {exc}")


__all__ = ["VALID_USER_EVENT_TYPES", "emit_user_event"]
