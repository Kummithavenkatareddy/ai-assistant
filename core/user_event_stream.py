"""
User Event Stream for Sam Desktop Assistant.

Provides a dedicated, user-facing event channel separated from internal developer diagnostics.
Emits strictly structured user-visible events:
- USER_MESSAGE: Utterance or text input from the user (YOU)
- SAM_RESPONSE: Utterance or response spoken/sent by Sam (SAM)
- TASK_STARTED: Notification that an action or workflow has started
- TASK_PROGRESS: Granular progress update on an active task
- TASK_COMPLETED: Successful completion of an action
- TASK_FAILED: Failure notice with user-friendly explanation
- CONFIRMATION_REQUIRED: Action requires explicit user approval
"""

import time
from typing import Dict, Any, Optional
from logs.logger import logger
from core.event_bus import get_event_bus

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
    metadata: Optional[Dict[str, Any]] = None
) -> None:
    """
    Emits a structured user-facing event to the central EventBus under the 'USER_EVENT' topic.
    """
    event_upper = event_type.upper().strip()
    if event_upper not in VALID_USER_EVENT_TYPES:
        logger.debug(f"[UserEventStream] Ignored invalid event type: {event_type}")
        return

    payload = {
        "type": event_upper,
        "content": content,
        "timestamp": time.time(),
        "time_str": time.strftime("%H:%M:%S"),
        "metadata": metadata or {}
    }

    try:
        get_event_bus().publish("USER_EVENT", payload)
    except Exception as exc:
        logger.debug(f"[UserEventStream] Error publishing user event: {exc}")
