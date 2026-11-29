"""
Thread-local request context and foreground/background task isolation.
Allows propagating unique request_id, goal_id, task_id, and foreground flags
across the pipeline while isolating background operations.
"""

import threading
import uuid
from contextlib import contextmanager
from typing import Optional

_local = threading.local()

# Process-wide atomic tracker for foreground activity
_fg_lock = threading.Lock()
_active_foreground_count = 0


def generate_request_id(prefix: str = "req") -> str:
    """Generate a short unique correlation ID."""
    return f"{prefix}_{str(uuid.uuid4())[:8]}"


def set_request_id(request_id: Optional[str]) -> None:
    _local.request_id = request_id


def get_request_id() -> Optional[str]:
    return getattr(_local, "request_id", None)


def set_goal_id(goal_id: Optional[str]) -> None:
    _local.goal_id = goal_id


def get_goal_id() -> Optional[str]:
    return getattr(_local, "goal_id", None)


def set_task_id(task_id: Optional[str]) -> None:
    _local.task_id = task_id


def get_task_id() -> Optional[str]:
    return getattr(_local, "task_id", None)


def set_is_foreground(is_fg: bool) -> None:
    _local.is_foreground = is_fg


def is_foreground() -> bool:
    return getattr(_local, "is_foreground", True)


def is_foreground_active() -> bool:
    """Returns True if any foreground user action or goal is actively running."""
    with _fg_lock:
        return _active_foreground_count > 0


def set_foreground_active(active: bool) -> None:
    """Increment/decrement active foreground operation count."""
    global _active_foreground_count
    with _fg_lock:
        if active:
            _active_foreground_count += 1
        else:
            _active_foreground_count = max(0, _active_foreground_count - 1)


def reset_foreground_active() -> None:
    """Explicitly reset active foreground operation count to zero."""
    global _active_foreground_count
    with _fg_lock:
        _active_foreground_count = 0


def set_request_metadata(
    source: Optional[str] = None,
    trigger: Optional[str] = None,
    user_initiated: Optional[bool] = None,
    session_id: Optional[str] = None,
    reason: Optional[str] = None,
) -> None:
    if source is not None:
        _local.source = source
    if trigger is not None:
        _local.trigger = trigger
    if user_initiated is not None:
        _local.user_initiated = user_initiated
    if session_id is not None:
        _local.session_id = session_id
    if reason is not None:
        _local.reason = reason


def get_request_metadata() -> dict:
    return {
        "source": getattr(_local, "source", None),
        "trigger": getattr(_local, "trigger", None),
        "user_initiated": getattr(_local, "user_initiated", None),
        "session_id": getattr(_local, "session_id", None),
        "reason": getattr(_local, "reason", None),
    }


@contextmanager
def request_scope(request_id: Optional[str] = None):
    """Context manager to establish a request scope."""
    old_id = get_request_id()
    if request_id is None:
        request_id = old_id or generate_request_id("req")
    set_request_id(request_id)
    try:
        yield request_id
    finally:
        set_request_id(old_id)


@contextmanager
def task_scope(
    request_id: Optional[str] = None,
    goal_id: Optional[str] = None,
    task_id: Optional[str] = None,
    is_foreground: bool = True,
    source: Optional[str] = None,
    trigger: Optional[str] = None,
    user_initiated: Optional[bool] = None,
    session_id: Optional[str] = None,
    reason: Optional[str] = None,
):
    """Context manager to establish a full task isolation scope with diagnostic metadata."""
    old_req = get_request_id()
    old_goal = get_goal_id()
    old_task = get_task_id()
    old_fg = getattr(_local, "is_foreground", True)
    old_meta = get_request_metadata()

    rid = request_id or old_req or generate_request_id("req" if is_foreground else "bg")
    gid = goal_id or old_goal or (generate_request_id("goal") if is_foreground else generate_request_id("bg_job"))
    tid = task_id or old_task or generate_request_id("task" if is_foreground else "bg_task")

    new_source = source if source is not None else (old_meta.get("source") or ("VOICE" if is_foreground else "BACKGROUND"))
    new_trigger = trigger if trigger is not None else (old_meta.get("trigger") or ("USER_COMMAND" if is_foreground else "BACKGROUND_TASK"))
    new_user_init = user_initiated if user_initiated is not None else (old_meta.get("user_initiated") if old_meta.get("user_initiated") is not None else is_foreground)
    new_session_id = session_id if session_id is not None else old_meta.get("session_id")
    new_reason = reason if reason is not None else (old_meta.get("reason") or "")

    set_request_id(rid)
    set_goal_id(gid)
    set_task_id(tid)
    set_is_foreground(is_foreground)
    set_request_metadata(
        source=new_source,
        trigger=new_trigger,
        user_initiated=new_user_init,
        session_id=new_session_id,
        reason=new_reason,
    )

    if is_foreground:
        set_foreground_active(True)

    try:
        yield {
            "request_id": rid,
            "goal_id": gid,
            "task_id": tid,
            "is_foreground": is_foreground,
            "source": new_source,
            "trigger": new_trigger,
            "user_initiated": new_user_init,
            "session_id": new_session_id,
            "reason": new_reason,
        }
    finally:
        if is_foreground:
            set_foreground_active(False)
        set_request_id(old_req)
        set_goal_id(old_goal)
        set_task_id(old_task)
        set_is_foreground(old_fg)
        _local.source = old_meta.get("source")
        _local.trigger = old_meta.get("trigger")
        _local.user_initiated = old_meta.get("user_initiated")
        _local.session_id = old_meta.get("session_id")
        _local.reason = old_meta.get("reason")


try:
    from events.state import register_request_id_resolver as _register_request_id_resolver

    _register_request_id_resolver(get_request_id)
except Exception:
    pass
