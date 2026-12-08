"""
Unit tests for canonical resource locking and core/cancellation/token.py.
"""

import threading
import pytest
from execution.resources.resource_manager import ResourceManager, ResourceTimeoutError
from core.cancellation.token import CancellationToken


def test_resource_manager_resource_locking():
    """Verify exclusive resource lock acquisition and release on ResourceManager."""
    ResourceManager.reset()
    rm = ResourceManager.get_instance()

    # Acquire exclusive lock from owner 1
    grant1 = rm.acquire(task_id="t1", resource_ids="DESKTOP_INPUT", owner_id="worker_1", timeout=1.0)
    assert grant1.is_active is True

    # Contention from owner 2 on another thread must raise ResourceTimeoutError on short timeout
    timed_out = [False]

    def try_lock():
        try:
            rm.acquire(task_id="t2", resource_ids="DESKTOP_INPUT", owner_id="worker_2", timeout=0.1)
        except ResourceTimeoutError:
            timed_out[0] = True

    t = threading.Thread(target=try_lock)
    t.start()
    t.join()
    assert timed_out[0] is True

    # Release and reacquire
    rm.release(grant1)
    grant2 = rm.acquire(task_id="t2", resource_ids="DESKTOP_INPUT", owner_id="worker_2", timeout=0.5)
    assert grant2.is_active is True
    rm.release(grant2)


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
