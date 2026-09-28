"""
Focused tests proving STT hardware and configuration resolution ordering.

Invariants Verified:
  A. Configuration is resolved before STT initialization.
  B. A selected NPU configuration does not initialize Faster-Whisper.
  C. A selected CPU configuration does not initialize OpenVINO NPU.
  D. AUTO resolves to the available provider before model initialization.
  E. Only one STT provider/model is initialized per startup sequence.
  F. Existing NPU cache/provider behavior remains intact.
"""

import os
import unittest
from unittest.mock import MagicMock, patch

from config.settings import (
    detect_stt_hardware,
    resolve_effective_stt_config,
    get_stt_provider,
    get_stt_model,
)
from providers.stt.stt_provider import (
    STTRouter,
    initialize_stt_provider,
    get_active_stt_engine,
)


class TestSTTStartupResolution(unittest.TestCase):
    """Test suite for developer configuration and startup resolution."""

    def setUp(self):
        STTRouter.reset()
        # Clear environment overrides
        for k in list(os.environ.keys()):
            if k.startswith("SAM_STT_") or k == "SAM_OPENVINO_MODEL_PATH":
                del os.environ[k]

    def tearDown(self):
        STTRouter.reset()
        for k in list(os.environ.keys()):
            if k.startswith("SAM_STT_") or k == "SAM_OPENVINO_MODEL_PATH":
                del os.environ[k]

    def test_requirement_a_configuration_resolved_before_stt_initialization(self):
        """A. Proves configuration resolution happens BEFORE STT initialization."""
        call_order = []

        def mock_resolve(*args, **kwargs):
            call_order.append("resolve_config")
            return {
                "provider": "OPENVINO",
                "device": "NPU",
                "model": "large-v3",
                "openvino_model_path": "models/stt/openvino-whisper-large-v3-int8",
                "openvino_cache_dir": "models/cache/openvino",
                "enable_cache": True,
                "language": "en",
            }

        def mock_get_engine(*args, **kwargs):
            call_order.append("init_openvino_engine")
            mock_engine = MagicMock()
            mock_engine.is_running = True
            return mock_engine

        with patch("config.settings.resolve_effective_stt_config", side_effect=mock_resolve):
            with patch("providers.stt.openvino_whisper.get_openvino_stt_engine", side_effect=mock_get_engine):
                provider = initialize_stt_provider()

        self.assertEqual(call_order, ["resolve_config", "init_openvino_engine"])
        self.assertIsNotNone(provider)

    def test_requirement_b_npu_config_does_not_initialize_faster_whisper(self):
        """B. Proves a selected NPU configuration does NOT initialize Faster-Whisper."""
        npu_config = {
            "provider": "OPENVINO",
            "device": "NPU",
            "model": "large-v3",
            "openvino_model_path": "models/stt/openvino-whisper-large-v3-int8",
            "openvino_cache_dir": "models/cache/openvino",
            "enable_cache": True,
            "language": "en",
        }

        mock_fw_engine = MagicMock()
        mock_ov_engine = MagicMock()
        mock_ov_engine.is_running = True

        with patch("providers.stt.faster_whisper.get_stt_engine", return_value=mock_fw_engine) as mock_fw_get:
            with patch("providers.stt.openvino_whisper.get_openvino_stt_engine", return_value=mock_ov_engine) as mock_ov_get:
                provider = initialize_stt_provider(npu_config)

                mock_ov_get.assert_called_once()
                mock_fw_get.assert_not_called()
                mock_fw_engine.start.assert_not_called()
                self.assertEqual(provider.provider_name, "OpenVINO Whisper (NPU)")

    def test_requirement_c_cpu_config_does_not_initialize_openvino_npu(self):
        """C. Proves a selected Faster-Whisper CPU configuration does NOT initialize OpenVINO NPU."""
        cpu_config = {
            "provider": "FASTER_WHISPER",
            "device": "CPU",
            "model": "large-v3",
            "compute_type": "int8",
            "language": "en",
        }

        mock_fw_engine = MagicMock()
        mock_fw_engine.is_running = True
        mock_ov_engine = MagicMock()

        with patch("providers.stt.faster_whisper.get_stt_engine", return_value=mock_fw_engine) as mock_fw_get:
            with patch("providers.stt.openvino_whisper.get_openvino_stt_engine", return_value=mock_ov_engine) as mock_ov_get:
                provider = initialize_stt_provider(cpu_config)

                mock_fw_get.assert_called_once()
                mock_ov_get.assert_not_called()
                mock_ov_engine.start.assert_not_called()
                self.assertEqual(provider.provider_name, "Faster-Whisper (Local)")

    def test_requirement_d_auto_resolves_provider_before_model_initialization(self):
        """D. Proves AUTO resolves to the best available provider before model initialization."""
        # Case 1: NPU is available -> resolves to OPENVINO NPU
        with patch("config.settings.detect_stt_hardware", return_value={"openvino_devices": ["CPU", "GPU", "NPU"]}):
            with patch("config.settings.load_settings", return_value={"stt": {"device": "AUTO", "provider": "openvino"}}):
                effective = resolve_effective_stt_config()
                self.assertEqual(effective["provider"], "OPENVINO")
                self.assertEqual(effective["device"], "NPU")

        # Case 2: Only GPU is available -> resolves to OPENVINO GPU
        with patch("config.settings.detect_stt_hardware", return_value={"openvino_devices": ["CPU", "GPU"]}):
            with patch("config.settings.load_settings", return_value={"stt": {"device": "AUTO", "provider": "openvino"}}):
                effective = resolve_effective_stt_config()
                self.assertEqual(effective["provider"], "OPENVINO")
                self.assertEqual(effective["device"], "GPU")

        # Case 3: No accelerators (only CPU) -> resolves to FASTER_WHISPER CPU
        with patch("config.settings.detect_stt_hardware", return_value={"openvino_devices": ["CPU"]}):
            with patch("config.settings.load_settings", return_value={"stt": {"device": "AUTO", "provider": "openvino"}}):
                effective = resolve_effective_stt_config()
                self.assertEqual(effective["provider"], "FASTER_WHISPER")
                self.assertEqual(effective["device"], "cpu")

    def test_requirement_e_only_one_stt_provider_initialized(self):
        """E. Proves only ONE STT provider and model is initialized during bootstrap."""
        npu_config = {
            "provider": "OPENVINO",
            "device": "NPU",
            "model": "large-v3",
            "openvino_model_path": "models/stt/openvino-whisper-large-v3-int8",
            "openvino_cache_dir": "models/cache/openvino",
            "enable_cache": True,
        }

        mock_ov_engine = MagicMock()
        mock_fw_engine = MagicMock()

        with patch("providers.stt.openvino_whisper.get_openvino_stt_engine", return_value=mock_ov_engine) as mock_ov:
            with patch("providers.stt.faster_whisper.get_stt_engine", return_value=mock_fw_engine) as mock_fw:
                # 1. Initialize STT provider once
                provider1 = initialize_stt_provider(npu_config)
                # 2. Get active engine from various submodules
                engine = get_active_stt_engine()

                self.assertEqual(mock_ov.call_count, 2)  # initialize_stt_provider + get_active_stt_engine
                self.assertEqual(mock_fw.call_count, 0)  # Faster-Whisper never called
                self.assertIsNotNone(provider1)

    def test_requirement_f_npu_cache_behavior_intact(self):
        """F. Proves NPU cache settings and directory resolution remain intact."""
        os.environ["SAM_STT_DEVICE"] = "NPU"
        os.environ["SAM_STT_ENABLE_CACHE"] = "true"
        os.environ["SAM_STT_CACHE_DIR"] = "custom/cache/path"

        effective = resolve_effective_stt_config()
        self.assertEqual(effective["provider"], "OPENVINO")
        self.assertEqual(effective["device"], "NPU")
        self.assertTrue(effective["enable_cache"])
        self.assertEqual(effective["openvino_cache_dir"], "custom/cache/path")


if __name__ == "__main__":
    unittest.main()
