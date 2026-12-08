"""
TTS Service Adapter for Sam.

Provides thread-safe access to TTSRuntime and AudioRuntime for all backend callers.
Retains backward-compatible methods so ExecutiveAgent, TaskScheduler, and speak.py
route cleanly through the single production TTS runtime.
"""

import threading
from typing import Optional
from logs.logger import logger
from interaction.voice.tts import get_tts_runtime, TTSRuntime
from interaction.voice.runtime_state import TTSState

# Compatibility alias for legacy tests
TTSWorkerThread = threading.Thread


class TTSService:
    """
    Adapter facade delegating to the single production TTSRuntime.
    """

    def __init__(self):
        self._runtime = get_tts_runtime()
        self._barge_in_enabled: bool = True

    @property
    def runtime(self) -> TTSRuntime:
        if not self._runtime._running or not self._runtime._worker_thread.is_alive():
            self._runtime = get_tts_runtime()
        return self._runtime

    @property
    def worker(self):
        """Compatibility property exposing the underlying persistent worker thread."""
        return self.runtime._worker_thread

    def speak(
        self,
        text: str,
        request_id: Optional[str] = None,
        completed_event: Optional[threading.Event] = None,
        interrupt: bool = False,
        session_id: Optional[str] = None,
        turn_id: Optional[str] = None,
        response_generation: Optional[int] = None,
    ) -> str:
        """Enqueue speech task through TTSRuntime."""
        return self.runtime.speak(
            text=text,
            request_id=request_id,
            completed_event=completed_event,
            interrupt=interrupt,
            session_id=session_id,
            turn_id=turn_id,
            response_generation=response_generation,
        )

    def is_speaking(self) -> bool:
        """Returns True if TTSRuntime is actively synthesizing or playing."""
        return self.runtime.is_speaking()

    def get_state(self) -> str:
        """Returns current string status of TTSRuntime (e.g. IDLE, PLAYING, etc.)."""
        return self.runtime.get_state().value

    def set_barge_in_enabled(self, enabled: bool) -> None:
        self._barge_in_enabled = enabled
        logger.info(f"[TTSService] barge_in_enabled set to {enabled}")

    def is_barge_in_enabled(self) -> bool:
        return self._barge_in_enabled

    def is_playback_active(self) -> bool:
        """Returns True strictly when hardware is actively outputting speech."""
        return self.runtime.get_state() in (TTSState.PLAYING, TTSState.DRAINING)

    def interrupt(
        self,
        request_id: Optional[str] = None,
        source: str = "direct",
        session_id: Optional[str] = None,
        turn_id: Optional[str] = None,
        response_generation: Optional[int] = None,
    ) -> None:
        """Interrupt active speech immediately and flush remaining queue."""
        if source == "barge_in" and not self._barge_in_enabled:
            logger.info("[TTSService] Interruption rejected: barge_in is disabled.")
            return

        import traceback
        caller_stack = traceback.extract_stack(limit=4)
        caller_info = f"{caller_stack[-2].filename}:{caller_stack[-2].lineno}:{caller_stack[-2].name}" if len(caller_stack) >= 2 else "unknown"
        logger.info(
            f"[TTSService] Interruption requested (req_id={request_id}, session_id={session_id}, "
            f"turn_id={turn_id}, gen={response_generation}). caller_thread={threading.current_thread().name} "
            f"source={source} caller={caller_info}"
        )
        self.runtime.stop(
            request_id=request_id,
            session_id=session_id,
            turn_id=turn_id,
            response_generation=response_generation,
        )

    def cancel(self) -> None:
        self.interrupt(source="cancel")

    def is_speaking_or_queued(self) -> bool:
        """Returns True if worker is speaking or tasks remain in queue."""
        return self.runtime.is_speaking_or_queued()

    def is_speaking_or_cooldown(self, cooldown_sec: float = 0.3) -> bool:
        """Returns True if worker is speaking, tasks remain in queue, or cooldown has not elapsed."""
        return self.runtime.is_speaking_or_cooldown(cooldown_sec)

    def stop(self) -> None:
        """Stop worker thread gracefully."""
        self.runtime.shutdown()


_tts_service_instance: Optional[TTSService] = None
_service_lock = threading.Lock()


def get_tts_service() -> TTSService:
    global _tts_service_instance
    if _tts_service_instance is None:
        with _service_lock:
            if _tts_service_instance is None:
                _tts_service_instance = TTSService()
    return _tts_service_instance


def reset_tts_service() -> None:
    """Resets cached TTSService facade cleanly for shutdown and test isolation."""
    global _tts_service_instance
    with _service_lock:
        _tts_service_instance = None


__all__ = ["TTSService", "TTSWorkerThread", "get_tts_service", "reset_tts_service"]
