"""
Tests for Backend Audio Ingress Gateway.
Verifies:
- Session lifecycle and tracking
- Valid SAM1 frame validation, decoding, and consumer delivery
- Rejection of corrupted, truncated, and oversized frames
- Dropped frame metrics and sequence validation
"""

import struct
import time
import pytest
import numpy as np
from unittest.mock import MagicMock, patch

from server.audio_ingress import (
    AudioIngressGateway,
    get_audio_ingress_gateway,
    SAM1_MAGIC,
    SAM1_HEADER_SIZE,
    EXPECTED_SAMPLE_RATE,
    EXPECTED_CHANNELS,
    EXPECTED_SAMPLES_PER_FRAME,
)
from services.audio.audio_protocol import hash_string_to_uint32


def make_sam1_frame(
    samples_count: int = 1280,
    sample_rate: int = 16000,
    channels: int = 1,
    sequence: int = 0,
    magic: bytes = b"SAM1",
    version: int = 1,
    session_id: str = "sess-1",
) -> bytes:
    """Helper to construct binary SAM1 frames for test scenarios."""
    pcm = np.zeros(samples_count, dtype=np.int16)
    # Put some non-zero tone so RMS > 0
    pcm[::10] = 5000
    pcm_bytes = pcm.tobytes()

    header = struct.pack(
        ">4sBBBB IHH Id I",
        magic,
        version,
        1,  # encoding = PCM_S16LE
        channels,
        0,  # flags
        sample_rate,
        samples_count,
        0,  # reserved
        sequence,
        time.time(),
        hash_string_to_uint32(session_id),
    )
    return header + pcm_bytes


class TestAudioIngressGateway:
    """Covers unit and integration testing of Audio Ingress."""

    def test_session_lifecycle(self):
        gw = AudioIngressGateway()
        sess = gw.start_session("sess_abc", client_id="client_1")
        assert sess.session_id == "sess_abc"
        assert sess.client_id == "client_1"
        assert sess.is_active is True

        retrieved = gw.get_session("sess_abc")
        assert retrieved is sess

        gw.stop_session("sess_abc")
        assert gw.get_session("sess_abc") is None

    def test_valid_frame_acceptance_and_consumer_delivery(self):
        gw = AudioIngressGateway()
        gw.start_session("sess_test")

        received_frames = []

        def dummy_consumer(frame_f32, rms):
            received_frames.append((frame_f32, rms))

        air = gw._get_air()
        air.start()
        air.report_client_status(status="LISTENING", device_name="Test Mic", session_id="sess_test")
        air.add_consumer("test_consumer", dummy_consumer)

        try:
            valid_bytes = make_sam1_frame(sequence=1, session_id="sess_test")
            success, err = gw.process_binary_frame(valid_bytes, session_id="sess_test")
            assert success is True
            assert err is None

            assert len(received_frames) == 1
            frame_f32, rms = received_frames[0]
            assert isinstance(frame_f32, np.ndarray)
            assert frame_f32.dtype == np.float32
            assert len(frame_f32) == 1280
            assert rms > 0.0

            sess = gw.get_session("sess_test")
            assert sess.frames_received == 1
            assert sess.frames_dropped == 0
        finally:
            air.remove_consumer("test_consumer")
            gw.stop_session("sess_test")

    def test_rejection_of_invalid_magic(self):
        gw = AudioIngressGateway()
        bad_magic_frame = make_sam1_frame(magic=b"BAD1")
        success, err = gw.process_binary_frame(bad_magic_frame)
        assert success is False
        assert "Invalid protocol magic" in err

    def test_rejection_of_unsupported_sample_rate(self):
        gw = AudioIngressGateway()
        bad_rate_frame = make_sam1_frame(sample_rate=44100)
        success, err = gw.process_binary_frame(bad_rate_frame)
        assert success is False
        assert "Unsupported sample rate: 44100" in err

    def test_rejection_of_unsupported_channel_count(self):
        gw = AudioIngressGateway()
        bad_ch_frame = make_sam1_frame(channels=2)
        success, err = gw.process_binary_frame(bad_ch_frame)
        assert success is False
        assert "Unsupported channels: 2" in err

    def test_rejection_of_truncated_frame(self):
        gw = AudioIngressGateway()
        truncated = b"SAM1\x01\x01\x01\x00"  # only 8 bytes
        success, err = gw.process_binary_frame(truncated)
        assert success is False
        assert "Frame too short" in err

    def test_rejection_of_oversized_frame(self):
        gw = AudioIngressGateway()
        oversized = b"SAM1" + b"\x00" * 20000
        success, err = gw.process_binary_frame(oversized)
        assert success is False
        assert "Frame exceeds maximum safety size" in err

    def test_dropped_frame_metrics(self):
        gw = AudioIngressGateway()
        gw.start_session("sess_gap")

        # Frame 0
        gw.process_binary_frame(make_sam1_frame(sequence=0, session_id="sess_gap"), session_id="sess_gap")
        sess = gw.get_session("sess_gap")
        assert sess.frames_received == 1
        assert sess.frames_dropped == 0

        # Frame 5 (gap of 4 dropped frames)
        gw.process_binary_frame(make_sam1_frame(sequence=5, session_id="sess_gap"), session_id="sess_gap")
        assert sess.frames_received == 2
        assert sess.frames_dropped == 4

        gw.stop_session("sess_gap")

