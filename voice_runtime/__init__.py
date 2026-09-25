"""
Voice Runtime package for Sam AI Assistant.

Provides clean hardware boundaries for audio output, microphone input,
speech synthesis (TTS), and speech recognition (STT).
"""

from voice_runtime.runtime_state import TTSState, SpeechInputState, AudioDeviceStatus
from voice_runtime.audio_output import AudioOutput
from voice_runtime.audio_runtime import AudioRuntime, get_audio_runtime
from voice_runtime.pipeline import (
    VoicePipeline,
    LocalVoicePipeline,
    CloudVoicePipeline,
    VoicePipelineError,
    CloudVoicePipelineError,
    create_voice_pipeline,
    get_active_voice_pipeline,
)

__all__ = [
    "TTSState",
    "SpeechInputState",
    "AudioDeviceStatus",
    "AudioOutput",
    "AudioRuntime",
    "get_audio_runtime",
    "VoicePipeline",
    "LocalVoicePipeline",
    "CloudVoicePipeline",
    "VoicePipelineError",
    "CloudVoicePipelineError",
    "create_voice_pipeline",
    "get_active_voice_pipeline",
]

