"""
Speech detector re-export module.

Exposes WakeWordDetector and audio lock helpers for speech detection.
"""

from wakeword.detector import WakeWordDetector, SAMPLE_RATE, CHANNELS, SAMPLE_WIDTH
from speech.audio_lock import acquire_microphone, release_microphone_lock, is_microphone_locked

__all__ = [
    "WakeWordDetector",
    "SAMPLE_RATE",
    "CHANNELS",
    "SAMPLE_WIDTH",
    "acquire_microphone",
    "release_microphone_lock",
    "is_microphone_locked",
]
