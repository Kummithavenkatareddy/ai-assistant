"""
Bounded Concurrency & Cooperative Cancellation Runner for Sam V2 Agents.

Replaces ad-hoc per-call ThreadPoolExecutor creation across MainAgent,
PlannerAgent, and ExecutionAgent with an explicitly owned, bounded worker pool:
- Fixed bounded worker pool (``max_workers``) and bounded in-flight semaphore
  (``max_in_flight``) preventing thread accumulation if slow/stalled provider
  calls time out.
- Pre-flight and post-wait cooperative cancellation via ``CancellationToken``
  callbacks waking waiters immediately without polling sleeps.
- Safe late-result discard: if a timed-out or cancelled callable resolves
  later in its background thread, its result is dropped and never mutates
  task state or triggers tool dispatch.
- Honest thread semantics: Python threads cannot be forcibly killed by
  ``Future.cancel()``; blocked provider threads remain accounted in
  ``active_in_flight`` until they unwind, while new calls fail fast once
  capacity is saturated.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import Future, ThreadPoolExecutor
import contextvars
import threading
import time
from typing import Any, Callable, Optional, TypeVar

from core.cancellation.token import CancellationError
from logs.logger import logger

T = TypeVar("T")


class AgentCapacityExceededError(TimeoutError):
    """Raised when bounded in-flight agent concurrency capacity is exhausted."""


class BoundedAgentCallRunner:
    """Bounded worker pool and cooperative wait barrier for synchronous agent calls."""

    def __init__(
        self,
        max_workers: int = 4,
        max_in_flight: int = 8,
        interactive_reserved_slots: Optional[int] = None,
    ) -> None:
        self.max_workers = max(1, int(max_workers))
        self.max_in_flight = max(self.max_workers, int(max_in_flight))
        default_reserved = 2 if self.max_in_flight >= 6 else 0
        raw_reserved = default_reserved if interactive_reserved_slots is None else int(interactive_reserved_slots)
        self.interactive_reserved_slots = max(0, min(self.max_in_flight - 1, raw_reserved))
        self._lock = threading.RLock()
        self._semaphore = threading.BoundedSemaphore(self.max_in_flight)
        self._background_limit = max(1, self.max_in_flight - self.interactive_reserved_slots)
        self._background_semaphore = threading.BoundedSemaphore(self._background_limit)
        self._executor = ThreadPoolExecutor(
            max_workers=self.max_workers,
            thread_name_prefix="sam-agent-call",
        )
        self._active_in_flight = 0
        self._background_in_flight = 0
        self._interactive_in_flight = 0
        self._stale_timed_out_count = 0
        self._late_discarded_count = 0
        self._shutdown = False

    @property
    def active_in_flight(self) -> int:
        with self._lock:
            return self._active_in_flight

    @property
    def stale_timed_out_count(self) -> int:
        with self._lock:
            return self._stale_timed_out_count

    @property
    def late_discarded_count(self) -> int:
        with self._lock:
            return self._late_discarded_count

    @property
    def is_shutdown(self) -> bool:
        with self._lock:
            return self._shutdown

    def run_sync(
        self,
        fn: Callable[[], T],
        *,
        timeout_s: float = 30.0,
        cancellation_token: Optional[Any] = None,
        operation_name: str = "agent_call",
        priority: Optional[str] = None,
    ) -> T:
        """Executes ``fn`` in a bounded pool with cooperative cancellation, timeout, and interactive priority."""
        if cancellation_token is not None and getattr(cancellation_token, "is_cancelled", False):
            reason = getattr(cancellation_token, "cancellation_reason", "") or "Cancelled before model invocation"
            raise CancellationError(f"{operation_name} cancelled: {reason}")

        with self._lock:
            if self._shutdown:
                raise RuntimeError(f"BoundedAgentCallRunner is shut down (cannot run {operation_name})")

        norm_priority = (priority or ("interactive" if operation_name.startswith("MainAgent") else "background")).strip().lower()
        is_interactive = norm_priority == "interactive"

        effective_timeout = max(0.05, float(timeout_s or 30.0))
        wait_cap = min(0.2, effective_timeout)
        bg_acquired = False
        if not is_interactive:
            bg_acquired = self._background_semaphore.acquire(blocking=True, timeout=wait_cap)
            if not bg_acquired:
                raise AgentCapacityExceededError(
                    f"Background agent concurrency reserved capacity reached "
                    f"({self._background_limit} background / {self.max_in_flight} total) for '{operation_name}'"
                )

        acquired = self._semaphore.acquire(blocking=True, timeout=wait_cap)
        if not acquired:
            if bg_acquired:
                self._background_semaphore.release()
            raise AgentCapacityExceededError(
                f"Agent concurrency capacity exhausted ({self.max_in_flight} in-flight) for '{operation_name}'"
            )

        wake_event = threading.Event()
        expired_or_cancelled = threading.Event()
        outcome: dict[str, Any] = {}

        if cancellation_token is not None and hasattr(cancellation_token, "register_callback"):
            try:
                cancellation_token.register_callback(lambda _reason: _on_cancel())
            except Exception:
                pass

        def _on_cancel() -> None:
            expired_or_cancelled.set()
            wake_event.set()

        def _worker_wrapper() -> None:
            with self._lock:
                self._active_in_flight += 1
                if is_interactive:
                    self._interactive_in_flight += 1
                else:
                    self._background_in_flight += 1
            try:
                if expired_or_cancelled.is_set() or (
                    cancellation_token is not None and getattr(cancellation_token, "is_cancelled", False)
                ):
                    expired_or_cancelled.set()
                    return
                res = fn()
                if expired_or_cancelled.is_set() or (
                    cancellation_token is not None and getattr(cancellation_token, "is_cancelled", False)
                ):
                    with self._lock:
                        self._late_discarded_count += 1
                    logger.debug(f"[AgentConcurrency] Discarded late result for '{operation_name}'.")
                    return
                outcome["value"] = res
            except BaseException as exc:
                if not expired_or_cancelled.is_set():
                    outcome["error"] = exc
                else:
                    with self._lock:
                        self._late_discarded_count += 1
            finally:
                with self._lock:
                    self._active_in_flight = max(0, self._active_in_flight - 1)
                    if is_interactive:
                        self._interactive_in_flight = max(0, self._interactive_in_flight - 1)
                    else:
                        self._background_in_flight = max(0, self._background_in_flight - 1)
                self._semaphore.release()
                if bg_acquired:
                    self._background_semaphore.release()
                wake_event.set()

        try:
            ctx = contextvars.copy_context()
            future: Future = self._executor.submit(ctx.run, _worker_wrapper)
        except Exception:
            self._semaphore.release()
            if bg_acquired:
                self._background_semaphore.release()
            raise

        finished = wake_event.wait(timeout=effective_timeout)
        if not finished:
            expired_or_cancelled.set()
            future.cancel()  # Prevents queued execution; does not kill an already-running thread
            with self._lock:
                self._stale_timed_out_count += 1
            raise TimeoutError(f"{operation_name} timed out after {effective_timeout:.2f}s")

        if expired_or_cancelled.is_set() or (
            cancellation_token is not None and getattr(cancellation_token, "is_cancelled", False)
        ):
            expired_or_cancelled.set()
            reason = (
                getattr(cancellation_token, "cancellation_reason", "")
                or "Cancelled during execution"
            )
            raise CancellationError(f"{operation_name} cancelled: {reason}")

        if "error" in outcome:
            raise outcome["error"]

        if "value" not in outcome:
            raise CancellationError(f"{operation_name} finished without producing a usable result")

        return outcome["value"]

    def run_coro_sync(
        self,
        coro_factory: Callable[[], Any],
        *,
        timeout_s: float = 30.0,
        cancellation_token: Optional[Any] = None,
        operation_name: str = "agent_coro",
        priority: Optional[str] = None,
    ) -> Any:
        """Runs an async coroutine safely from synchronous callers without unbounded executors."""
        if cancellation_token is not None and getattr(cancellation_token, "is_cancelled", False):
            reason = getattr(cancellation_token, "cancellation_reason", "") or "Cancelled before coroutine launch"
            raise CancellationError(f"{operation_name} cancelled: {reason}")

        try:
            asyncio.get_running_loop()
            loop_running = True
        except RuntimeError:
            loop_running = False

        if not loop_running:
            return asyncio.run(coro_factory())

        return self.run_sync(
            lambda: asyncio.run(coro_factory()),
            timeout_s=timeout_s,
            cancellation_token=cancellation_token,
            operation_name=operation_name,
            priority=priority,
        )

    def shutdown(self, wait: bool = False, cancel_futures: bool = True) -> None:
        """Shuts down the bounded executor cleanly."""
        with self._lock:
            self._shutdown = True
            ex = self._executor
        ex.shutdown(wait=wait, cancel_futures=cancel_futures)


_RUNNER_LOCK = threading.Lock()
_DEFAULT_AGENT_RUNNER: Optional[BoundedAgentCallRunner] = None


def get_agent_call_runner() -> BoundedAgentCallRunner:
    """Returns the canonical process-wide BoundedAgentCallRunner."""
    global _DEFAULT_AGENT_RUNNER
    with _RUNNER_LOCK:
        if _DEFAULT_AGENT_RUNNER is None or _DEFAULT_AGENT_RUNNER.is_shutdown:
            _DEFAULT_AGENT_RUNNER = BoundedAgentCallRunner()
        return _DEFAULT_AGENT_RUNNER


def set_agent_call_runner(runner: Optional[BoundedAgentCallRunner]) -> None:
    """Overrides or clears the canonical agent concurrency runner (for testing)."""
    global _DEFAULT_AGENT_RUNNER
    with _RUNNER_LOCK:
        _DEFAULT_AGENT_RUNNER = runner


def reset_agent_call_runner(*, wait: bool = False) -> None:
    """Shuts down and clears the canonical agent concurrency runner."""
    global _DEFAULT_AGENT_RUNNER
    with _RUNNER_LOCK:
        if _DEFAULT_AGENT_RUNNER is not None:
            try:
                _DEFAULT_AGENT_RUNNER.shutdown(wait=wait, cancel_futures=True)
            except Exception:
                pass
            _DEFAULT_AGENT_RUNNER = None


__all__ = [
    "AgentCapacityExceededError",
    "BoundedAgentCallRunner",
    "get_agent_call_runner",
    "set_agent_call_runner",
    "reset_agent_call_runner",
]
