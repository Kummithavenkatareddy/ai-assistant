"""
Unit tests for Sam V2 Cancellation Primitives.
"""

import pytest
from core.cancellation.token import (
    CancellationToken,
    CancellationTokenSource,
    CancellationError,
)


def test_cancellation_source_and_token():
    cts = CancellationTokenSource()
    token = cts.token

    assert not token.is_cancellation_requested
    assert token.cancellation_reason == ""

    token.throw_if_cancellation_requested()  # Should not throw

    cts.cancel("Task superseded by new user input")
    assert token.is_cancellation_requested
    assert token.cancellation_reason == "Task superseded by new user input"

    with pytest.raises(CancellationError) as exc_info:
        token.throw_if_cancellation_requested()
    assert "Task superseded by new user input" in str(exc_info.value)


def test_repeated_cancellation_is_idempotent():
    cts = CancellationTokenSource()
    cts.cancel("Reason 1")
    cts.cancel("Reason 2")  # Should not raise or overwrite first reason
    assert cts.token.is_cancellation_requested
    assert cts.token.cancellation_reason == "Reason 1"


def test_parent_child_cancellation_propagation():
    parent_cts = CancellationTokenSource()
    child_token = parent_cts.create_child_token()

    assert not child_token.is_cancellation_requested

    # Cancelling parent cancels child
    parent_cts.cancel("Parent cancelled")
    assert child_token.is_cancellation_requested
    assert "Parent cancelled" in child_token.cancellation_reason


def test_cancellation_callbacks():
    cts = CancellationTokenSource()
    callback_fired = []

    cts.token.register_callback(lambda reason: callback_fired.append(reason))
    assert len(callback_fired) == 0

    cts.cancel("Trigger callback")
    assert callback_fired == ["Trigger callback"]

    # Registering on already-cancelled token fires immediately
    cts.token.register_callback(lambda reason: callback_fired.append("second"))
    assert callback_fired == ["Trigger callback", "second"]


def test_none_token_is_safe():
    none_token = CancellationToken.none()
    assert not none_token.is_cancellation_requested
    assert not none_token.can_be_cancelled
    none_token.throw_if_cancellation_requested()
