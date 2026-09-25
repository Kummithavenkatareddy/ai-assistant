"""
Selectable Voice Pipeline Architecture for Sam (Re-export Facade).

Re-exports core voice pipeline abstractions and implementations from their dedicated modules:
- voice_runtime/voice_pipeline.py: Common VoicePipeline, VoiceInputProvider, VoiceOutputProvider contracts
- voice_runtime/events.py: VoiceInputEvent
- voice_runtime/cloud_voice.py: CloudVoicePipeline (Gemini Live)
- voice_runtime/local_voice.py: LocalVoicePipeline (Faster-Whisper + Kokoro)
- voice_runtime/sarvam_voice.py: SarvamVoicePipeline (Sarvam STT + Streaming TTS)
- voice_runtime/pipeline_factory.py: Pipeline factory
"""

from voice_runtime.events import VoiceInputEvent
from voice_runtime.voice_pipeline import (
    VoicePipeline,
    VoiceInputProvider,
    VoiceOutputProvider,
    VoiceProvider,
    VoicePipelineError,
    CloudVoicePipelineError,
)
from voice_runtime.cloud_voice import CloudVoicePipeline, FakeGeminiClient, FakeGeminiLiveSession
from voice_runtime.local_voice import LocalVoicePipeline
from voice_runtime.sarvam_voice import SarvamVoicePipeline, FakeSarvamClient
from voice_runtime.pipeline_factory import (
    create_voice_pipeline,
    get_active_voice_pipeline,
    set_active_voice_pipeline,
)

__all__ = [
    "VoiceInputEvent",
    "VoicePipeline",
    "VoiceInputProvider",
    "VoiceOutputProvider",
    "VoiceProvider",
    "VoicePipelineError",
    "CloudVoicePipelineError",
    "CloudVoicePipeline",
    "LocalVoicePipeline",
    "SarvamVoicePipeline",
    "FakeGeminiClient",
    "FakeGeminiLiveSession",
    "FakeSarvamClient",
    "create_voice_pipeline",
    "get_active_voice_pipeline",
    "set_active_voice_pipeline",
]
