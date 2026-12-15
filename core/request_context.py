"""
Thread-local request context and foreground/background task isolation.
Allows propagating unique request_id, goal_id, task_id, and foreground flags
across the pipeline while isolating background operations.
"""

import contextvars
import threading
import uuid
from contextlib import contextmanager
from typing import Optional

_req_id_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("sam_request_id", default=None)
_goal_id_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("sam_goal_id", default=None)
_task_id_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("sam_task_id", default=None)
_is_fg_var: contextvars.ContextVar[bool] = contextvars.ContextVar("sam_is_foreground", default=True)
_source_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("sam_source", default=None)
_trigger_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("sam_trigger", default=None)
_user_init_var: contextvars.ContextVar[Optional[bool]] = contextvars.ContextVar("sam_user_initiated", default=None)
_session_id_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("sam_session_id", default=None)
_reason_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("sam_reason", default=None)

# Process-wide atomic tracker for foreground activity
_fg_lock = threading.Lock()
_active_foreground_count = 0


def generate_request_id(prefix: str = "req") -> str:
    """Generate a short unique correlation ID."""
    return f"{prefix}_{str(uuid.uuid4())[:8]}"


def set_request_id(request_id: Optional[str]) -> None:
    _req_id_var.set(request_id)


def get_request_id() -> Optional[str]:
    return _req_id_var.get()


def set_goal_id(goal_id: Optional[str]) -> None:
    _goal_id_var.set(goal_id)


def get_goal_id() -> Optional[str]:
    return _goal_id_var.get()


def set_task_id(task_id: Optional[str]) -> None:
    _task_id_var.set(task_id)


def get_task_id() -> Optional[str]:
    return _task_id_var.get()


def set_is_foreground(is_fg: bool) -> None:
    _is_fg_var.set(bool(is_fg))


def is_foreground() -> bool:
    return bool(_is_fg_var.get())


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
        _source_var.set(source)
    if trigger is not None:
        _trigger_var.set(trigger)
    if user_initiated is not None:
        _user_init_var.set(user_initiated)
    if session_id is not None:
        _session_id_var.set(session_id)
    if reason is not None:
        _reason_var.set(reason)


def get_request_metadata() -> dict:
    return {
        "source": _source_var.get(),
        "trigger": _trigger_var.get(),
        "user_initiated": _user_init_var.get(),
        "session_id": _session_id_var.get(),
        "reason": _reason_var.get(),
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
    old_fg = _is_fg_var.get()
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
        _source_var.set(old_meta.get("source"))
        _trigger_var.set(old_meta.get("trigger"))
        _user_init_var.set(old_meta.get("user_initiated"))
        _session_id_var.set(old_meta.get("session_id"))
        _reason_var.set(old_meta.get("reason"))


try:
    from events.state import register_request_id_resolver as _register_request_id_resolver

    _register_request_id_resolver(get_request_id)
except Exception:
    pass
