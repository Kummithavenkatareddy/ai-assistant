"""Canonical Thread-Safe Operational EventBus for SAM.

Provides bounded, runtime-owned synchronous publication with subscriber isolation,
duplicate registration prevention, owner-scoped cleanup, and optional ContextVar
runtime isolation so independent runtimes never leak notifications.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import contextlib
import contextvars
from dataclasses import dataclass
import logging
import threading
import uuid
from typing import Any, Callable, Dict, Iterator, List, Optional

logger = logging.getLogger("sam")

MAX_SUBSCRIBERS_PER_TOPIC = 256
MAX_TOPICS = 256
MAX_PENDING_ASYNC = 256
_SCOPED_EVENT_BUS: contextvars.ContextVar[Optional["EventBus"]] = contextvars.ContextVar(
    "sam_scoped_event_bus",
    default=None,
)


@dataclass(frozen=True)
class SubscriptionRecord:
    """Explicit registration handle enabling deterministic subscription cleanup."""

    subscription_id: str
    event_type: str
    callback: Callable[[str, Any], None]
    owner_id: Optional[str] = None
    non_blocking: bool = False


@dataclass(frozen=True)
class OverflowListenerRecord:
    """Explicit registration handle for EventBus async overflow observers."""

    listener_id: str
    callback: Callable[[int], None]
    owner_id: Optional[str] = None


class EventBus:
    """Canonical thread-safe operational EventBus for publishing runtime observations."""

    MAX_TOPICS = MAX_TOPICS
    MAX_SUBSCRIBERS_PER_TOPIC = MAX_SUBSCRIBERS_PER_TOPIC
    MAX_PENDING_ASYNC = MAX_PENDING_ASYNC

    def __init__(
        self,
        max_subscribers_per_topic: int = MAX_SUBSCRIBERS_PER_TOPIC,
        max_topics: int = MAX_TOPICS,
        max_pending_async: int = MAX_PENDING_ASYNC,
    ) -> None:
        self._max_subscribers_per_topic = max(8, int(max_subscribers_per_topic))
        self._max_topics = max(16, int(max_topics))
        self._max_pending_async = max(8, int(max_pending_async))
        self._subscribers: Dict[str, List[SubscriptionRecord]] = {}
        self._lock = threading.RLock()
        self._seq_counter = 0
        self._published_count = 0
        self._delivered_count = 0
        self._subscriber_error_count = 0
        self._async_dropped_count = 0
        self._async_pending = 0
        self._async_generation = 0
        self._is_shutdown = False
        self._async_executor: Optional[ThreadPoolExecutor] = None
        self._overflow_listeners: List[OverflowListenerRecord] = []
        self._last_overflow_notified_count = 0
        self._overflow_notify_active = False

    def _get_async_executor(self) -> ThreadPoolExecutor:
        if self._async_executor is None:
            self._async_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="sam-evbus")
        return self._async_executor

    @property
    def is_shutdown(self) -> bool:
        with self._lock:
            return self._is_shutdown

    def register_overflow_listener(
        self,
        callback: Callable[[int], None],
        *,
        owner_id: Optional[str] = None,
    ) -> str:
        """Register an out-of-band callback notified whenever async queue drops occur."""
        if not callable(callback):
            raise TypeError("Overflow listener callback must be callable")
        with self._lock:
            if self._is_shutdown:
                self._is_shutdown = False
            for existing in self._overflow_listeners:
                if existing.callback == callback:
                    return existing.listener_id
            if len(self._overflow_listeners) >= self._max_subscribers_per_topic:
                raise RuntimeError(
                    f"EventBus overflow listener cap ({self._max_subscribers_per_topic}) reached"
                )
            listener_id = f"ovf_{uuid.uuid4().hex[:10]}"
            self._overflow_listeners.append(
                OverflowListenerRecord(
                    listener_id=listener_id,
                    callback=callback,
                    owner_id=owner_id,
                )
            )
            return listener_id

    def _trigger_overflow_listeners(self) -> None:
        """Coalesced daemon notifier ensuring trailing overflow drops surface without follow-up publishes."""
        with self._lock:
            if (
                self._is_shutdown
                or self._overflow_notify_active
                or not self._overflow_listeners
                or self._async_dropped_count <= self._last_overflow_notified_count
            ):
                return
            self._overflow_notify_active = True

        def _drain_overflow_notifications() -> None:
            while True:
                with self._lock:
                    if (
                        self._is_shutdown
                        or not self._overflow_listeners
                        or self._async_dropped_count <= self._last_overflow_notified_count
                    ):
                        self._overflow_notify_active = False
                        return
                    dropped = self._async_dropped_count
                    self._last_overflow_notified_count = dropped
                    listeners = list(self._overflow_listeners)
                for rec in listeners:
                    try:
                        rec.callback(dropped)
                    except Exception as exc:
                        logger.error(f"[EventBus] Overflow listener error (owner={rec.owner_id}): {exc}", exc_info=True)

        threading.Thread(
            target=_drain_overflow_notifications,
            daemon=True,
            name="sam-evbus-overflow",
        ).start()

    def subscribe(
        self,
        event_type: str,
        callback: Callable[[str, Any], None],
        *,
        owner_id: Optional[str] = None,
        non_blocking: bool = False,
    ) -> str:
        """Register ``callback`` for ``event_type`` (or ``'*'``) preventing duplicates."""
        with self._lock:
            if self._is_shutdown:
                self._is_shutdown = False
            if event_type not in self._subscribers and event_type != "*" and len(self._subscribers) >= self._max_topics:
                raise RuntimeError(
                    f"EventBus topic cap ({self._max_topics}) reached; refusing unbounded topic '{event_type}'"
                )
            bucket = self._subscribers.setdefault(event_type, [])
            for existing in bucket:
                if existing.callback == callback:
                    return existing.subscription_id
            if len(bucket) >= self._max_subscribers_per_topic:
                raise RuntimeError(
                    f"EventBus subscriber cap ({self._max_subscribers_per_topic}) reached for topic '{event_type}'"
                )
            sub_id = f"sub_{uuid.uuid4().hex[:10]}"
            bucket.append(
                SubscriptionRecord(
                    subscription_id=sub_id,
                    event_type=event_type,
                    callback=callback,
                    owner_id=owner_id,
                    non_blocking=non_blocking,
                )
            )
            logger.debug(f"[EventBus] Subscriber registered for event: '{event_type}' (owner={owner_id})")
            return sub_id

    def unsubscribe(self, event_type: str, callback: Callable[[str, Any], None]) -> bool:
        """Remove ``callback`` from ``event_type``. Returns True if removed."""
        with self._lock:
            bucket = self._subscribers.get(event_type)
            if not bucket:
                return False
            kept = [rec for rec in bucket if rec.callback != callback]
            if len(kept) == len(bucket):
                return False
            if kept:
                self._subscribers[event_type] = kept
            else:
                self._subscribers.pop(event_type, None)
            logger.debug(f"[EventBus] Subscriber removed from event: '{event_type}'")
            return True

    def unsubscribe_by_id(self, subscription_id: str) -> bool:
        """Remove a single subscription using its returned handle ID."""
        with self._lock:
            for event_type in list(self._subscribers.keys()):
                bucket = self._subscribers[event_type]
                kept = [rec for rec in bucket if rec.subscription_id != subscription_id]
                if len(kept) != len(bucket):
                    if kept:
                        self._subscribers[event_type] = kept
                    else:
                        self._subscribers.pop(event_type, None)
                    return True
            return False

    def unsubscribe_owner(self, owner_id: str) -> int:
        """Remove all subscriptions registered under ``owner_id``."""
        if not owner_id:
            return 0
        removed = 0
        with self._lock:
            for event_type in list(self._subscribers.keys()):
                bucket = self._subscribers[event_type]
                kept = [rec for rec in bucket if rec.owner_id != owner_id]
                diff = len(bucket) - len(kept)
                if diff:
                    removed += diff
                    if kept:
                        self._subscribers[event_type] = kept
                    else:
                        self._subscribers.pop(event_type, None)
            kept_ovf = [rec for rec in self._overflow_listeners if rec.owner_id != owner_id]
            removed += len(self._overflow_listeners) - len(kept_ovf)
            self._overflow_listeners = kept_ovf
        return removed

    def unsubscribe_all(self) -> int:
        """Clear all registered subscriptions (e.g., runtime shutdown) and mark inactive."""
        exec_to_close: Optional[ThreadPoolExecutor] = None
        with self._lock:
            total = sum(len(v) for v in self._subscribers.values()) + len(self._overflow_listeners)
            self._subscribers.clear()
            self._overflow_listeners.clear()
            self._is_shutdown = True
            self._async_pending = 0
            self._async_generation += 1
            self._last_overflow_notified_count = 0
            self._overflow_notify_active = False
            exec_to_close = self._async_executor
            self._async_executor = None
        if exec_to_close is not None:
            try:
                exec_to_close.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
        return total

    def next_sequence_number(self) -> int:
        """Return monotonically increasing publication sequence number."""
        with self._lock:
            self._seq_counter += 1
            return self._seq_counter

    def active_subscriber_count(self) -> int:
        with self._lock:
            return sum(len(v) for v in self._subscribers.values())

    def get_stats(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "published_count": self._published_count,
                "delivered_count": self._delivered_count,
                "subscriber_error_count": self._subscriber_error_count,
                "async_dropped_count": self._async_dropped_count,
                "async_pending": self._async_pending,
                "max_pending_async": self._max_pending_async,
                "overflow_detected": self._async_dropped_count > 0,
                "active_subscriptions": sum(len(v) for v in self._subscribers.values()),
                "active_overflow_listeners": len(self._overflow_listeners),
                "topics": len(self._subscribers),
                "sequence_number": self._seq_counter,
                "is_shutdown": self._is_shutdown,
            }

    def publish(self, event_type: str, data: Any) -> int:
        """Publish an event to matching subscribers with strict error isolation."""
        with self._lock:
            if self._is_shutdown:
                return 0
            self._seq_counter += 1
            seq = self._seq_counter
            self._published_count += 1
            callbacks = list(self._subscribers.get(event_type, ()))
            wildcards = list(self._subscribers.get("*", ()))

        logger.debug(f"[EventBus] Publishing event: '{event_type}'")
        ordered: List[SubscriptionRecord] = []
        seen_cb_ids: set[int] = set()
        for rec in callbacks + wildcards:
            cb_id = id(rec.callback)
            if cb_id not in seen_cb_ids:
                seen_cb_ids.add(cb_id)
                ordered.append(rec)

        def _invoke(rec: SubscriptionRecord) -> None:
            try:
                rec.callback(event_type, data)
                with self._lock:
                    self._delivered_count += 1
            except Exception as e:
                with self._lock:
                    self._subscriber_error_count += 1
                logger.error(f"[EventBus] Callback error during publish '{event_type}': {e}", exc_info=True)

        def _invoke_async(rec: SubscriptionRecord, gen: int) -> None:
            try:
                _invoke(rec)
            finally:
                should_notify = False
                with self._lock:
                    if self._async_generation == gen and self._async_pending > 0:
                        self._async_pending -= 1
                    should_notify = (
                        not self._is_shutdown
                        and bool(self._overflow_listeners)
                        and self._async_dropped_count > self._last_overflow_notified_count
                    )
                if should_notify:
                    self._trigger_overflow_listeners()

        overflowed = False
        for rec in ordered:
            if rec.non_blocking:
                with self._lock:
                    if self._is_shutdown:
                        break
                    if self._async_pending >= self._max_pending_async:
                        self._async_dropped_count += 1
                        overflowed = True
                        continue
                    self._async_pending += 1
                    gen = self._async_generation
                    executor = self._get_async_executor()
                try:
                    ctx = contextvars.copy_context()
                    executor.submit(ctx.run, _invoke_async, rec, gen)
                except Exception:
                    with self._lock:
                        if self._async_generation == gen and self._async_pending > 0:
                            self._async_pending -= 1
                        self._async_dropped_count += 1
                        overflowed = True
            else:
                _invoke(rec)
        if overflowed:
            self._trigger_overflow_listeners()
        return seq


_bus: Optional[EventBus] = None
_bus_lock = threading.Lock()


@contextlib.contextmanager
def event_bus_scope(bus: Optional[EventBus]) -> Iterator[None]:
    """Bind a runtime-scoped EventBus cleanly via ContextVar without mutating globals."""
    token = _SCOPED_EVENT_BUS.set(bus)
    try:
        yield
    finally:
        _SCOPED_EVENT_BUS.reset(token)


def get_event_bus() -> EventBus:
    """Return scoped runtime EventBus if active, else the canonical process EventBus."""
    scoped = _SCOPED_EVENT_BUS.get()
    if scoped is not None:
        return scoped
    global _bus
    if _bus is None:
        with _bus_lock:
            if _bus is None:
                _bus = EventBus()
    return _bus


def set_event_bus(bus: Optional[EventBus]) -> None:
    """Bind or clear the process-wide EventBus (used by bootstrap)."""
    global _bus
    with _bus_lock:
        _bus = bus


def reset_event_bus(*, clear_subscriptions: bool = True) -> None:
    """Clear subscriptions on shutdown and reset the process-wide EventBus binding."""
    global _bus
    with _bus_lock:
        if _bus is not None and clear_subscriptions:
            try:
                _bus.unsubscribe_all()
            except Exception:
                pass
        _bus = None


__all__ = [
    "EventBus",
    "MAX_SUBSCRIBERS_PER_TOPIC",
    "SubscriptionRecord",
    "event_bus_scope",
    "get_event_bus",
    "reset_event_bus",
    "set_event_bus",
]
