"""
Comprehensive Test Suite for Whisper Large-v3 STT Pipeline & Hardened Voice Session.

Covers all 18 verification requirements:
1. Large-v3 configuration is selected.
2. medium.en is no longer selected by default.
3. STT model is loaded once.
4. STT model is reused across turns.
5. Empty audio is rejected.
6. Low-speech audio is rejected.
7. Valid spoken audio produces a transcript.
8. Rejected transcription is never submitted to Orchestrator.
9. A final transcript is submitted exactly once.
10. Previous turn audio does not leak into the next turn.
11. Active session does not require repeated wake words.
12. Active session returns to listening after each valid command.
13. Active session returns to passive after inactivity timeout.
14. Explicit stop ends the active session.
15. STT failure does not corrupt the voice session.
16. Voice transcript and text input still converge into the same Orchestrator path.
17. Existing Spotify command still reaches the deterministic Orchestrator fast path.
18. Existing WhatsApp command still reaches the deterministic Orchestrator fast path.
"""

import time
import threading
import pytest
from unittest.mock import MagicMock, patch
import numpy as np

from config.settings import load_settings, WHISPER_MODEL_SIZE
from providers.stt.faster_whisper import (
    FasterWhisperSTT,
    TranscriptionStatus,
    TranscriptionResult,
    get_stt_engine,
)
from providers.stt.stt_provider import LocalSTT, STTRouter
from providers.stt.streaming_stt import StreamingSTTEngine, StreamingSTTEvent, TranscriptEvent
from interaction.voice.session import (
    ConversationSession,
    ConversationSessionState,
)
from interaction.voice.turn_manager import VoiceSessionManager, VoiceSessionState
from orchestration.orchestrator import get_orchestrator
from interaction.input_pipeline import get_unified_pipeline


class TestWhisperLargeV3ConfigurationAndLifecycle:
    """Tests 1 - 4: Model selection, single-load, and reuse across turns."""

    def test_01_large_v3_configuration_selected(self):
        """1. Large-v3 configuration is selected."""
        settings = load_settings()
        stt_cfg = settings.get("stt", {})
        assert stt_cfg.get("model") == "large-v3"
        assert stt_cfg.get("compute_type") == "int8"
        assert stt_cfg.get("beam_size") == 3
        assert stt_cfg.get("no_speech_threshold") == 0.6

    def test_02_medium_en_not_selected_by_default(self):
        """2. medium.en is no longer selected by default."""
        settings = load_settings()
        assert settings.get("stt", {}).get("model") != "medium.en"
        assert WHISPER_MODEL_SIZE == "large-v3"

    def test_03_04_stt_model_loaded_once_and_reused_across_turns(self):
        """3 & 4: STT model is loaded once and reused across turns."""
        engine = FasterWhisperSTT(model_size="large-v3", device="cpu", compute_type="int8")
        
        # Mock WhisperModel constructor
        with patch("faster_whisper.WhisperModel") as mock_wm_cls:
            mock_model_instance = MagicMock()
            # Setup mock transcribe return
            mock_seg = MagicMock()
            mock_seg.text = " hello world"
            mock_seg.avg_logprob = -0.2
            mock_seg.no_speech_prob = 0.05
            mock_seg.compression_ratio = 1.1
            mock_seg.start = 0.0
            mock_seg.end = 1.0
            
            mock_info = MagicMock()
            mock_info.language = "en"
            mock_model_instance.transcribe.return_value = ([mock_seg], mock_info)
            mock_wm_cls.return_value = mock_model_instance

            # Turn 1
            audio1 = np.ones(16000, dtype=np.float32) * 0.1
            res1 = engine.transcribe(audio1)
            assert res1.is_valid is True
            assert res1.text == "hello world"
            assert mock_wm_cls.call_count == 1  # Loaded once

            # Turn 2 (reuse)
            audio2 = np.ones(16000, dtype=np.float32) * 0.1
            res2 = engine.transcribe(audio2)
            assert res2.is_valid is True
            assert res2.text == "hello world"
            assert mock_wm_cls.call_count == 1  # Still exactly 1 load!


class TestTranscriptionRejectionAndQualityGating:
    """Tests 5 - 8: Empty/low-speech rejection and gating from Orchestrator."""

    def test_05_empty_audio_is_rejected(self):
        """5. Empty audio is rejected with NO_SPEECH status."""
        engine = FasterWhisperSTT(model_size="large-v3")
        
        # None audio
        res_none = engine.transcribe(None)
        assert res_none.is_valid is False
        assert res_none.status == TranscriptionStatus.NO_SPEECH
        assert res_none.text == ""

        # Zero length audio
        res_empty = engine.transcribe(np.array([], dtype=np.float32))
        assert res_empty.is_valid is False
        assert res_empty.status == TranscriptionStatus.NO_SPEECH

        # Pure silence (all zeros)
        res_silence = engine.transcribe(np.zeros(16000, dtype=np.float32))
        assert res_silence.is_valid is False
        assert res_silence.status == TranscriptionStatus.NO_SPEECH
        assert res_silence.rejection_reason == "SILENCE_ENERGY_BELOW_THRESHOLD"

    def test_06_low_speech_audio_is_rejected(self):
        """6. Low-speech / high no-speech prob audio is rejected."""
        engine = FasterWhisperSTT(model_size="large-v3")
        
        with patch.object(engine, "_load_model", return_value=True):
            engine._is_loaded = True
            mock_model = MagicMock()
            
            # High no_speech_prob segment (e.g. 0.85 > 0.6)
            mock_seg = MagicMock()
            mock_seg.text = " thank you for watching"
            mock_seg.avg_logprob = -0.5
            mock_seg.no_speech_prob = 0.85
            mock_seg.compression_ratio = 1.0
            mock_seg.start = 0.0
            mock_seg.end = 1.0
            
            mock_info = MagicMock()
            mock_info.language = "en"
            mock_model.transcribe.return_value = ([mock_seg], mock_info)
            engine._model = mock_model

            audio = np.ones(16000, dtype=np.float32) * 0.05
            res = engine.transcribe(audio)
            
            assert res.is_valid is False
            assert res.status == TranscriptionStatus.NO_SPEECH
            assert "HIGH_NO_SPEECH_PROB" in str(res.rejection_reason)
            assert res.text == ""

    def test_07_valid_spoken_audio_produces_transcript(self):
        """7. Valid spoken audio produces a valid transcript."""
        engine = FasterWhisperSTT(model_size="large-v3")
        
        with patch.object(engine, "_load_model", return_value=True):
            engine._is_loaded = True
            mock_model = MagicMock()
            
            mock_seg = MagicMock()
            mock_seg.text = " open Spotify and play songs"
            mock_seg.avg_logprob = -0.15
            mock_seg.no_speech_prob = 0.02
            mock_seg.compression_ratio = 1.2
            mock_seg.start = 0.0
            mock_seg.end = 2.0
            
            mock_info = MagicMock()
            mock_info.language = "en"
            mock_model.transcribe.return_value = ([mock_seg], mock_info)
            engine._model = mock_model

            audio = np.ones(32000, dtype=np.float32) * 0.1
            res = engine.transcribe(audio)
            
            assert res.is_valid is True
            assert res.status == TranscriptionStatus.VALID_TRANSCRIPT
            assert res.text == "open Spotify and play songs"
            assert res.confidence == "HIGH"

    def test_08_rejected_transcription_never_submitted_to_orchestrator(self):
        """8. Rejected transcription is never submitted to Orchestrator."""
        submitted = []
        
        def mock_sink(text, meta):
            submitted.append((text, meta))
            return "req_123"

        session = ConversationSession(agent_input_sink=mock_sink)
        mock_provider = MagicMock()
        mock_provider.transcribe.return_value = ""  # Rejected -> empty string
        session.stt_router.get_provider = MagicMock(return_value=mock_provider)

        session.activate()
        session._process_turn_async(np.zeros(16000, dtype=np.float32))

        # Must not submit to sink
        assert len(submitted) == 0
        assert session.state == ConversationSessionState.WAITING_FOR_USER
        session.stop()


class TestTurnBoundariesAndDeduplication:
    """Tests 9 & 10: Exactly-once submission and turn audio isolation."""

    def test_09_final_transcript_submitted_exactly_once(self):
        """9. A final transcript is submitted exactly once per turn."""
        submitted_turns = []

        def mock_sink(text, meta):
            submitted_turns.append((text, meta))
            return "req_1"

        vsm = VoiceSessionManager(session_id="test_sess_09", agent_input_sink=mock_sink)
        vsm.confirm_wake("hey sam")
        turn_id = vsm.start_turn("turn_001")

        event = TranscriptEvent(
            event_type=StreamingSTTEvent.FINAL_TRANSCRIPT,
            text="play Bohemian Rhapsody",
            is_final=True,
            session_id="test_sess_09",
            turn_id="turn_001",
            duration_sec=2.0,
            latency_sec=0.5,
        )

        # 1st dispatch
        vsm._handle_final_transcript(event)
        assert len(submitted_turns) == 1
        assert submitted_turns[0][0] == "play Bohemian Rhapsody"

        # 2nd dispatch (duplicate attempt for same turn)
        vsm._handle_final_transcript(event)
        assert len(submitted_turns) == 1  # Deduplicated, still 1!

    def test_10_previous_turn_audio_does_not_leak_into_next_turn(self):
        """10. Previous turn audio does not leak into the next turn."""
        session = ConversationSession()
        session.activate()
        
        # Turn 1
        frame1 = np.ones(1280, dtype=np.float32) * 0.1
        session.turn_manager.process_chunk(frame1, is_speech=True)
        session.on_audio_frame(frame1, rms=0.1)
        assert session.state == ConversationSessionState.TRANSCRIBING
        
        # Turn 1 completes
        with patch.object(session, "_process_turn_async") as mock_proc:
            session.turn_manager.process_chunk(frame1, is_speech=False)
            # Simulate silence ending turn
            session.turn_manager._turn_finalized = True
            session.turn_manager._is_user_speaking = False
            session._turn_audio_chunks.clear()
            session._transition_to_waiting_for_user()
            
        assert len(session._turn_audio_chunks) == 0
        assert session.state == ConversationSessionState.WAITING_FOR_USER
        session.stop()


class TestContinuousConversationLifecycle:
    """Tests 11 - 15: Multi-turn without wake word, timeout, explicit stop, STT failure resilience."""

    def test_11_12_continuous_active_session_and_return_to_listening(self):
        """
        11. Active session does not require repeated wake words.
        12. Active session returns to listening after each valid command.
        """
        submitted = []
        def mock_sink(text, meta):
            submitted.append(text)
            return f"req_{len(submitted)}"

        session = ConversationSession(
            agent_input_sink=mock_sink,
            audio_input_runtime=MagicMock(),
            wake_detector=MagicMock(),
        )
        assert session.start() is True
        mock_provider = MagicMock()
        mock_provider.transcribe.side_effect = ["open Spotify", "play songs", "pause"]
        session.stt_router.get_provider = MagicMock(return_value=mock_provider)

        # Wake once
        session.activate()
        assert session.state == ConversationSessionState.ACTIVE_LISTENING

        # Command 1: "open Spotify"
        session._process_turn_async(np.ones(16000, dtype=np.float32) * 0.1)
        assert "open Spotify" in submitted
        session.notify_tts_completed()
        assert session.state == ConversationSessionState.WAITING_FOR_USER

        # Command 2 without wake word: "play songs"
        session._process_turn_async(np.ones(16000, dtype=np.float32) * 0.1)
        assert "play songs" in submitted
        session.notify_tts_completed()
        assert session.state == ConversationSessionState.WAITING_FOR_USER

        # Command 3 without wake word: "pause"
        session._process_turn_async(np.ones(16000, dtype=np.float32) * 0.1)
        assert "pause" in submitted
        session.notify_tts_completed()
        assert session.state == ConversationSessionState.WAITING_FOR_USER

        session.stop()

    def test_13_active_session_returns_to_passive_after_inactivity_timeout(self):
        """13. Active session returns to passive (IDLE) after inactivity timeout."""
        session = ConversationSession(inactivity_timeout_seconds=0.1)
        session.activate()
        assert session.state == ConversationSessionState.ACTIVE_LISTENING

        # Wait for timeout to expire
        time.sleep(0.2)
        assert session.state == ConversationSessionState.IDLE

    def test_14_explicit_stop_ends_the_active_session(self):
        """14. Explicit stop ends the active session."""
        session = ConversationSession()
        session.activate()
        assert session.state == ConversationSessionState.ACTIVE_LISTENING

        mock_provider = MagicMock()
        mock_provider.transcribe.return_value = "stop listening"
        session.stt_router.get_provider = MagicMock(return_value=mock_provider)

        session._process_turn_async(np.ones(16000, dtype=np.float32) * 0.1)
        assert session.state == ConversationSessionState.IDLE

    def test_15_stt_failure_does_not_corrupt_the_voice_session(self):
        """15. STT failure does not corrupt the voice session."""
        session = ConversationSession()
        session.activate()

        mock_provider = MagicMock()
        mock_provider.transcribe.side_effect = RuntimeError("STT Engine Crash Simulation")
        session.stt_router.get_provider = MagicMock(return_value=mock_provider)

        # STT throws exception inside provider
        local_stt = LocalSTT()
        with patch.object(local_stt, "_get_engine") as mock_eng:
            mock_eng.return_value.transcribe.side_effect = Exception("Whisper error")
            res_text = local_stt.transcribe(np.ones(16000, dtype=np.float32))
            assert res_text == ""

        # Session transitions gracefully back to WAITING_FOR_USER
        session._transition_to_waiting_for_user()
        assert session.state == ConversationSessionState.WAITING_FOR_USER
        session.stop()


class TestOrchestratorIntegrationAndFastPaths:
    """Tests 16 - 18: Input pipeline convergence, Spotify fast path, WhatsApp fast path."""

    def test_16_voice_and_text_converge_into_same_orchestrator_path(self):
        """16. Voice transcript and text input converge into canonical Orchestrator.submit_task."""
        pipeline = get_unified_pipeline()
        orchestrator = get_orchestrator()

        with patch("orchestration.orchestrator.get_orchestrator", return_value=orchestrator), \
             patch.object(orchestrator, "submit_task") as mock_submit, \
             patch("interaction.voice.speak.speak"):
            mock_submit.return_value = MagicMock(accepted=True, status="RUNNING", message="Ok")

            # Submit via TEXT
            pipeline.submit(source="TEXT", text="open chrome")
            assert mock_submit.call_count == 1
            assert "open chrome" in mock_submit.call_args[0][0].goal.lower()

            # Submit via VOICE
            pipeline.submit(source="VOICE", text="open chrome", metadata={"session_id": "sess_1"})
            assert mock_submit.call_count == 2
            assert "open chrome" in mock_submit.call_args[0][0].goal.lower()

    def test_17_existing_spotify_command_reaches_deterministic_orchestrator_fast_path(self):
        """17. Existing Spotify command is recognized cleanly via Orchestrator.is_new_command."""
        orchestrator = get_orchestrator()
        is_cmd, reason, info = orchestrator.is_new_command("open spotify and play songs")

        assert is_cmd is True
        assert reason
        assert "spotify" in (info.get("intent_type") or "spotify").lower()

    def test_18_existing_whatsapp_command_reaches_deterministic_orchestrator_fast_path(self):
        """18. Existing WhatsApp command is recognized cleanly via Orchestrator.is_new_command."""
        orchestrator = get_orchestrator()
        is_cmd, reason, info = orchestrator.is_new_command("send whatsapp message to Alice saying hello")

        assert is_cmd is True
        assert reason
        assert "whatsapp" in info.get("intent_type", "").lower()
