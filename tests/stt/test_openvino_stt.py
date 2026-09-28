"""
Tests for OpenVINO Whisper Large-v3 STT Engine and Hardware-Acceleration Phase.
"""

import os
import sys
import pytest
import numpy as np
from unittest.mock import patch, MagicMock

from providers.stt.openvino_whisper import (
    OpenVINOWhisperSTT,
    get_openvino_stt_engine,
    reset_openvino_stt_engine,
)
from providers.stt.faster_whisper import (
    TranscriptionStatus,
    TranscriptionResult,
)
from providers.stt.stt_provider import OpenVINOSTT, STTRouter, LocalSTT
from config.settings import load_settings


class TestOpenVINOConfigurationAndFallback:
    """Tests for device configuration, initialization, and fallback mechanisms."""

    def test_openvino_stt_initialization_defaults(self):
        engine = OpenVINOWhisperSTT(device="NPU")
        assert engine.requested_device == "NPU"
        assert engine.active_device == "NPU"
        assert "GPU" in engine.fallback_devices
        assert "CPU" in engine.fallback_devices

    def test_openvino_stt_fallback_chain_when_npu_fails(self):
        engine = OpenVINOWhisperSTT(device="NPU", fallback_devices=["GPU", "CPU"])
        
        # Mock _try_load_pipeline_on_device: NPU fails, GPU succeeds
        def mock_try_load(dev):
            if dev == "NPU":
                return False
            elif dev == "GPU":
                engine.active_device = "GPU"
                engine._is_loaded = True
                engine._pipeline = MagicMock()
                return True
            return False

        with patch.object(engine, "_try_load_pipeline_on_device", side_effect=mock_try_load):
            loaded = engine.start()
            assert loaded is True
            assert engine.active_device == "GPU"
            assert engine.is_loaded is True or engine._is_loaded is True

    def test_openvino_stt_fallback_all_fail(self):
        engine = OpenVINOWhisperSTT(device="NPU", fallback_devices=["GPU", "CPU"])
        with patch.object(engine, "_try_load_pipeline_on_device", return_value=False):
            loaded = engine.start()
            assert loaded is False
            assert engine._is_loaded is False

    def test_stt_router_selects_openvino_when_configured(self):
        STTRouter.reset()
        provider = STTRouter.get_provider("OPENVINO")
        assert isinstance(provider, OpenVINOSTT)
        assert "OpenVINO Whisper" in provider.provider_name

    def test_stt_router_selects_openvino_npu_explicitly(self):
        STTRouter.reset()
        provider = STTRouter.get_provider("OPENVINO_NPU")
        assert isinstance(provider, OpenVINOSTT)

    def test_stt_router_fallback_to_local_when_requested(self):
        STTRouter.reset()
        provider = STTRouter.get_provider("LOCAL")
        assert isinstance(provider, LocalSTT)


class TestOpenVINOModelResidencyAndSingleton:
    """Tests that model loads once, remains resident, and handles repeated requests."""

    def setup_method(self):
        reset_openvino_stt_engine()

    def teardown_method(self):
        reset_openvino_stt_engine()

    def test_singleton_returns_same_instance(self):
        inst1 = get_openvino_stt_engine(device="NPU")
        inst2 = get_openvino_stt_engine(device="NPU")
        assert inst1 is inst2

    def test_repeated_transcription_does_not_reload_model(self):
        engine = OpenVINOWhisperSTT(device="NPU")
        engine._is_loaded = True
        mock_pipe = MagicMock()
        mock_res = MagicMock()
        mock_res.texts = ["open spotify"]
        mock_res.scores = [-0.1]
        mock_res.chunks = []
        mock_pipe.generate.return_value = mock_res
        mock_pipe.get_generation_config.return_value = MagicMock()
        engine._pipeline = mock_pipe

        audio = np.ones(16000 * 2, dtype=np.float32) * 0.1

        # Turn 1
        res1 = engine.transcribe(audio)
        assert res1.is_valid is True
        assert res1.text == "open spotify"

        # Turn 2
        res2 = engine.transcribe(audio)
        assert res2.is_valid is True
        assert res2.text == "open spotify"

        # Verify generate called twice on the same resident pipeline without calling load
        assert mock_pipe.generate.call_count == 2


class TestOpenVINOQualityGatingAndHallucinations:
    """Tests that hallucination filtering, silence, and confidence gating are strictly enforced."""

    def test_silence_rms_rejected(self):
        engine = OpenVINOWhisperSTT(device="NPU")
        # Pure silence
        audio = np.zeros(16000 * 2, dtype=np.float32)
        res = engine.transcribe(audio)
        assert res.is_valid is False
        assert res.status == TranscriptionStatus.NO_SPEECH
        assert "SILENCE_RMS" in res.rejection_reason

    def test_subtitle_hallucination_filtered(self):
        engine = OpenVINOWhisperSTT(device="NPU")
        engine._is_loaded = True
        mock_pipe = MagicMock()
        mock_res = MagicMock()
        mock_res.texts = ["Thank you for watching."]
        mock_res.scores = [-0.4]
        mock_res.chunks = []
        mock_pipe.generate.return_value = mock_res
        mock_pipe.get_generation_config.return_value = MagicMock()
        engine._pipeline = mock_pipe

        # Low energy audio
        audio = np.ones(16000, dtype=np.float32) * 0.008
        res = engine.transcribe(audio)

        assert res.is_valid is False
        assert res.status == TranscriptionStatus.HALLUCINATION_FILTERED
        assert "SUBTITLE_HALLUCINATION" in res.rejection_reason
        assert res.text == ""

    def test_repetitive_loop_hallucination_filtered(self):
        engine = OpenVINOWhisperSTT(device="NPU")
        engine._is_loaded = True
        mock_pipe = MagicMock()
        mock_res = MagicMock()
        mock_res.texts = ["the the the the the the"]
        mock_res.scores = [-0.3]
        mock_res.chunks = []
        mock_pipe.generate.return_value = mock_res
        mock_pipe.get_generation_config.return_value = MagicMock()
        engine._pipeline = mock_pipe

        audio = np.ones(16000, dtype=np.float32) * 0.05
        res = engine.transcribe(audio)

        assert res.is_valid is False
        assert res.status == TranscriptionStatus.HALLUCINATION_FILTERED
        assert "WORD_REPETITION_LOOP" in res.rejection_reason

    def test_genuine_short_command_accepted(self):
        engine = OpenVINOWhisperSTT(device="NPU")
        engine._is_loaded = True
        mock_pipe = MagicMock()
        mock_res = MagicMock()
        mock_res.texts = ["Play dude songs"]
        mock_res.scores = [-0.05]
        mock_res.chunks = []
        mock_pipe.generate.return_value = mock_res
        mock_pipe.get_generation_config.return_value = MagicMock()
        engine._pipeline = mock_pipe

        audio = np.ones(16000 * 2, dtype=np.float32) * 0.05
        res = engine.transcribe(audio)

        assert res.is_valid is True
        assert res.status == TranscriptionStatus.VALID_TRANSCRIPT
        assert res.text == "Play dude songs"
        assert res.confidence == "HIGH"
        assert res.rejection_reason is None


class TestOpenVINOStageMetricsAndLogging:
    """Tests that fine-grained stage metrics are recorded accurately."""

    def test_stage_metrics_recorded(self):
        engine = OpenVINOWhisperSTT(device="NPU")
        engine._is_loaded = True
        mock_pipe = MagicMock()
        mock_res = MagicMock()
        mock_res.texts = ["open chrome"]
        mock_res.scores = [-0.1]
        mock_res.chunks = []
        mock_pipe.generate.return_value = mock_res
        mock_pipe.get_generation_config.return_value = MagicMock()
        engine._pipeline = mock_pipe

        audio = np.ones(16000 * 2, dtype=np.float32) * 0.05
        res = engine.transcribe(audio)

        metrics = engine.last_metrics
        assert metrics["provider"] == "OPENVINO"
        assert metrics["device"] == "NPU"
        assert metrics["decision"] == "ACCEPT"
        assert metrics["audio_duration_sec"] == 2.0
        assert metrics["preprocessing_sec"] >= 0.0
        assert metrics["inference_sec"] >= 0.0
        assert metrics["postprocessing_sec"] >= 0.0
        assert metrics["gating_sec"] >= 0.0
        assert metrics["total_latency_sec"] >= 0.0
        assert metrics["rtf"] >= 0.0
