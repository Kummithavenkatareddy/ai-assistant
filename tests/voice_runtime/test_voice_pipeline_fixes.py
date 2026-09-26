"""
End-to-End Verification of Voice Pipeline & Provider Architecture Fixes.

Covers:
1. TTS voice speed configuration (1.0x normal speech, exact duration preservation).
2. STT VAD continuity (fixes ~1.92s premature cut off).
3. STT Router configurability (LOCAL, SARVAM, REMOTE_ENDPOINT).
4. Intentional speech gate positive active_session evidence.
5. Multi-turn conversation persistence in WAITING_FOR_USER.
"""

import time
import numpy as np
import pytest
from unittest.mock import MagicMock, patch

from voice_runtime.voice_session_manager import TurnManager
from voice_runtime.stt_provider import STTRouter, LocalSTT, SarvamSTT, RemoteEndpointSTT
from voice_runtime.conversation_session import ConversationSession, ConversationSessionState
from speech.intentional_speech_gate import (
    IntentionalSpeechGate,
    IntentionalSpeechConfig,
    SpeechDecision,
    SpeechCategory,
)
from config.settings import load_settings


def test_tts_settings_configured_at_normal_speed():
    """Validates that tts.speed in config/settings.json is 1.0 (not 0.5 half-speed)."""
    settings = load_settings()
    tts_cfg = settings.get("tts", {})
    speed = float(tts_cfg.get("speed", 0.0))
    assert speed == 1.0, f"Expected tts.speed == 1.0, got {speed}"


def test_stt_settings_configured_with_base_model():
    """Validates that stt.model in config/settings.json is base.en (not tiny.en) and beam_size >= 2."""
    settings = load_settings()
    stt_cfg = settings.get("stt", {})
    model = stt_cfg.get("model", "")
    beam_size = stt_cfg.get("beam_size", 1)
    assert model == "base.en", f"Expected stt.model == 'base.en', got '{model}'"
    assert beam_size >= 2, f"Expected stt.beam_size >= 2, got {beam_size}"
    assert "initial_prompt" in stt_cfg, "Expected initial_prompt in stt config"


def test_turn_manager_continuous_speech_no_premature_cutoff():
    """
    Validates that TurnManager maintains _vad_speech_active=True across continuous
    subsequent chunks where VAD returns None (speech ongoing, not re-starting).
    Prevents the legacy ~1.92s premature turn finalization bug.
    """
    mock_vad = MagicMock()
    # 1280 samples / 512 = 3 sub-chunks per chunk
    # Chunk 1: 'start' on first sub-chunk, rest None
    # Chunk 2: all None (speech ongoing!)
    # Chunk 3: all None (speech ongoing!)
    # Chunk 4: 'end' on first sub-chunk
    vad_responses = [
        {"start": 100}, None, None,  # Chunk 1
        None, None, None,             # Chunk 2
        None, None, None,             # Chunk 3
        {"end": 400}, None, None,    # Chunk 4
    ]

    def mock_process_chunk(chunk):
        if vad_responses:
            return vad_responses.pop(0)
        return None

    mock_vad.process_chunk.side_effect = mock_process_chunk
    mock_vad.reset = MagicMock()

    tm = TurnManager(min_silence_ms=800, vad_detector=mock_vad)
    tm.start_turn()

    # 80ms chunk of 16kHz audio = 1280 samples
    dummy_chunk = np.zeros(1280, dtype=np.float32)

    # Chunk 1: Speech begins
    status1 = tm.process_chunk(dummy_chunk)
    assert status1 == "SPEAKING"
    assert tm._vad_speech_active is True

    # Chunk 2: User is still speaking (VAD process_chunk returned None)
    # Under legacy bug, this would drop speech_detected=False and start silence timer!
    status2 = tm.process_chunk(dummy_chunk)
    assert status2 == "SPEAKING"
    assert tm._vad_speech_active is True

    # Chunk 3: User continues speaking
    status3 = tm.process_chunk(dummy_chunk)
    assert status3 == "SPEAKING"
    assert tm._vad_speech_active is True

    # Chunk 4: Speech ends
    status4 = tm.process_chunk(dummy_chunk)
    # VAD emitted 'end', so speech is no longer active
    assert tm._vad_speech_active is False


def test_stt_router_supports_all_providers():
    """Validates that STTRouter correctly routes LOCAL, SARVAM, and REMOTE_ENDPOINT."""
    STTRouter.reset()

    local_p = STTRouter.get_provider("LOCAL")
    assert isinstance(local_p, LocalSTT)
    assert "Local" in local_p.provider_name

    sarvam_p = STTRouter.get_provider("SARVAM")
    assert isinstance(sarvam_p, SarvamSTT)
    assert "Sarvam" in sarvam_p.provider_name

    remote_p = STTRouter.get_provider("REMOTE_ENDPOINT")
    assert isinstance(remote_p, RemoteEndpointSTT)
    assert "Remote" in remote_p.provider_name


def test_intentional_speech_positive_active_session():
    """
    Validates that active_session and waiting_for_user provide strong positive evidence
    so valid commands are accepted without needing to repeat the wake word.
    """
    gate = IntentionalSpeechGate()

    # Direct command during ACTIVE_LISTENING
    r1 = gate.evaluate("Open Spotify", conversation_state="ACTIVE_LISTENING")
    assert r1.accepted
    assert r1.decision == SpeechDecision.ACCEPT

    # Command during WAITING_FOR_USER
    r2 = gate.evaluate("Play songs", conversation_state="WAITING_FOR_USER")
    assert r2.accepted
    assert r2.decision == SpeechDecision.ACCEPT

    # Follow-up during WAITING_FOR_USER
    r3 = gate.evaluate("Next one", conversation_state="WAITING_FOR_USER", turn_count=1)
    assert r3.accepted
    assert r3.decision == SpeechDecision.ACCEPT

    # Casual filler during active session is still suppressed
    r4 = gate.evaluate("Hmm that's nice", conversation_state="ACTIVE_LISTENING")
    assert not r4.accepted


def test_conversation_session_multiturn_state_flow():
    """
    Validates that ConversationSession transitions from WAITING_FOR_USER to TRANSCRIBING
    upon detecting speech, without requiring wake word activation.
    """
    session = ConversationSession(inactivity_timeout_seconds=5.0)
    session.state = ConversationSessionState.WAITING_FOR_USER

    # Mock turn manager to indicate speech present
    session.turn_manager.process_chunk = MagicMock(return_value="SPEAKING")
    session.turn_manager.is_speaking = MagicMock(return_value=True)

    dummy_frame = np.zeros(1280, dtype=np.float32)
    session.on_audio_frame(dummy_frame, rms=0.05)

    # State must transition to TRANSCRIBING directly!
    assert session.state == ConversationSessionState.TRANSCRIBING
