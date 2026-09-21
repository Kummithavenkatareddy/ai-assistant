"""
TTS Service for Sam.
Provides persistent worker queue, female Kokoro TTS synthesis,
and instant barge-in interruption.
"""

import threading
import time
from typing import Optional
from logs.logger import logger
from speech.tts_engine import get_tts_engine, TextToSpeechEngine, KokoroTTS

# Compatibility class alias for tests/callers
TTSWorkerThread = threading.Thread


class TTSService:
    """
    Singleton TTS Service maintaining a persistent KokoroTTS worker
    and providing thread-safe speech execution and interruption APIs.
    """

    def __init__(self):
        self.engine = get_tts_engine()
        self.engine.start()

    @property
    def worker(self):
        return getattr(self.engine, "_worker_thread", None)

    @worker.setter
    def worker(self, val):
        pass

    def speak(self, text: str, completed_event: Optional[threading.Event] = None, interrupt: bool = False) -> None:
        """Enqueue a speech task."""
        if interrupt:
            self.interrupt()
        self.engine.start()
        self.engine.speak(text, completed_event)


    _barge_in_enabled: bool = True

    def set_barge_in_enabled(self, enabled: bool) -> None:
        self._barge_in_enabled = enabled
        logger.info(f"[TTSService] barge_in_enabled set to {enabled}")

    def is_barge_in_enabled(self) -> bool:
        return self._barge_in_enabled

    def is_playback_active(self) -> bool:
        """Returns True strictly when hardware PortAudio stream is actively outputting speech."""
        if hasattr(self.engine, "is_playback_active"):
            return self.engine.is_playback_active()
        return False

    def interrupt(self, source: str = "direct") -> None:
        """Interrupt active speech immediately and flush remaining queue."""
        if source == "barge_in" and not self._barge_in_enabled:
            logger.info("[TTSService] Interruption rejected: barge_in is disabled.")
            return

        import traceback
        caller_stack = traceback.extract_stack(limit=4)
        caller_info = f"{caller_stack[-2].filename}:{caller_stack[-2].lineno}:{caller_stack[-2].name}" if len(caller_stack) >= 2 else "unknown"
        logger.info(f"[TTSService] Interruption requested. caller_thread={threading.current_thread().name} source={source} caller={caller_info}")
        self.engine.cancel()

    def cancel(self) -> None:
        self.interrupt(source="cancel")

    def is_speaking_or_queued(self) -> bool:
        """Returns True if worker is speaking or tasks remain in queue."""
        return self.engine.is_speaking()

    def is_speaking_or_cooldown(self, cooldown_sec: float = 0.3) -> bool:
        """Returns True if worker is speaking, tasks remain in queue, or cooldown has not elapsed."""
        if hasattr(self.engine, "is_speaking_or_cooldown"):
            return self.engine.is_speaking_or_cooldown(cooldown_sec)
        return self.is_speaking_or_queued()

    def stop(self) -> None:
        """Stop worker thread gracefully."""
        self.engine.stop()


_tts_service_instance: Optional[TTSService] = None
_service_lock = threading.Lock()


def get_tts_service() -> TTSService:
    global _tts_service_instance
    if _tts_service_instance is None:
        with _service_lock:
            if _tts_service_instance is None:
                _tts_service_instance = TTSService()
    return _tts_service_instance

__all__ = ["TTSService", "TTSWorkerThread", "get_tts_service"]
