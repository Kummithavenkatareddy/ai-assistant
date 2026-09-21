"""
Voice Runtime package for Sam AI Assistant.

Provides clean hardware boundaries for audio output, microphone input,
speech synthesis (TTS), and speech recognition (STT).
"""

from voice_runtime.runtime_state import TTSState, SpeechInputState, AudioDeviceStatus
from voice_runtime.audio_output import AudioOutput
from voice_runtime.audio_runtime import AudioRuntime, get_audio_runtime

__all__ = [
    "TTSState",
    "SpeechInputState",
    "AudioDeviceStatus",
    "AudioOutput",
    "AudioRuntime",
    "get_audio_runtime",
]
