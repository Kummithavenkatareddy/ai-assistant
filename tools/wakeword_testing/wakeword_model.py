"""
Isolated Wake-Word Model Loader and Inference Engine.

Wraps hey_sam.onnx via OpenWakeWord's Model interface to ensure proper
feature extraction (melspectrogram -> embedding -> ONNX classification head).
Inspects ONNX structure, validates file integrity, and reports model diagnostics.
"""

from pathlib import Path
from typing import Dict, Any, Optional, Tuple
import os
import sys

import numpy as np

try:
    import onnxruntime as ort
except ImportError:
    ort = None

try:
    import openwakeword
    from openwakeword.model import Model as OWWModel
except ImportError:
    openwakeword = None
    OWWModel = None

from config import (
    MODEL_ONNX_PATH,
    MODEL_TFLITE_PATH,
    AGENT_OWW_RESOURCES,
    SAMPLE_RATE,
    CHUNK_SAMPLES,
)


def get_environment_versions() -> Dict[str, str]:
    """Retrieve version information for ML and audio dependencies."""
    versions = {
        "python": sys.version.split()[0],
        "openwakeword": "Not installed",
        "onnxruntime": "Not installed",
        "numpy": np.__version__ if hasattr(np, "__version__") else "Unknown",
    }

    if openwakeword is not None:
        try:
            import importlib.metadata
            versions["openwakeword"] = importlib.metadata.version("openwakeword")
        except Exception:
            versions["openwakeword"] = getattr(openwakeword, "__version__", "Installed")

    if ort is not None:
        versions["onnxruntime"] = getattr(ort, "__version__", "Installed")

    return versions


def inspect_onnx_model(model_path: Path = MODEL_ONNX_PATH) -> Dict[str, Any]:
    """
    Validate and inspect the ONNX model structure using ONNX Runtime.
    """
    if not model_path.exists():
        raise FileNotFoundError(f"ONNX model not found at: {model_path}")

    if ort is None:
        raise RuntimeError("onnxruntime is required to inspect the ONNX model.")

    sess_options = ort.SessionOptions()
    sess_options.log_severity_level = 3  # Quiet logs
    session = ort.InferenceSession(str(model_path), sess_options=sess_options, providers=["CPUExecutionProvider"])

    inputs = []
    for inp in session.get_inputs():
        inputs.append({
            "name": inp.name,
            "shape": inp.shape,
            "type": inp.type,
        })

    outputs = []
    for out in session.get_outputs():
        outputs.append({
            "name": out.name,
            "shape": out.shape,
            "type": out.type,
        })

    return {
        "file_size_bytes": model_path.stat().st_size,
        "inputs": inputs,
        "outputs": outputs,
    }


def print_startup_banner(
    device_name: str,
    threshold: float,
    model_path: Path = MODEL_ONNX_PATH,
) -> None:
    """Print the required startup diagnostics banner according to Step 12."""
    versions = get_environment_versions()
    onnx_exists = model_path.exists()
    tflite_exists = MODEL_TFLITE_PATH.exists()

    backend_name = "onnxruntime (CPUExecutionProvider)"
    if ort is not None:
        avail_providers = ort.get_available_providers()
        backend_name = f"onnxruntime ({', '.join(avail_providers)})"

    print("=" * 60)
    print("SAM WAKE-WORD ISOLATED TEST")
    print("=" * 60)
    print("Model:")
    print(f"  {model_path.name}")
    print()
    print("Model exists:")
    print(f"  {'YES' if onnx_exists else 'NO'}")
    print()
    print("Model format:")
    print("  ONNX")
    print()
    print("Inference backend:")
    print(f"  {backend_name}")
    print()
    print("Audio:")
    print(f"  {SAMPLE_RATE} Hz")
    print("  mono")
    print("  int16")
    print()
    print("Device:")
    print(f"  {device_name}")
    print()
    print("Threshold:")
    print(f"  {threshold:.2f}")
    print("=" * 60)
    print("Environment Versions:")
    print(f"  OpenWakeWord: {versions['openwakeword']}")
    print(f"  NumPy:        {versions['numpy']}")
    print(f"  ONNX Runtime: {versions['onnxruntime']}")
    print(f"  Python:       {versions['python']}")
    print("Companion Models:")
    print(f"  hey_sam.tflite: {'Available on disk (not participating in ONNX test)' if tflite_exists else 'Not found'}")
    print("=" * 60 + "\n")


class WakeWordModelTester:
    """
    Manages loading and continuous prediction using OpenWakeWord's Model
    architecture for hey_sam.onnx.
    """

    def __init__(self, model_path: Path = MODEL_ONNX_PATH):
        self.model_path = Path(model_path).resolve()

        if not self.model_path.exists():
            raise FileNotFoundError(f"Wake-word model not found: {self.model_path}")

        if OWWModel is None:
            raise RuntimeError(
                "openwakeword package is not installed. Please install 'openwakeword' to test the model."
            )

        # Inspect ONNX model structure
        self.structure = inspect_onnx_model(self.model_path)
        print(f"[Model Loader] ONNX inspection successful:")
        for inp in self.structure["inputs"]:
            print(f"  Input:  '{inp['name']}' shape={inp['shape']} type={inp['type']}")
        for out in self.structure["outputs"]:
            print(f"  Output: '{out['name']}' shape={out['shape']} type={out['type']}")

        # Resolve preprocessor resources (melspectrogram & embedding models)
        melspec_arg = ""
        embed_arg = ""
        if AGENT_OWW_RESOURCES.exists():
            candidate_melspec = AGENT_OWW_RESOURCES / "melspectrogram.onnx"
            candidate_embed = AGENT_OWW_RESOURCES / "embedding_model.onnx"
            if candidate_melspec.exists():
                melspec_arg = str(candidate_melspec)
            if candidate_embed.exists():
                embed_arg = str(candidate_embed)

        init_kwargs = {
            "wakeword_models": [str(self.model_path)],
            "inference_framework": "onnx",
        }
        if melspec_arg:
            init_kwargs["melspec_model_path"] = melspec_arg
        if embed_arg:
            init_kwargs["embedding_model_path"] = embed_arg

        try:
            self.oww_model = OWWModel(**init_kwargs)
        except Exception as e:
            # If default resource load failed, stop and report the exact error
            raise RuntimeError(
                f"Failed to initialize OpenWakeWord Model with '{self.model_path.name}': {e}\n"
                "Please verify that OpenWakeWord acoustic feature models are present."
            ) from e

        # Determine model key in openwakeword dictionary (typically filename stem)
        self.model_key = self.model_path.stem
        if self.model_key not in self.oww_model.models:
            keys = list(self.oww_model.models.keys())
            if keys:
                self.model_key = keys[0]
            else:
                raise RuntimeError("OpenWakeWord failed to register any model key from hey_sam.onnx")

        print(f"[Model Loader] Registered model key: '{self.model_key}'")

    def predict(self, audio_chunk: np.ndarray) -> float:
        """
        Feeds a chunk of 16-bit PCM 16kHz audio samples to the model.
        Returns the raw confidence score for 'hey_sam' as float in [0.0, 1.0].
        """
        # Ensure 1D int16 array
        if audio_chunk.ndim != 1:
            audio_chunk = audio_chunk.flatten()

        if audio_chunk.dtype != np.int16:
            audio_chunk = audio_chunk.astype(np.int16)

        predictions = self.oww_model.predict(audio_chunk)
        raw_score = predictions.get(self.model_key, 0.0)
        return float(raw_score)

    def reset(self):
        """Reset internal prediction buffers."""
        try:
            if hasattr(self.oww_model, "reset"):
                self.oww_model.reset()
        except Exception:
            pass
