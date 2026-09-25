"""
Unit tests for Sam V2 Canonical Resource and Lock Management.
"""

import threading
import time
import pytest

from core.resources.resource import LockMode
from core.resources.resource_manager import ResourceManager
from core.resources.errors import (
    ResourceTimeoutError,
    LockNotOwnedError,
    DoubleReleaseError,
    ResourceConflictError,
)
from core.cancellation.token import CancellationTokenSource


@pytest.fixture(autouse=True)
def clean_resource_manager():
    """Ensure a clean resource manager state for every test."""
    rm = ResourceManager.get_instance()
    rm.reset()
    yield rm
    rm.reset()


def test_exclusive_resource_acquisition_and_release(clean_resource_manager):
    rm = clean_resource_manager
    rm.register_resource("browser.session", description="Playwright browser instance")

    # Acquire exclusive lock
    grant = rm.acquire(
        task_id="task_1",
        resource_ids=["browser.session"],
        mode=LockMode.EXCLUSIVE,
        timeout=1.0,
    )
    assert grant.task_id == "task_1"
    assert "browser.session" in grant.acquired_resources

    # Verify ownership
    status = rm.inspect("browser.session")
    assert status["is_locked"] is True
    assert status["exclusive_owner"] == "task_1"

    # Release lock
    rm.release(grant)
    status = rm.inspect("browser.session")
    assert status["is_locked"] is False
    assert status["exclusive_owner"] is None


def test_shared_resource_concurrency(clean_resource_manager):
    rm = clean_resource_manager
    rm.register_resource("filesystem.read", description="Shared filesystem reads")

    grant1 = rm.acquire(
        task_id="task_read_1",
        resource_ids=["filesystem.read"],
        mode=LockMode.SHARED,
        timeout=1.0,
    )
    grant2 = rm.acquire(
        task_id="task_read_2",
        resource_ids=["filesystem.read"],
        mode=LockMode.SHARED,
        timeout=1.0,
    )

    status = rm.inspect("filesystem.read")
    assert status["is_locked"] is True
    assert set(status["shared_owners"]) == {"task_read_1", "task_read_2"}

    rm.release(grant1)
    status = rm.inspect("filesystem.read")
    assert set(status["shared_owners"]) == {"task_read_2"}

    rm.release(grant2)
    status = rm.inspect("filesystem.read")
    assert status["is_locked"] is False
    assert len(status["shared_owners"]) == 0


def test_conflicting_acquisition_timeout(clean_resource_manager):
    rm = clean_resource_manager
    rm.register_resource("spotify.session")

    # Task 1 holds exclusive lock
    grant1 = rm.acquire("task_1", ["spotify.session"], LockMode.EXCLUSIVE)

    # Task 2 attempts to acquire with small timeout
    with pytest.raises(ResourceTimeoutError):
        rm.acquire("task_2", ["spotify.session"], LockMode.EXCLUSIVE, timeout=0.1)

    rm.release(grant1)


def test_deterministic_lock_ordering_and_deadlock_freedom(clean_resource_manager):
    """
    Test that resources are acquired in deterministic alphabetical order regardless
    of parameter order, avoiding classical AB-BA deadlocks.
    """
    rm = clean_resource_manager
    rm.register_resource("resource_B")
    rm.register_resource("resource_A")

    # Requested out of order: ["resource_B", "resource_A"]
    grant = rm.acquire("task_1", ["resource_B", "resource_A"], LockMode.EXCLUSIVE)
    assert grant.acquired_resources == ["resource_A", "resource_B"]

    rm.release(grant)


def test_cancellation_while_waiting_for_resource(clean_resource_manager):
    rm = clean_resource_manager
    rm.register_resource("terminal")

    grant1 = rm.acquire("task_owner", ["terminal"], LockMode.EXCLUSIVE)

    cts = CancellationTokenSource()

    def cancel_after_delay():
        time.sleep(0.05)
        cts.cancel(reason="User cancelled")

    cancel_thread = threading.Thread(target=cancel_after_delay)
    cancel_thread.start()

    with pytest.raises(ResourceTimeoutError):
        rm.acquire(
            task_id="task_waiting",
            resource_ids=["terminal"],
            mode=LockMode.EXCLUSIVE,
            timeout=2.0,
            cancellation_token=cts.token,
        )

    cancel_thread.join()
    rm.release(grant1)


def test_double_release_prevention(clean_resource_manager):
    rm = clean_resource_manager
    rm.register_resource("whatsapp.session")

    grant = rm.acquire("task_wa", ["whatsapp.session"], LockMode.EXCLUSIVE)
    rm.release(grant)

    # Releasing again should raise DoubleReleaseError
    with pytest.raises(DoubleReleaseError):
        rm.release(grant)


def test_try_acquire_non_blocking(clean_resource_manager):
    rm = clean_resource_manager
    rm.register_resource("gpu.fast")

    grant1 = rm.try_acquire("task_1", ["gpu.fast"], LockMode.EXCLUSIVE)
    assert grant1 is not None

    # Immediate non-blocking conflict check
    grant2 = rm.try_acquire("task_2", ["gpu.fast"], LockMode.EXCLUSIVE)
    assert grant2 is None

    rm.release(grant1)
    grant2 = rm.try_acquire("task_2", ["gpu.fast"], LockMode.EXCLUSIVE)
    assert grant2 is not None
    rm.release(grant2)
