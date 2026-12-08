"""Canonical Voice Interaction & Coordination Package for SAM (Phase 9R-C7)."""

from interaction.voice.events import VoiceInputEvent
from interaction.voice.runtime_state import TTSState, SpeechInputState, AudioDeviceStatus
from interaction.voice.session import (
    ConversationSession,
    ConversationSessionState,
    get_conversation_session,
    reset_conversation_session,
)
from interaction.voice.turn_manager import (
    TurnManager,
    VoiceSessionManager,
    VoiceSessionState,
    get_voice_session_manager,
    reset_voice_session_manager,
)
from interaction.voice.tts import (
    TTSRuntime,
    get_tts_runtime,
    reset_tts_runtime,
    register_audio_egress_handler,
    clear_audio_egress_handler,
    audio_egress_scope,
)
from interaction.voice.speak import interrupt_speech, cancel_speech, replace_speech
from interaction.voice.listen import listen_quick, cancel_listening, reset_cancel_listening
from interaction.voice.speech_gate import (
    IntentionalSpeechGate,
    IntentionalSpeechResult,
    SpeechCategory,
    SpeechDecision,
    get_intentional_speech_gate,
)
from interaction.voice.quality_gate import TranscriptQualityGate


def reset_voice_singletons() -> None:
    """Stops and resets voice runtime singletons cleanly for shutdown and test isolation."""
    reset_conversation_session()
    reset_voice_session_manager()
    reset_tts_runtime()
    try:
        from services.tts_service import reset_tts_service  # noqa: PLC0415
        reset_tts_service()
    except Exception:
        pass


__all__ = [
    "VoiceInputEvent",
    "TTSState",
    "SpeechInputState",
    "AudioDeviceStatus",
    "ConversationSession",
    "ConversationSessionState",
    "get_conversation_session",
    "reset_conversation_session",
    "TurnManager",
    "VoiceSessionManager",
    "VoiceSessionState",
    "get_voice_session_manager",
    "reset_voice_session_manager",
    "TTSRuntime",
    "get_tts_runtime",
    "reset_tts_runtime",
    "register_audio_egress_handler",
    "clear_audio_egress_handler",
    "audio_egress_scope",
    "interrupt_speech",
    "cancel_speech",
    "replace_speech",
    "listen_quick",
    "cancel_listening",
    "reset_cancel_listening",
    "IntentionalSpeechGate",
    "IntentionalSpeechResult",
    "SpeechCategory",
    "SpeechDecision",
    "get_intentional_speech_gate",
    "TranscriptQualityGate",
    "reset_voice_singletons",
]
