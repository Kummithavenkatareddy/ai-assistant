"""
Unit tests for Phase 2: Wake Word Instrumentation, Reliability, Diagnostic Tracing,
Audio Pre-Roll Preservation, and State Isolation.
"""

import time
import threading
import numpy as np
import pytest
from unittest.mock import MagicMock, patch, call

from services.voice.conversation_session import (
    ConversationSession,
    ConversationSessionState,
    NATURAL_WAKE_ACKS,
)
from providers.wakeword.openwakeword_provider import OpenWakeWordDetector
from core.event_bus import get_event_bus


class TestWakeDiagnosticsAndReliability:
    """Validates wake detector diagnostics, debounce behavior, audio preservation, and state isolation."""

    def test_wake_diagnostics_rate_limiting_and_event(self):
        """Verify OpenWakeWord rate-limited diagnostics and WAKE_FRAME_DIAGNOSTIC emission."""
        mock_model = MagicMock()
        mock_model.models = {"hey_sam": None}
        mock_model.prediction_buffer = {"hey_sam": [0.05]}
        mock_model.predict.return_value = {"hey_sam": 0.05}

        detector = OpenWakeWordDetector(
            model_path="dummy.onnx",
            wake_threshold=0.38,
            oww_model=mock_model,
        )
        assert detector.start() is True
        detector._last_diagnostic_time = 0.0  # Force diagnostic emission

        events_received = []
        def on_diagnostic(event_type, data):
            events_received.append(data)

        bus = get_event_bus()
        bus.subscribe("WAKE_FRAME_DIAGNOSTIC", on_diagnostic)
        try:
            int16_chunk = np.zeros(1280, dtype=np.int16)
            res = detector.feed_audio(int16_chunk)
            assert res is None  # Below 0.38
            assert len(events_received) >= 1
            diag = events_received[0]
            assert diag["best_model"] == "hey_sam"
            assert diag["best_score"] == 0.05
            assert diag["threshold"] == 0.38
            assert diag["activated"] is False
        finally:
            bus.unsubscribe("WAKE_FRAME_DIAGNOSTIC", on_diagnostic)

    def test_reset_scores_preserves_preprocessor_buffers(self):
        """Verify reset_scores() clears predictions without wiping openwakeword feature preprocessor."""
        mock_model = MagicMock()
        mock_model.models = {"hey_sam": None}
        mock_model.prediction_buffer = {"hey_sam": [0.85, 0.90]}

        detector = OpenWakeWordDetector(
            model_path="dummy.onnx",
            wake_threshold=0.38,
            oww_model=mock_model,
        )
        assert detector.start() is True

        # Score-only reset
        detector.reset_scores()
        assert mock_model.prediction_buffer["hey_sam"] == []
        mock_model.reset.assert_not_called()

        # Reset with clear_preprocessor=False
        detector.reset(clear_preprocessor=False)
        assert mock_model.prediction_buffer["hey_sam"] == []
        mock_model.reset.assert_not_called()

        # Destructive reset
        detector.reset(clear_preprocessor=True)
        mock_model.reset.assert_called_once()

    def test_repeated_wake_phrases_debounce_suppression(self):
        """Verify duplicate wake events within the debounce window (2.5s) produce only one activation."""
        session = ConversationSession()
        speak_calls = []

        def mock_speak(text, completed_event=None, **kwargs):
            speak_calls.append(text)
            if completed_event:
                completed_event.set()

        with patch("services.voice.speak.speak", side_effect=mock_speak):
            # 1st wake: accepted
            session.activate()
            assert len(speak_calls) == 1
            assert session.state == ConversationSessionState.ACTIVE_LISTENING

            # 2nd wake immediate: suppressed by state (!= IDLE)
            session.activate()
            assert len(speak_calls) == 1

            # 3rd wake: even if state manually reset to IDLE within debounce window, suppressed
            session.state = ConversationSessionState.IDLE
            session.activate()
            assert len(speak_calls) == 1

            # 4th wake: after debounce duration, accepted
            session._last_wake_ack_time = time.time() - 3.0
            session.activate()
            assert len(speak_calls) == 2

    def test_natural_wake_acknowledgement_rotation(self):
        """Verify acknowledgements rotate across natural phrases rather than repeating 'Yes'."""
        session = ConversationSession()
        session._wake_response_text = "Yes?"  # Default setting triggers rotation

        acks = [session._get_next_wake_ack() for _ in range(len(NATURAL_WAKE_ACKS) + 1)]
        assert acks[0] == NATURAL_WAKE_ACKS[0]
        assert acks[1] == NATURAL_WAKE_ACKS[1]
        assert acks[2] == NATURAL_WAKE_ACKS[2]
        assert acks[3] == NATURAL_WAKE_ACKS[0]  # Wrapped around
        assert all(ack != "Yes?" for ack in acks)

    def test_audio_preservation_during_activating_state(self):
        """
        Verify follow-up speech uttered during acknowledgement playback (ACTIVATING state)
        is buffered and preserved, and transferred into turn manager without losing frames.
        """
        session = ConversationSession()
        mock_turn_mgr = MagicMock()
        mock_turn_mgr.process_chunk.return_value = "SPEAKING"
        mock_turn_mgr.is_speaking.return_value = True
        mock_turn_mgr.get_pre_roll.return_value = [np.ones(1280, dtype=np.float32) * 0.1]
        session.turn_manager = mock_turn_mgr

        # Set session to ACTIVATING
        session._set_state(ConversationSessionState.ACTIVATING)
        session._activation_audio_buffer.clear()

        # Ingest frames during ACTIVATING (e.g. user says command immediately)
        f1 = np.ones(1280, dtype=np.float32) * 0.2
        f2 = np.ones(1280, dtype=np.float32) * 0.3
        session.on_audio_frame(f1, rms=0.2)
        session.on_audio_frame(f2, rms=0.3)

        assert len(session._activation_audio_buffer) == 2

        # Complete activation
        session._complete_activation()

        # Transitioned directly to TRANSCRIBING because speech was detected in buffered chunks
        assert session.state == ConversationSessionState.TRANSCRIBING
        assert len(session._turn_audio_chunks) >= 3  # pre_roll + 2 buffered frames
        assert len(session._activation_audio_buffer) == 0

    def test_wake_detector_inactive_during_dialogue_states(self):
        """
        Verify wake detector is ONLY active in IDLE state.
        In ACTIVATING, ACTIVE_LISTENING, TRANSCRIBING, PROCESSING, SPEAKING, and WAITING_FOR_USER,
        mic frames are NOT passed to wake detector to prevent false activations.
        """
        session = ConversationSession()
        mock_detector = MagicMock()
        session.wake_detector = mock_detector

        non_idle_states = [
            ConversationSessionState.ACTIVATING,
            ConversationSessionState.ACTIVE_LISTENING,
            ConversationSessionState.TRANSCRIBING,
            ConversationSessionState.PROCESSING,
            ConversationSessionState.SPEAKING,
            ConversationSessionState.WAITING_FOR_USER,
        ]

        dummy_frame = np.ones(1280, dtype=np.float32) * 0.05

        for st in non_idle_states:
            mock_detector.reset_mock()
            session._set_state(st)
            session.on_audio_frame(dummy_frame, rms=0.05)
            # Wake detector must NOT be queried
            mock_detector.process_audio.assert_not_called()

        # In IDLE state, wake detector MUST be queried
        mock_detector.reset_mock()
        mock_detector.process_audio.return_value = None
        session._set_state(ConversationSessionState.IDLE)
        session.on_audio_frame(dummy_frame, rms=0.05)
        mock_detector.process_audio.assert_called_once()

    def test_inactivity_timeout_resets_scores_not_preprocessor(self):
        """Verify inactivity timeout returns to IDLE and resets scores without wiping preprocessor."""
        session = ConversationSession()
        mock_detector = MagicMock()
        session.wake_detector = mock_detector
        session._set_state(ConversationSessionState.WAITING_FOR_USER)

        session._on_inactivity_timeout()

        assert session.state == ConversationSessionState.IDLE
        mock_detector.reset_scores.assert_called_once()
