"""
Configuration and Path Management for Isolated Wake-Word Testing.

This module resolves paths robustly relative to the project root and defines
the operational constants for the test harness without importing or depending
on any Sam production code.
"""

from pathlib import Path
import os
import sys

# Directory Structure Resolution
TEST_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = TEST_DIR.parents[1]

# Model Paths
MODEL_ONNX_PATH = PROJECT_ROOT / "models" / "wakeword" / "hey_sam.onnx"
MODEL_TFLITE_PATH = PROJECT_ROOT / "models" / "wakeword" / "hey_sam.tflite"

# OpenWakeWord Shared Resource Fallback Paths (e.g. from agent environment)
AGENT_OWW_RESOURCES = (
    PROJECT_ROOT / "agent" / "Lib" / "site-packages" / "openwakeword" / "resources" / "models"
)

# Output Paths
RECORDINGS_DIR = TEST_DIR / "recordings"
RESULTS_DIR = TEST_DIR / "results"
RESULTS_CSV_PATH = RESULTS_DIR / "wakeword_results.csv"

# Audio Constraints
SAMPLE_RATE = 16000          # 16,000 Hz
CHANNELS = 1                 # Mono
SAMPLE_WIDTH = 2             # 16-bit PCM (2 bytes per sample)
CHUNK_DURATION_MS = 80       # 80 ms per inference chunk
CHUNK_SAMPLES = int(SAMPLE_RATE * (CHUNK_DURATION_MS / 1000.0))  # 1280 samples

# Evaluation Defaults
DEFAULT_THRESHOLD = 0.50
DEFAULT_DISPLAY_INTERVAL = 0.10  # Seconds between terminal score prints


def ensure_directories():
    """Ensure output directories exist."""
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)


def validate_model_path() -> tuple[bool, str]:
    """Check if the target ONNX model exists and is readable."""
    if not MODEL_ONNX_PATH.exists():
        return False, f"Model file not found at: {MODEL_ONNX_PATH}"
    if not os.access(MODEL_ONNX_PATH, os.R_OK):
        return False, f"Model file exists but is not readable: {MODEL_ONNX_PATH}"
    return True, str(MODEL_ONNX_PATH)
