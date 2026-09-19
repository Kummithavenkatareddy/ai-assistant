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
    is_foreground: bool = True
):
    """Context manager to establish a full task isolation scope."""
    old_req = get_request_id()
    old_goal = get_goal_id()
    old_task = get_task_id()
    old_fg = getattr(_local, "is_foreground", True)

    rid = request_id or old_req or generate_request_id("req" if is_foreground else "bg")
    gid = goal_id or old_goal or (generate_request_id("goal") if is_foreground else generate_request_id("bg_job"))
    tid = task_id or old_task or generate_request_id("task" if is_foreground else "bg_task")

    set_request_id(rid)
    set_goal_id(gid)
    set_task_id(tid)
    set_is_foreground(is_foreground)

    if is_foreground:
        set_foreground_active(True)

    try:
        yield {
            "request_id": rid,
            "goal_id": gid,
            "task_id": tid,
            "is_foreground": is_foreground
        }
    finally:
        if is_foreground:
            set_foreground_active(False)
        set_request_id(old_req)
        set_goal_id(old_goal)
        set_task_id(old_task)
        set_is_foreground(old_fg)
