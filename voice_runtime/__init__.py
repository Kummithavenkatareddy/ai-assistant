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

from voice_runtime.audio_input_runtime import AudioInputRuntime, get_audio_input_runtime
from voice_runtime.stt_provider import STTProvider, LocalSTT, SarvamSTT, STTRouter
from voice_runtime.conversation_session import (
    ConversationSession,
    ConversationSessionState,
    get_conversation_session,
)

__all__ = [
    "TTSState",
    "SpeechInputState",
    "AudioDeviceStatus",
    "AudioOutput",
    "AudioRuntime",
    "get_audio_runtime",
    "AudioInputRuntime",
    "get_audio_input_runtime",
    "STTProvider",
    "LocalSTT",
    "SarvamSTT",
    "STTRouter",
    "ConversationSession",
    "ConversationSessionState",
    "get_conversation_session",
    "VoicePipeline",
    "LocalVoicePipeline",
    "CloudVoicePipeline",
    "VoicePipelineError",
    "CloudVoicePipelineError",
    "create_voice_pipeline",
    "get_active_voice_pipeline",
]

