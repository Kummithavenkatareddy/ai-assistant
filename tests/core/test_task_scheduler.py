"""
Unit tests for core/task_scheduler.py and core/cancellation/token.py.
"""

import threading
import time
from core.task_scheduler import get_task_scheduler, AuthoritativeResourceLock
from core.cancellation.token import CancellationToken, CancellationError


def test_task_scheduler_resource_locking():
    """Verify resource lock acquisition and release on TaskScheduler."""
    sched = get_task_scheduler()
    lock = sched.get_resource_lock("DESKTOP_INPUT")
    
    # Acquire lock
    acquired = lock.acquire(timeout=1.0)
    assert acquired is True

    # Try acquiring same lock on different thread with short timeout
    lock_result = [None]
    def try_lock():
        lock_result[0] = lock.acquire(timeout=0.1)

    t = threading.Thread(target=try_lock)
    t.start()
    t.join()
    assert lock_result[0] is False

    # Release and reacquire
    lock.release()
    assert lock.acquire(timeout=0.5) is True
    lock.release()


def test_cancellation_token_propagation():
    """Verify cooperative cancellation propagation from parent to child tokens."""
    parent = CancellationToken(name="Parent")
    child = CancellationToken(name="Child", parent=parent)

    assert parent.is_cancelled is False
    assert child.is_cancelled is False

    parent.cancel(reason="User clicked abort")

    assert parent.is_cancelled is True
    assert child.is_cancelled is True
    assert child.cancellation_reason == "User clicked abort"


def test_cancellation_token_callback():
    """Verify callbacks run upon token cancellation."""
    token = CancellationToken(name="TestToken")
    callback_fired = []

    token.register_callback(lambda reason: callback_fired.append(reason))
    token.cancel(reason="Timeout exceeded")

    assert callback_fired == ["Timeout exceeded"]
