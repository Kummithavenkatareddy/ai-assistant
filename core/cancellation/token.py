"""
Cooperative cancellation primitive for Sam V2.
"""

from __future__ import annotations
import threading
import time
from typing import Optional, List, Callable, Any


class CancellationError(Exception):
    """Raised when an operation is cancelled via CancellationToken."""
    def __init__(self, message: str = "Operation was cancelled."):
        super().__init__(message)


class CancellationToken:
    """
    Lightweight, thread-safe cooperative cancellation token supporting
    hierarchical parent-child propagation.
    """

    def __init__(
        self,
        name: str = "RootToken",
        parent: Optional["CancellationToken"] = None,
        can_be_cancelled: bool = True,
        deadline_seconds: Optional[float] = None,
    ):
        self._name = name
        self._event = threading.Event()
        self._reason: Optional[str] = None
        self._lock = threading.Lock()
        self._callbacks: List[Callable[[str], None]] = []
        self._children: List["CancellationToken"] = []
        self._parent = parent
        self._can_be_cancelled = can_be_cancelled
        self._deadline_monotonic: Optional[float] = (
            (time.monotonic() + deadline_seconds) if deadline_seconds is not None else None
        )

        if parent is not None:
            parent._register_child(self)
            if parent.is_cancelled:
                self.cancel(parent.cancellation_reason or "Parent token cancelled")

    @classmethod
    def none(cls) -> "CancellationToken":
        """Returns a non-cancellable dummy token."""
        return cls(name="NoneToken", can_be_cancelled=False)

    @property
    def name(self) -> str:
        return self._name

    @property
    def can_be_cancelled(self) -> bool:
        return self._can_be_cancelled

    @property
    def is_cancelled(self) -> bool:
        """Returns True if cancellation has been requested or deadline has elapsed."""
        if not self._can_be_cancelled:
            return False
        if self._event.is_set():
            return True
        if self._deadline_monotonic is not None and time.monotonic() >= self._deadline_monotonic:
            self.cancel("Cancellation deadline exceeded")
            return True
        if self._parent and self._parent.is_cancelled:
            return True
        return False

    @property
    def is_cancellation_requested(self) -> bool:
        """Alias for is_cancelled."""
        return self.is_cancelled

    @property
    def cancellation_reason(self) -> str:
        if self._reason:
            return self._reason
        if self._parent and self._parent.cancellation_reason:
            return self._parent.cancellation_reason
        return ""

    @property
    def reason(self) -> str:
        """Compatibility alias matching legacy harness CancellationToken.reason."""
        return self.cancellation_reason

    def is_set(self) -> bool:
        """Compatibility helper matching threading.Event.is_set()."""
        return self.is_cancelled

    def set(self) -> None:
        """Compatibility helper matching threading.Event.set()."""
        self.cancel("Set called")

    def cancel(self, reason: str = "Cancellation requested") -> None:
        """Triggers cancellation on this token and all its children."""
        if not self._can_be_cancelled:
            return

        callbacks_to_invoke = []
        with self._lock:
            if not self._event.is_set():
                self._reason = reason
                self._event.set()
                callbacks_to_invoke = list(self._callbacks)
                self._callbacks.clear()

        # Notify callbacks outside lock to avoid deadlocks
        for cb in callbacks_to_invoke:
            try:
                cb(reason)
            except Exception:
                pass

        # Propagate to all child tokens
        with self._lock:
            children_copy = list(self._children)
        for child in children_copy:
            child.cancel(reason)

    def throw_if_cancelled(self) -> None:
        """Raises CancellationError if cancellation has been requested."""
        if self.is_cancelled:
            reason = self.cancellation_reason or "Operation was cancelled"
            raise CancellationError(f"Task '{self._name}' cancelled: {reason}")

    def throw_if_cancellation_requested(self) -> None:
        """Alias for throw_if_cancelled."""
        self.throw_if_cancelled()

    def register_callback(self, callback: Callable[[str], None]) -> None:
        """Registers a callback to be invoked upon cancellation."""
        invoke_immediately = False
        with self._lock:
            if self.is_cancelled:
                invoke_immediately = True
            else:
                self._callbacks.append(callback)

        if invoke_immediately:
            try:
                callback(self.cancellation_reason or "Already cancelled")
            except Exception:
                pass

    def create_child(self, name: Optional[str] = None) -> "CancellationToken":
        """Creates a child token that automatically cancels when this parent cancels."""
        child_name = name or f"{self._name}.Child_{len(self._children) + 1}"
        return CancellationToken(name=child_name, parent=self)

    def create_child_token(self, name: Optional[str] = None) -> "CancellationToken":
        """Alias for create_child."""
        return self.create_child(name)

    def _register_child(self, child: "CancellationToken") -> None:
        with self._lock:
            if child not in self._children:
                self._children.append(child)


class CancellationTokenSource:
    """Convenience factory managing a token and its lifecycle."""

    def __init__(self, name: str = "TokenSource"):
        self._token = CancellationToken(name=name)

    @property
    def token(self) -> CancellationToken:
        return self._token

    def cancel(self, reason: str = "Cancelled by source") -> None:
        self._token.cancel(reason)

    def create_child_token(self, name: Optional[str] = None) -> CancellationToken:
        return self._token.create_child(name)
