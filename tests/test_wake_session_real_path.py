"""
Comprehensive Verification Suite for Wake -> Voice Session Pipeline.

Tests:
1. Strict Wake Gating: 'hey sam' matches, standalone 'sam' or ambient speech rejected.
2. Passive Mode Audio Gating: While PASSIVE, CloudVoicePipeline streams 0 audio bytes to Gemini Live.
3. Handshake & Transition: Wake confirmation cleanly transfers microphone ownership to CloudVoicePipeline.
4. Exactly-Once Final Transcript: Handled idempotently to UnifiedInputPipeline (no duplicates).
5. Active -> Passive Return: End of turn disables provider input and returns mic ownership to wake detector.
6. Zero API Credit Consumption: Full verification uses FakeGeminiClient and FakeSarvamClient.
7. Sarvam Voice Pipeline Handshake: Input gating, mic ownership, and single-owner lifecycle.
8. No Hardware PyAudio Collision: Wake detector stream is closed before provider stream opens.
"""

import os
import time
import pytest
import asyncio
from unittest.mock import MagicMock, patch
import numpy as np

from config.settings import get_voice_pipeline, get_voice_provider
from speech.audio_lock import (
    acquire_microphone,
    is_microphone_locked,
    release_microphone_lock,
    get_current_microphone_owner,
)
from wakeword.engine import is_confirmed_wake_phrase, is_hey_sam_match
from voice_runtime.cloud_voice import CloudVoicePipeline, FakeGeminiClient, FakeGeminiLiveSession
from voice_runtime.sarvam_voice import SarvamVoicePipeline, FakeSarvamClient
from voice_runtime.pipeline_factory import create_voice_pipeline
from core.unified_input_pipeline import get_unified_pipeline


@pytest.fixture(autouse=True)
def clean_environment():
    """Isolate environment variables, microphone locks, and state for every test."""
    orig_pipeline = os.environ.get("SAM_VOICE_PIPELINE")
    orig_provider = os.environ.get("SAM_VOICE_PROVIDER")
    orig_real_allowed = os.environ.get("GEMINI_REAL_API_ALLOWED")
    
    os.environ["GEMINI_REAL_API_ALLOWED"] = "false"
    os.environ["SARVAM_MOCK"] = "true"
    release_microphone_lock()

    yield

    if orig_pipeline is not None:
        os.environ["SAM_VOICE_PIPELINE"] = orig_pipeline
    else:
        os.environ.pop("SAM_VOICE_PIPELINE", None)

    if orig_provider is not None:
        os.environ["SAM_VOICE_PROVIDER"] = orig_provider
    else:
        os.environ.pop("SAM_VOICE_PROVIDER", None)

    if orig_real_allowed is not None:
        os.environ["GEMINI_REAL_API_ALLOWED"] = orig_real_allowed
    else:
        os.environ.pop("GEMINI_REAL_API_ALLOWED", None)

    release_microphone_lock()


class TestWakeSessionPipeline:
    """Verifies end-to-end wake word and voice-session pipeline contracts."""

    def test_01_strict_wake_word_matching(self):
        """Strict 'hey sam' matches; standalone 'sam' and random phrases are discarded."""
        # Exact positive matches
        assert is_confirmed_wake_phrase("hey sam", "hey sam")
        assert is_confirmed_wake_phrase("Hey Sam.", "hey sam")
        assert is_hey_sam_match("hey sam")
        assert is_hey_sam_match("Hey Sam, what time is it?")
        assert is_hey_sam_match("hey sam can you open spotify")

        # Negative matches: standalone "sam" MUST be rejected
        assert not is_confirmed_wake_phrase("sam", "hey sam")
        assert not is_confirmed_wake_phrase("Sam", "hey sam")
        assert not is_hey_sam_match("sam")
        assert not is_hey_sam_match("sam open chrome")

        # Negative matches: ambient speech / hallucinations MUST be rejected
        assert not is_confirmed_wake_phrase("You are getting lucky. Here.", "hey sam")
        assert not is_confirmed_wake_phrase("Here this time is sufficient.", "hey sam")
        assert not is_confirmed_wake_phrase("Thank you.", "hey sam")
        assert not is_confirmed_wake_phrase("on brand new desktop AI.", "hey sam")
        assert not is_hey_sam_match("alexa")
        assert not is_hey_sam_match("hey siri")

    def test_02_passive_gemini_live_streams_zero_audio(self):
        """While PASSIVE, CloudVoicePipeline send_loop transmits 0 audio bytes to Gemini Live."""
        fake_client = FakeGeminiClient()
        pipeline = CloudVoicePipeline(client=fake_client)
        pipeline.start()

        # While PASSIVE, input is disabled
        assert not pipeline._input_enabled
        assert not is_microphone_locked()

        # Queue some dummy chunks
        pipeline._enqueue_mic_chunk(b"\x00\x00" * 800)
        time.sleep(0.15)

        session = fake_client.session
        assert session is not None
        # With input disabled, zero chunks were sent over websocket
        assert len(session.sent_realtime_chunks) == 0

        pipeline.stop()
        assert not pipeline.is_running()

    def test_03_wake_activation_enables_gemini_input_and_acquires_mic(self):
        """Wake activation transitions state to ACTIVE and acquires microphone under single lock."""
        fake_client = FakeGeminiClient()
        pipeline = CloudVoicePipeline(client=fake_client)
        pipeline.start()

        assert not pipeline._input_enabled
        assert not is_microphone_locked()

        # Wake activates
        activated = pipeline.activate_wake("hey sam")
        assert activated
        assert pipeline._input_enabled
        assert is_microphone_locked()
        assert get_current_microphone_owner() == "GeminiVoiceSession"

        # Conflicting acquisition fails
        with pytest.raises(TimeoutError):
            with acquire_microphone("ConflictingWakeEngine", timeout=0.1):
                pass

        # Disable input on turn end
        pipeline.disable_input()
        assert not pipeline._input_enabled
        assert not is_microphone_locked()
        assert get_current_microphone_owner() == "NONE"

        pipeline.stop()

    def test_04_idempotent_final_transcript_submission(self):
        """Final transcripts are submitted to UnifiedInputPipeline exactly once per (session_id, turn_id)."""
        mock_uip = MagicMock()
        mock_uip.submit.return_value = "req_turn_001"

        pipeline = CloudVoicePipeline(client=FakeGeminiClient())
        pipeline._input_pipeline = mock_uip
        pipeline.start()

        # First transcript submission for turn 1
        req1 = pipeline.handle_user_transcript("play some lo-fi music")
        assert req1 == "req_turn_001"
        assert mock_uip.submit.call_count == 1

        # Duplicate submission with same turn key is dropped by idempotency guard
        pipeline._turn_count = 0  # resets turn counter so next call tries turn_0001 again
        req_dup = pipeline.handle_user_transcript("play some lo-fi music")
        assert req_dup == ""
        assert mock_uip.submit.call_count == 1

        pipeline.stop()

    def test_05_sarvam_voice_pipeline_mic_handoff_and_capture(self):
        """SarvamVoicePipeline respects single-owner locking and input gating."""
        fake_client = FakeSarvamClient()
        pipeline = SarvamVoicePipeline(client=fake_client)
        pipeline.start()

        # On start, mic is NOT locked while PASSIVE
        assert not pipeline._input_enabled
        assert not is_microphone_locked()

        # Capture turn: enables input, acquires mic, calls STT, submits to UIP, disables input
        mock_uip = MagicMock()
        mock_uip.submit.return_value = "req_sarvam_turn_1"
        pipeline._input_pipeline = mock_uip

        text = pipeline.capture_turn(timeout=1.0, phrase_time_limit=1.0)
        assert text == "fake sarvam transcript"
        assert mock_uip.submit.call_count == 1

        # Mic is released back to PASSIVE
        assert not pipeline._input_enabled
        assert not is_microphone_locked()

        pipeline.stop()

    def test_06_mic_ownership_handoff_sequence(self):
        """Simulate sequence: Wake detector holds mic -> Wake word detected -> Mic released -> Provider captures -> Mic released -> Wake detector resumes."""
        # Step 1: Wake detector passive monitoring holds mic
        with acquire_microphone("SamWakeWordEngine"):
            assert is_microphone_locked()
            assert get_current_microphone_owner() == "SamWakeWordEngine"
            # Attempt by provider to open mic fails while wake detector is monitoring
            provider = CloudVoicePipeline(client=FakeGeminiClient())
            with pytest.raises(TimeoutError):
                with acquire_microphone("GeminiVoiceSession", timeout=0.1):
                    pass

        # Step 2: Wake detected -> Wake detector exits context and releases mic
        assert not is_microphone_locked()
        assert get_current_microphone_owner() == "NONE"

        # Step 3: Provider acquires mic for active turn
        provider.start()
        provider.enable_input()
        assert is_microphone_locked()
        assert get_current_microphone_owner() == "GeminiVoiceSession"

        # Step 4: Turn finishes -> Provider releases mic
        provider.disable_input()
        assert not is_microphone_locked()
        assert get_current_microphone_owner() == "NONE"
        provider.stop()

        # Step 5: Wake detector re-acquires mic for passive monitoring
        with acquire_microphone("SamWakeWordEngine"):
            assert is_microphone_locked()
            assert get_current_microphone_owner() == "SamWakeWordEngine"

        assert not is_microphone_locked()
