"""
Unit and Integration Tests for OpenVINO Compiled-Model Caching & Safe Invalidation.
"""

import os
import json
import time
import pytest
import numpy as np
from unittest.mock import patch, MagicMock

from providers.stt.openvino_whisper import (
    OpenVINOWhisperSTT,
    get_openvino_stt_engine,
    reset_openvino_stt_engine,
    _compute_model_fingerprint,
)


class TestOpenVINOCacheLifecycleAndManifest:
    """Tests for cache directory layout, manifest creation, and hit/miss detection."""

    @pytest.fixture(autouse=True)
    def setup_teardown(self, tmp_path):
        reset_openvino_stt_engine()
        self.tmp_cache_root = str(tmp_path / "cache")
        self.tmp_model_dir = str(tmp_path / "model")
        os.makedirs(self.tmp_model_dir, exist_ok=True)
        # Create dummy model file
        with open(os.path.join(self.tmp_model_dir, "openvino_encoder_model.xml"), "w") as f:
            f.write("<xml></xml>")
        yield
        reset_openvino_stt_engine()

    def test_cache_directory_structure(self):
        engine = OpenVINOWhisperSTT(
            model_path=self.tmp_model_dir,
            device="NPU",
            cache_dir=self.tmp_cache_root,
            enable_cache=True,
        )
        npu_cache = engine.get_device_cache_dir("NPU")
        assert "npu" in npu_cache.lower()
        assert os.path.basename(npu_cache) == os.path.basename(self.tmp_model_dir)

    def test_first_run_cache_miss_creates_manifest(self):
        engine = OpenVINOWhisperSTT(
            model_path=self.tmp_model_dir,
            device="GPU",
            cache_dir=self.tmp_cache_root,
            enable_cache=True,
        )
        dev_cache = engine.get_device_cache_dir("GPU")
        assert engine._is_cache_valid(dev_cache, "GPU") is False

        # Mock successful pipeline initialization
        with patch("openvino_genai.WhisperPipeline") as mock_pipe_cls:
            mock_pipe_cls.return_value = MagicMock()
            loaded = engine.start()
            assert loaded is True
            assert engine.last_cache_status == "MISS"
            assert os.path.exists(os.path.join(dev_cache, "cache_manifest.json"))

            # Read manifest
            with open(os.path.join(dev_cache, "cache_manifest.json"), "r") as mf:
                manifest = json.load(mf)
                assert manifest["device"] == "GPU"
                assert manifest["status"] == "VALID"

    def test_subsequent_run_cache_hit(self):
        engine = OpenVINOWhisperSTT(
            model_path=self.tmp_model_dir,
            device="GPU",
            cache_dir=self.tmp_cache_root,
            enable_cache=True,
        )
        dev_cache = engine.get_device_cache_dir("GPU")
        os.makedirs(dev_cache, exist_ok=True)
        # Add a simulated compiled blob
        with open(os.path.join(dev_cache, "12345.blob"), "wb") as bf:
            bf.write(b"compiled_blob_binary_data")
        # Write valid manifest
        engine._write_cache_manifest(dev_cache, "GPU")

        assert engine._is_cache_valid(dev_cache, "GPU") is True

        with patch("openvino_genai.WhisperPipeline") as mock_pipe_cls:
            mock_pipe_cls.return_value = MagicMock()
            loaded = engine.start()
            assert loaded is True
            assert engine.last_cache_status == "HIT"

    def test_cache_invalidation_on_version_mismatch(self):
        engine = OpenVINOWhisperSTT(
            model_path=self.tmp_model_dir,
            device="GPU",
            cache_dir=self.tmp_cache_root,
            enable_cache=True,
        )
        dev_cache = engine.get_device_cache_dir("GPU")
        os.makedirs(dev_cache, exist_ok=True)
        with open(os.path.join(dev_cache, "12345.blob"), "wb") as bf:
            bf.write(b"blob")
        
        # Write outdated manifest
        manifest_data = {
            "device": "GPU",
            "model_path": self.tmp_model_dir,
            "model_fingerprint": "old_fingerprint",
            "openvino_version": "2024.1.0",
            "openvino_genai_version": "2024.1.0",
            "created_at": time.time() - 100000,
            "status": "VALID",
        }
        with open(os.path.join(dev_cache, "cache_manifest.json"), "w") as mf:
            json.dump(manifest_data, mf)

        assert engine._is_cache_valid(dev_cache, "GPU") is False

    def test_corrupted_cache_recovery(self):
        engine = OpenVINOWhisperSTT(
            model_path=self.tmp_model_dir,
            device="GPU",
            cache_dir=self.tmp_cache_root,
            enable_cache=True,
        )
        dev_cache = engine.get_device_cache_dir("GPU")
        os.makedirs(dev_cache, exist_ok=True)
        with open(os.path.join(dev_cache, "corrupt.blob"), "wb") as bf:
            bf.write(b"corrupt")
        engine._write_cache_manifest(dev_cache, "GPU")

        # First load attempt fails due to corrupt cache, second succeeds (cold recompile)
        call_count = [0]
        def mock_pipeline_init(model_path, device, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                raise RuntimeError("Corrupt blob load failed")
            return MagicMock()

        with patch("openvino_genai.WhisperPipeline", side_effect=mock_pipeline_init):
            loaded = engine.start()
            assert loaded is True
            assert call_count[0] == 2
            assert engine.last_cache_status == "MISS"

    def test_cache_disabled_mode(self):
        engine = OpenVINOWhisperSTT(
            model_path=self.tmp_model_dir,
            device="GPU",
            cache_dir=self.tmp_cache_root,
            enable_cache=False,
        )
        with patch("openvino_genai.WhisperPipeline") as mock_pipe_cls:
            mock_pipe_cls.return_value = MagicMock()
            loaded = engine.start()
            assert loaded is True
            assert engine.last_cache_status == "DISABLED"
            # Verify CACHE_DIR was not passed
            mock_pipe_cls.assert_called_once_with(self.tmp_model_dir, device="GPU")
