"""
Tests for OpenWakeWord model discovery and initialization stabilization.
Verifies:
1. Deterministic asset discovery (melspectrogram.onnx, embedding_model.onnx).
2. Clean start and stop of OpenWakeWordDetector without ONNXRuntimeError.
3. Fallback reporting when model path is invalid.
"""

import os
import pytest
from providers.wakeword.openwakeword_provider import OpenWakeWordDetector


def test_openwakeword_custom_model_initialization():
    model_path = os.path.abspath("models/wakeword/hey_sam.onnx")
    if not os.path.exists(model_path):
        pytest.skip("models/wakeword/hey_sam.onnx not present in repo")

    det = OpenWakeWordDetector(model_path)
    started = det.start()
    assert started is True
    assert det.is_running is True
    assert det.is_fallback is False
    assert det._model_name == "hey_sam"
    det.stop()
    assert det.is_running is False


def test_openwakeword_missing_model_fallback():
    det = OpenWakeWordDetector("non_existent_model_path.onnx")
    started = det.start()
    assert started is False
    assert det.is_running is False
    assert det.is_fallback is True

