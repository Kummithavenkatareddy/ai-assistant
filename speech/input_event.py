import queue
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional, Dict, Any

from logs.logger import logger


@dataclass
class UserInputEvent:
    """
    Immutable structured input event representing a single accepted user utterance or text command.
    """
    input_id: str = field(default_factory=lambda: f"in_{uuid.uuid4().hex[:8]}")
    request_id: str = field(default_factory=lambda: f"req_{uuid.uuid4().hex[:8]}")
    source: str = "VOICE"  # VOICE | TEXT
    text: str = ""
    timestamp: float = field(default_factory=time.time)
    activation: str = "WAKE_WORD"  # WAKE_WORD | FOLLOW_UP | UI
    confidence: Optional[float] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    is_interrupt: bool = False

    def __lt__(self, other: "UserInputEvent") -> bool:
        # High priority (interrupts) come first, then earlier timestamps
        if self.is_interrupt != other.is_interrupt:
            return self.is_interrupt > other.is_interrupt
        return self.timestamp < other.timestamp


class UserInputQueue:
    """
    Thread-safe bounded queue separating the voice/input pipeline (PRODUCER)
    from reasoning and execution (CONSUMER).
    """

    def __init__(self, maxsize: int = 50) -> None:
        self._queue = queue.PriorityQueue(maxsize=maxsize)
        self._sequence_counter = 0

    def put(self, event: UserInputEvent, block: bool = True, timeout: Optional[float] = None) -> None:
        """Enqueues a user input event."""
        logger.info(f"[InputQueue] Enqueued input_id={event.input_id} request_id={event.request_id} | source={event.source} | text='{event.text}' | interrupt={event.is_interrupt}")
        self._queue.put(event, block=block, timeout=timeout)

    def put_interrupt(self, event: UserInputEvent) -> None:
        """Pushes a high-priority interrupt event to the front of the queue."""
        event.is_interrupt = True
        logger.info(f"[InputQueue] Enqueued HIGH-PRIORITY INTERRUPT input_id={event.input_id} | text='{event.text}'")
        self.put(event, block=False)

    def get(self, block: bool = True, timeout: Optional[float] = None) -> UserInputEvent:
        """Dequeues the next user input event."""
        return self._queue.get(block=block, timeout=timeout)

    def empty(self) -> bool:
        return self._queue.empty()

    def size(self) -> int:
        return self._queue.qsize()

    def clear(self) -> None:
        """Flushes all pending input events."""
        with self._queue.mutex:
            self._queue.queue.clear()
        logger.info("[InputQueue] Queue cleared.")


# Singleton queue instance
_global_input_queue: Optional[UserInputQueue] = None


def get_input_queue() -> UserInputQueue:
    global _global_input_queue
    if _global_input_queue is None:
        _global_input_queue = UserInputQueue()
    return _global_input_queue
