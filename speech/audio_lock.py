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


@contextmanager
def acquire_microphone(owner: str, timeout: float = 10.0):
    """
    Context manager that acquires exclusive microphone access.

    Args:
        owner: Descriptive name of the component acquiring the lock
               (e.g., "WakeWordDetector", "SpeechListener").
        timeout: Maximum seconds to wait for the lock.

    Raises:
        TimeoutError: If the lock cannot be acquired within the timeout.
    """
    logger.debug(f"[AudioLock] '{owner}' requesting microphone access...")
    acquired = audio_device_lock.acquire(timeout=timeout)
    if not acquired:
        logger.error(f"[AudioLock] '{owner}' FAILED to acquire microphone lock within {timeout}s")
        raise TimeoutError(
            f"Microphone is currently owned by another component. "
            f"'{owner}' could not acquire access within {timeout}s."
        )
    logger.info(f"[AudioLock] '{owner}' acquired microphone access.")
    try:
        yield
    finally:
        audio_device_lock.release()
        logger.info(f"[AudioLock] '{owner}' released microphone access.")
