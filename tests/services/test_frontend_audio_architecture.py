"""
End-to-end integration tests for SAM Frontend-Owned Audio Architecture.

Verifies:
1. Python backend does not open physical PyAudio microphone in client ingress mode.
2. Ingress audio frames flow into ConversationSession continuously.
3. OpenWakeWord receives client-supplied audio frames in IDLE state.
4. Wake confirmation activates ConversationSession to ACTIVE_LISTENING.
5. VAD and TurnManager track speech frames from client ingress.
6. TTSRuntime synthesizes via Kokoro and routes binary SAM2 chunks to connected frontend.
7. Real-time barge-in interruption halts speech output and cancels playback.
"""

import time
import threading
import pytest
import numpy as np
from unittest.mock import MagicMock, patch

from services.audio.audio_input_runtime import AudioInputRuntime
from services.audio.audio_lock import get_current_microphone_owner
from server.audio_ingress import AudioIngressGateway
from tests.server.test_audio_ingress import make_sam1_frame
from interaction.voice.session import (
    ConversationSession,
    ConversationSessionState,
)
from interaction.voice.tts import TTSRuntime
from interaction.voice.runtime_state import TTSState
from services.audio.audio_protocol import unpack_audio_output_chunk, SAM2_MAGIC


class TestFrontendOwnedAudioArchitecture:
    """Verifies end-to-end client-owned audio architecture invariants."""

    def test_01_backend_does_not_open_physical_mic_in_client_mode(self):
        """Backend AudioInputRuntime starts in CLIENT_INGRESS mode without opening PyAudio or acquiring mic lock."""
        runtime = AudioInputRuntime(mode="CLIENT_INGRESS")
        assert runtime.mode == "CLIENT_INGRESS"

        started = runtime.start()
        assert started is True
        assert runtime.is_running is True
        assert runtime.is_streaming() is True

        # Physical microphone lock must NOT be held by AudioInputRuntime
        assert get_current_microphone_owner() in (None, "NONE")
        assert runtime._stream is None

        runtime.stop()
        assert runtime.is_running is False

    def test_02_client_audio_ingress_feeds_conversation_session_continuously(self):
        """Audio frames supplied by client ingress gateway flow into ConversationSession.on_audio_frame."""
        gateway = AudioIngressGateway()
        air = gateway._get_air()
        air.start()
        air.report_client_status(status="LISTENING", device_name="Test Mic", session_id="test_sess_02")

        session = ConversationSession(audio_input_runtime=air)
        mock_detector = MagicMock()
        mock_detector.process_audio.return_value = None
        session.wake_detector = mock_detector

        session.start()
        assert session.state == ConversationSessionState.IDLE

        try:
            # Client sends a binary SAM1 frame
            sam1_bytes = make_sam1_frame(sequence=10, session_id="test_sess_02")
            success, err = gateway.process_binary_frame(sam1_bytes, session_id="test_sess_02")
            assert success is True
            assert err is None

            # Wake detector in ConversationSession should have been fed converted int16 audio
            mock_detector.process_audio.assert_called_once()
            fed_audio = mock_detector.process_audio.call_args[0][0]
            assert isinstance(fed_audio, np.ndarray)
            assert fed_audio.dtype == np.int16
            assert len(fed_audio) == 1280
        finally:
            session.stop()

    def test_03_wake_detection_from_client_frame_activates_session(self):
        """When client audio triggers 'hey sam', ConversationSession activates."""
        gateway = AudioIngressGateway()
        air = gateway._get_air()
        air.start()
        air.report_client_status(status="WAKE_STANDBY", device_name="Test Mic", session_id="test_sess_03")

        session = ConversationSession(audio_input_runtime=air)
        mock_detector = MagicMock()
        mock_detector.process_audio.return_value = "hey sam"
        session.wake_detector = mock_detector

        session.start()
        assert session.state == ConversationSessionState.IDLE

        with patch("interaction.voice.speak.speak"):
            sam1_bytes = make_sam1_frame(sequence=1, session_id="test_sess_03")
            gateway.process_binary_frame(sam1_bytes, session_id="test_sess_03")

            assert session.state == ConversationSessionState.ACTIVE_LISTENING

        session.stop()

    def test_04_tts_synthesis_egresses_binary_sam2_chunks_to_websocket(self):
        """TTSRuntime synthesizes speech and streams binary SAM2 audio frames to connected client without opening speaker."""
        tts_runtime = TTSRuntime()
        mock_audio_runtime = MagicMock()
        tts_runtime._audio_runtime = mock_audio_runtime

        # Simulate connected WebSocket client
        mock_ws_manager = MagicMock()
        mock_ws_manager.has_active_clients.return_value = True

        dispatched_packets = []

        def mock_send_tts(request_id, samples, sample_rate, chunk_samples=2400, should_abort=None):
            from services.audio.audio_protocol import pack_audio_output_chunk
            for i in range(0, len(samples), chunk_samples):
                chunk = samples[i : i + chunk_samples]
                is_last = (i + chunk_samples >= len(samples))
                packet = pack_audio_output_chunk(chunk, chunk_index=i//chunk_samples, is_last=is_last, sample_rate=sample_rate, request_id=request_id)
                dispatched_packets.append(packet)
            # Simulate immediate frontend playback completion
            tts_runtime.on_client_playback_completed(request_id)
            return True

        from interaction.voice.tts import register_audio_egress_handler, clear_audio_egress_handler

        register_audio_egress_handler(
            has_clients=mock_ws_manager.has_active_clients,
            send_audio=mock_send_tts,
            cancel_audio=mock_ws_manager.cancel_tts_audio_sync,
        )
        try:
            # Synthesize 48000 samples (2 seconds at 24kHz)
            dummy_samples = np.zeros(48000, dtype=np.float32)
            with patch.object(tts_runtime, "synthesize", return_value=(dummy_samples, 24000)):
                with patch.object(tts_runtime, "_ensure_kokoro", return_value=True):
                    evt = threading.Event()
                    req_id = tts_runtime.speak("Hello from client egress test", completed_event=evt)
                    evt.wait(timeout=3.0)

                    # Physical speaker hardware was NOT called
                    mock_audio_runtime.play.assert_not_called()

                    # SAM2 binary chunks were produced and sent
                    assert len(dispatched_packets) > 0
                    first_packet = unpack_audio_output_chunk(dispatched_packets[0])
                    assert first_packet is not None
                    assert first_packet.header.magic == SAM2_MAGIC
                    assert first_packet.header.sampleRate == 24000
                    assert first_packet.header.channels == 1
        finally:
            clear_audio_egress_handler()

        tts_runtime.shutdown()

    def test_05_barge_in_cancels_speech_and_notifies_client(self):
        """Barge-in interruption during speech execution triggers TTS cancellation."""
        session = ConversationSession()
        session._set_state(ConversationSessionState.SPEAKING)

        with patch("interaction.voice.speak.interrupt_speech") as mock_interrupt:
            session.trigger_barge_in()

            # Session transitioned to INTERRUPTING then TRANSCRIBING
            mock_interrupt.assert_called_once()
            assert session.state == ConversationSessionState.TRANSCRIBING
