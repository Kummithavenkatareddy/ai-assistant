"""
Runtime State Enums & Models for Voice Runtime.
"""

from enum import Enum
from dataclasses import dataclass
from typing import Optional


class TTSState(str, Enum):
    IDLE = "IDLE"
    QUEUED = "QUEUED"
    SYNTHESIZING = "SYNTHESIZING"
    PLAYBACK_STARTING = "PLAYBACK_STARTING"
    PLAYING = "PLAYING"
    DRAINING = "DRAINING"
    COMPLETED = "COMPLETED"
    INTERRUPTED = "INTERRUPTED"
    FAILED = "FAILED"


class SpeechInputState(str, Enum):
    IDLE = "IDLE"
    LISTENING = "LISTENING"
    CAPTURING = "CAPTURING"
    TRANSCRIBING = "TRANSCRIBING"
    SUPPRESSED = "SUPPRESSED"


@dataclass
class AudioDeviceStatus:
    device_index: int
    name: str
    host_api: str
    sample_rate: int
    channels: int
    is_active: bool = False
    is_pinned: bool = True
