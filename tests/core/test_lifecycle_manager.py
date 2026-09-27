"""
Unit tests for core/lifecycle_manager.py.
"""

from core.lifecycle_manager import LifecycleManager


def test_lifecycle_manager_start_and_stop():
    """Verify LifecycleManager starts and stops active assistant state."""
    lm = LifecycleManager()
    assert lm.is_active is False

    lm.start()
    assert lm.is_active is True

    lm.stop()
    assert lm.is_active is False
