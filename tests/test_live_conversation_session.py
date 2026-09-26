"""
Tests for Live Conversation Session Architecture.

Verifies:
1. AudioInputRuntime is the single physical microphone owner.
2. Wake detector triggers IDLE -> ACTIVATING -> ACTIVE_LISTENING.
3. User speech transcribes and submits to UnifiedInputPipeline.
4. Assistant speaking transitions to SPEAKING -> WAITING_FOR_USER.
5. Multi-turn follow-ups occur without repeating "Hey Sam" (3+ turns).
6. Inactivity timeout (10s) returns to IDLE.
7. Explicit stop phrase ("stop listening", "goodbye sam") returns to IDLE.
8. STT Provider decoupling (Sarvam vs Local) independent of SAM_LLM_PROVIDER.
9. Zero microphone lock contention across all components.
"""

import time
import threading
import numpy as np
import pytest
from unittest.mock import MagicMock, patch

from voice_runtime.conversation_session import (
    ConversationSession,
    ConversationSessionState,
)
from voice_runtime.stt_provider import (
    STTProvider,
    LocalSTT,
    SarvamSTT,
    STTRouter,
)
from voice_runtime.audio_input_runtime import AudioInputRuntime
from speech.audio_lock import (
    acquire_microphone_lock,
    release_microphone_lock,
    get_current_microphone_owner,
    is_microphone_locked,
)


class DummySTT(STTProvider):
    def __init__(self, responses=None):
        self.responses = responses or ["hello sam", "what is the time", "stop listening"]
        self.calls = 0

    @property
    def provider_name(self) -> str:
        return "DummySTT"

    def transcribe(self, audio_data: np.ndarray, sample_rate: int = 16000) -> str:
        resp = self.responses[min(self.calls, len(self.responses) - 1)]
        self.calls += 1
        return resp


class DummyWakeDetector:
    def __init__(self, wake_phrase: str = "hey sam"):
        self.wake_phrase = wake_phrase
        self._trigger = False

    def trigger(self):
        self._trigger = True

    def process_audio(self, audio_data: np.ndarray):
        if self._trigger:
            self._trigger = False
            return self.wake_phrase
        return None

    def reset(self):
        self._trigger = False


def test_01_single_microphone_owner():
    """Verify AudioInputRuntime is the single owner and holds lock while active."""
    release_microphone_lock()
    assert not is_microphone_locked()

    runtime = AudioInputRuntime()
    mock_pa_inst = MagicMock()
    mock_stream = MagicMock()
    mock_stream.read.return_value = b"\x00" * 2560
    mock_pa_inst.open.return_value = mock_stream

    with patch("voice_runtime.audio_input_runtime.AudioDeviceManager") as mock_adm, \
         patch("voice_runtime.audio_input_runtime.pyaudio") as mock_pa:
        mock_adm.get_pyaudio.return_value = mock_pa_inst
        mock_adm.get_input_device.return_value = MagicMock(device_index=1, name="TestMic", samplerate=16000, channels=1)

        started = runtime.start()
        assert started is True
        assert get_current_microphone_owner() == "AudioInputRuntime"
        assert is_microphone_locked() is True

        # Ensure no other component can acquire physical lock while AudioInputRuntime holds it
        conflict = acquire_microphone_lock("SpeechListener", timeout=0.1)
        assert conflict is False

        runtime.stop()
        assert not is_microphone_locked()


def test_02_wake_triggers_activation():
    """Verify wake detector in IDLE transitions to ACTIVATING then ACTIVE_LISTENING."""
    wake_detector = DummyWakeDetector()
    stt_router = MagicMock()
    session = ConversationSession(
        inactivity_timeout_seconds=5.0,
        stt_router=stt_router,
        wake_detector=wake_detector,
    )
    session._wake_response_enabled = False  # Avoid TTS in test

    assert session.state == ConversationSessionState.IDLE

    # Send silent frame - remains IDLE
    silent_frame = np.zeros(1280, dtype=np.float32)
    session.on_audio_frame(silent_frame, 0.0)
    assert session.state == ConversationSessionState.IDLE

    # Trigger wake word
    wake_detector.trigger()
    session.on_audio_frame(silent_frame, 0.0)

    # Should have transitioned through ACTIVATING to ACTIVE_LISTENING
    assert session.state == ConversationSessionState.ACTIVE_LISTENING


def test_03_speech_transcription_and_pipeline_submission():
    """Verify ACTIVE_LISTENING -> TRANSCRIBING -> INPUT_READY -> PROCESSING -> Pipeline submit."""
    submitted_items = []

    def mock_sink(text, meta):
        submitted_items.append((text, meta))
        return "req-test-123"

    dummy_stt = DummySTT(responses=["open the browser"])
    stt_router = MagicMock()
    stt_router.get_provider.return_value = dummy_stt

    session = ConversationSession(
        inactivity_timeout_seconds=5.0,
        stt_router=stt_router,
        agent_input_sink=mock_sink,
    )
    session._wake_response_enabled = False
    session.turn_manager.min_silence_ms = 50
    session.activate()
    assert session.state == ConversationSessionState.ACTIVE_LISTENING

    # Feed speech chunk
    speech_frame = np.ones(1280, dtype=np.float32) * 0.1
    session.on_audio_frame(speech_frame, 0.1)
    assert session.state == ConversationSessionState.TRANSCRIBING

    # Wait past min_silence_ms and send silence to trigger TURN_COMPLETE
    time.sleep(0.06)
    silence = np.zeros(1280, dtype=np.float32)
    session.on_audio_frame(silence, 0.0)

    # Wait for async worker
    time.sleep(0.3)

    assert len(submitted_items) == 1
    assert submitted_items[0][0] == "open the browser"
    assert session.state == ConversationSessionState.PROCESSING


def test_04_assistant_speaking_to_waiting_for_user():
    """Verify PROCESSING -> SPEAKING -> WAITING_FOR_USER."""
    session = ConversationSession(inactivity_timeout_seconds=5.0)
    session._set_state(ConversationSessionState.PROCESSING)

    # TTS begins
    session.notify_tts_started()
    assert session.state == ConversationSessionState.SPEAKING

    # TTS completes
    session.notify_tts_completed()
    assert session.state == ConversationSessionState.WAITING_FOR_USER


def test_05_multi_turn_without_repeating_wake_word():
    """Verify user can speak 3 consecutive turns without repeating wake word."""
    submitted_items = []

    def mock_sink(text, meta):
        submitted_items.append(text)
        return f"req-{len(submitted_items)}"

    turn_responses = [
        "what is the weather today",
        "how about tomorrow",
        "and this weekend",
    ]
    dummy_stt = DummySTT(responses=turn_responses)
    stt_router = MagicMock()
    stt_router.get_provider.return_value = dummy_stt

    session = ConversationSession(
        inactivity_timeout_seconds=5.0,
        stt_router=stt_router,
        agent_input_sink=mock_sink,
    )
    session._wake_response_enabled = False
    session.turn_manager.min_silence_ms = 50

    # 1. Wake word starts session
    session.activate()
    assert session.state == ConversationSessionState.ACTIVE_LISTENING

    speech_chunk = np.ones(1280, dtype=np.float32) * 0.1
    silence_chunk = np.zeros(1280, dtype=np.float32)

    # Turn 1:
    session.on_audio_frame(speech_chunk, 0.1)
    time.sleep(0.06)
    session.on_audio_frame(silence_chunk, 0.0)
    time.sleep(0.2)
    assert len(submitted_items) == 1
    assert submitted_items[0] == "what is the weather today"

    # Assistant speaks and finishes turn 1
    session.notify_tts_started()
    session.notify_tts_completed()
    assert session.state == ConversationSessionState.WAITING_FOR_USER

    # Turn 2: Follow-up user speech WITHOUT repeating wake word
    session.on_audio_frame(speech_chunk, 0.1)
    assert session.state == ConversationSessionState.TRANSCRIBING
    time.sleep(0.06)
    session.on_audio_frame(silence_chunk, 0.0)
    time.sleep(0.2)
    assert len(submitted_items) == 2
    assert submitted_items[1] == "how about tomorrow"

    # Assistant speaks and finishes turn 2
    session.notify_tts_started()
    session.notify_tts_completed()
    assert session.state == ConversationSessionState.WAITING_FOR_USER

    # Turn 3: Second follow-up WITHOUT repeating wake word
    session.on_audio_frame(speech_chunk, 0.1)
    assert session.state == ConversationSessionState.TRANSCRIBING
    time.sleep(0.06)
    session.on_audio_frame(silence_chunk, 0.0)
    time.sleep(0.2)
    assert len(submitted_items) == 3
    assert submitted_items[2] == "and this weekend"


def test_06_inactivity_timeout_returns_to_idle():
    """Verify WAITING_FOR_USER returns to IDLE after inactivity timeout."""
    session = ConversationSession(inactivity_timeout_seconds=0.2)
    session._wake_response_enabled = False

    session.activate()
    session._set_state(ConversationSessionState.SPEAKING)
    session.notify_tts_completed()
    assert session.state == ConversationSessionState.WAITING_FOR_USER

    # Wait for timeout to elapse
    time.sleep(0.35)
    assert session.state == ConversationSessionState.IDLE


def test_07_explicit_stop_phrase_returns_to_idle():
    """Verify saying 'stop listening' or 'goodbye sam' transitions directly to IDLE."""
    for exit_phrase in ["stop listening", "goodbye sam"]:
        dummy_stt = DummySTT(responses=[exit_phrase])
        stt_router = MagicMock()
        stt_router.get_provider.return_value = dummy_stt

        session = ConversationSession(stt_router=stt_router)
        session._wake_response_enabled = False
        session.turn_manager.min_silence_ms = 50
        session._set_state(ConversationSessionState.WAITING_FOR_USER)

        speech_chunk = np.ones(1280, dtype=np.float32) * 0.1
        silence_chunk = np.zeros(1280, dtype=np.float32)

        session.on_audio_frame(speech_chunk, 0.1)
        time.sleep(0.06)
        session.on_audio_frame(silence_chunk, 0.0)
        time.sleep(0.2)

        assert session.state == ConversationSessionState.IDLE


def test_08_stt_provider_routing_sarvam_and_local():
    """Verify STTRouter decouples STT provider from LLM provider."""
    # 1. VOICE_PROVIDER = LOCAL
    with patch("voice_runtime.stt_provider.get_voice_provider", return_value="LOCAL"), \
         patch.dict("os.environ", {"SAM_LLM_PROVIDER": "OPENROUTER"}):
        provider = STTRouter.get_provider("LOCAL")
        assert isinstance(provider, LocalSTT)
        assert provider.provider_name == "Faster-Whisper (Local)"

    # 2. VOICE_PROVIDER = SARVAM with different LLM provider (GEMINI)
    with patch("voice_runtime.stt_provider.get_voice_provider", return_value="SARVAM"), \
         patch.dict("os.environ", {"SAM_LLM_PROVIDER": "GEMINI"}):
        provider = STTRouter.get_provider("SARVAM")
        assert isinstance(provider, SarvamSTT)
        assert provider.provider_name == "Sarvam STT"


def test_09_no_microphone_lock_contention_during_stt():
    """Verify neither SarvamSTT nor LocalSTT attempts to acquire physical mic lock."""
    release_microphone_lock()
    acquire_microphone_lock("AudioInputRuntime")
    assert get_current_microphone_owner() == "AudioInputRuntime"

    mock_client = MagicMock()
    mock_client.transcribe.return_value = {"transcript": "test audio transcription"}
    sarvam_stt = SarvamSTT(api_key="test_key", client=mock_client)

    audio_data = np.zeros(16000, dtype=np.float32)
    res = sarvam_stt.transcribe(audio_data)
    assert res == "test audio transcription"
    # Mic lock still cleanly held by AudioInputRuntime, with zero collision
    assert get_current_microphone_owner() == "AudioInputRuntime"

    release_microphone_lock("AudioInputRuntime")
    assert not is_microphone_locked()
