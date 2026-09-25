"""
Typed Event Definitions for Sam Desktop UI & Voice Runtime.

All events are clean data objects (dataclasses/dicts).
Never pass Qt widgets or hardware handles through events.
"""

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Any, Optional


class EventType(str, Enum):
    # Command lifecycle
    COMMAND_SUBMITTED = "COMMAND_SUBMITTED"
    COMMAND_STARTED = "COMMAND_STARTED"
    COMMAND_COMPLETED = "COMMAND_COMPLETED"
    COMMAND_FAILED = "COMMAND_FAILED"

    # Overall System State
    STATE_CHANGED = "STATE_CHANGED"

    # Listening / Microphone
    LISTENING_STARTED = "LISTENING_STARTED"
    LISTENING_STOPPED = "LISTENING_STOPPED"
    MIC_LEVEL = "MIC_LEVEL"

    # Wake Word
    WAKE_DETECTED = "WAKE_DETECTED"

    # TTS & Audio Playback Lifecycle
    TTS_QUEUED = "TTS_QUEUED"
    TTS_STARTED = "TTS_STARTED"
    TTS_PLAYING = "TTS_PLAYING"
    TTS_DRAINING = "TTS_DRAINING"
    TTS_COMPLETED = "TTS_COMPLETED"
    TTS_FAILED = "TTS_FAILED"
    TTS_INTERRUPTED = "TTS_INTERRUPTED"

    # Task Scheduler Lifecycle
    TASK_QUEUED = "TASK_QUEUED"
    TASK_PLANNING = "TASK_PLANNING"
    TASK_EXECUTING = "TASK_EXECUTING"
    TASK_WAITING = "TASK_WAITING"
    TASK_STARTED = "TASK_STARTED"
    TASK_COMPLETED = "TASK_COMPLETED"
    TASK_FAILED = "TASK_FAILED"
    TASK_CANCELLED = "TASK_CANCELLED"

    # Confirmation
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"
    CONFIRMATION_RESOLVED = "CONFIRMATION_RESOLVED"

    # Hardware & System
    AUDIO_DEVICE_CHANGED = "AUDIO_DEVICE_CHANGED"
    SYSTEM_STATUS_CHANGED = "SYSTEM_STATUS_CHANGED"

    # Section 33 Structured Lifecycle Events
    VOICE_STATE = "VOICE_STATE"
    GEMINI_SESSION_STATE = "GEMINI_SESSION_STATE"
    AGENT_STATE = "AGENT_STATE"
    TASK_CREATED = "TASK_CREATED"
    TOOL_STARTED = "TOOL_STARTED"
    TOOL_COMPLETED = "TOOL_COMPLETED"
    VERIFICATION = "VERIFICATION"
    MODEL_STATE = "MODEL_STATE"
    RESOURCE_UPDATE = "RESOURCE_UPDATE"
    LLM_PROVIDER = "LLM_PROVIDER"
    VOICE_PROVIDER = "VOICE_PROVIDER"


@dataclass
class UIEvent:
    event_type: str
    data: Dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def __getitem__(self, key: str) -> Any:
        return self.data[key]
