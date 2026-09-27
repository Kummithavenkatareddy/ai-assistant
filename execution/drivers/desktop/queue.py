"""
Canonical Automation Queue module for Sam V2.
Migrated to execution/drivers/desktop/queue.py during Phase E6.
Provides sequential execution queue with priority support, pause, resume, cancellation, and timeouts.
"""

import queue
import threading
import time
from typing import Any, Optional
import logging

logger = logging.getLogger(__name__)


class AutomationQueue:
    """Thread-safe queue managing sequential execution of desktop automation steps."""

    def __init__(self):
        # PriorityQueue stores tuples: (priority, counter, task)
        self._queue = queue.PriorityQueue()
        self._lock = threading.Lock()
        self._counter = 0

        self.is_paused = False
        self.is_running = False
        self._stop_event = threading.Event()

    def clear(self) -> None:
        """Empties all pending items in the queue."""
        with self._lock:
            while not self._queue.empty():
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    break
            self._counter = 0
            logger.info("[AutomationQueue] Queue cleared")

    def enqueue(self, task: Any, priority: int = 10) -> None:
        """Appends a task with priority (lower priority values executed first)."""
        with self._lock:
            self._counter += 1
            self._queue.put((priority, self._counter, task))
            logger.debug(f"[AutomationQueue] Enqueued task: {task} (priority={priority})")

    def pause(self) -> None:
        """Pauses processing of the queue."""
        with self._lock:
            self.is_paused = True
            logger.info("[AutomationQueue] Queue execution paused")

    def resume(self) -> None:
        """Resumes processing of the queue."""
        with self._lock:
            self.is_paused = False
            logger.info("[AutomationQueue] Queue execution resumed")

    def stop(self) -> None:
        """Stops processing and cancels execution loop."""
        self._stop_event.set()
        self.clear()
        self.is_running = False

    def next_task(self, timeout_sec: float = 0.5) -> Optional[Any]:
        """Retrieves the next task from the priority queue."""
        while not self._stop_event.is_set():
            with self._lock:
                if self.is_paused:
                    time.sleep(0.1)
                    continue
            try:
                # Wait for task
                priority, counter, task = self._queue.get(timeout=timeout_sec)
                return task
            except queue.Empty:
                return None
        return None

    @property
    def size(self) -> int:
        return self._queue.qsize()


__all__ = ["AutomationQueue"]
