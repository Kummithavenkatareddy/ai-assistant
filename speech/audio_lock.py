"""
Global audio device lock.

Ensures that only one component (wake word detector OR manual listener)
owns the microphone at any given time. Prevents PyAudio stream conflicts
on Windows where multiple simultaneous opens on the same device can cause
corruption or silent failure.
"""

import threading
from contextlib import contextmanager

from logs.logger import logger

# Global lock protecting microphone access
audio_device_lock = threading.Lock()
_current_owner: str = "NONE"


@contextmanager
def acquire_microphone(owner: str, timeout: float = 10.0):
    """
    Context manager that acquires exclusive microphone access.

    Args:
        owner: Descriptive name of the component acquiring the lock
               (e.g., "SamWakeWordEngine", "GeminiVoiceSession", "VoiceSessionManager").
        timeout: Maximum seconds to wait for the lock.

    Raises:
        TimeoutError: If the lock cannot be acquired within the timeout.
    """
    global _current_owner
    logger.debug(f"[AudioLock] '{owner}' requesting microphone access...")
    acquired = audio_device_lock.acquire(timeout=timeout)
    if not acquired:
        logger.error(f"[AudioLock] '{owner}' FAILED to acquire microphone lock within {timeout}s (held by {_current_owner})")
        raise TimeoutError(
            f"Microphone is currently owned by {_current_owner}. "
            f"'{owner}' could not acquire access within {timeout}s."
        )
    _current_owner = owner
    logger.info(f"[MIC] OWNER={owner}")
    try:
        yield
    finally:
        if audio_device_lock.locked():
            try:
                _current_owner = "NONE"
                audio_device_lock.release()
                logger.info(f"[MIC] OWNER_RELEASED={owner}")
            except RuntimeError:
                pass


def acquire_microphone_lock(owner: str, timeout: float = 10.0) -> bool:
    """Acquires the microphone lock manually with ownership tracking."""
    global _current_owner
    logger.debug(f"[AudioLock] '{owner}' requesting microphone access...")
    acquired = audio_device_lock.acquire(timeout=timeout)
    if acquired:
        _current_owner = owner
        logger.info(f"[MIC] OWNER={owner}")
        return True
    logger.error(f"[AudioLock] '{owner}' FAILED to acquire microphone lock within {timeout}s (held by {_current_owner})")
    return False


def release_microphone_lock(owner: str = None) -> None:
    """Explicitly releases the global microphone lock if currently held."""
    global _current_owner
    if audio_device_lock.locked():
        prev_owner = owner or _current_owner
        _current_owner = "NONE"
        try:
            audio_device_lock.release()
            logger.info(f"[MIC] OWNER_RELEASED={prev_owner}")
        except RuntimeError:
            pass


def get_current_microphone_owner() -> str:
    """Returns the name of the component currently holding the microphone lock."""
    return _current_owner if audio_device_lock.locked() else "NONE"


def is_microphone_locked() -> bool:
    """Returns True if the microphone lock is currently held by any component."""
    return audio_device_lock.locked()


