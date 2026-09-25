"""
Wake word detection package for Sam.
"""

from wakeword.base import WakeDetector
from wakeword.speaker_verifier import SpeakerWakeVerifier
from wakeword.openwakeword_detector import OpenWakeWordDetector
from wakeword.engine import (
    WakeWordEngine,
    SamWakeWordEngine,
    is_confirmed_wake_phrase,
    is_hey_sam_match,
)
from wakeword.detector import WakeWordDetector

__all__ = [
    "WakeDetector",
    "SpeakerWakeVerifier",
    "OpenWakeWordDetector",
    "WakeWordEngine",
    "SamWakeWordEngine",
    "WakeWordDetector",
    "is_confirmed_wake_phrase",
    "is_hey_sam_match",
]
