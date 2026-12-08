"""Standalone Phase 10R Diagnostic Script for Trained Hey SAM ONNX Model & Signal Pipeline.

Usage:
    python scripts/diagnose_wakeword_model.py
    python scripts/diagnose_wakeword_model.py --list-devices
"""

from __future__ import annotations

import argparse
import os
import sys
import wave
from pathlib import Path
from typing import Dict, Any, List

import numpy as np
import onnxruntime as ort

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from providers.wakeword.openwakeword_provider import OpenWakeWordDetector  # noqa: E402
from services.audio.audio_utils import (  # noqa: E402
    compute_pcm_signal_stats,
    is_virtual_audio_device_name,
)


def inspect_onnx_metadata(model_path: Path) -> Dict[str, Any]:
    sess = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
    return {
        "model_path": str(model_path),
        "file_size_bytes": model_path.stat().st_size,
        "inputs": [{"name": i.name, "shape": i.shape, "type": i.type} for i in sess.get_inputs()],
        "outputs": [{"name": o.name, "shape": o.shape, "type": o.type} for o in sess.get_outputs()],
    }


def load_wav_16k_mono_int16(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wf:
        ch = wf.getnchannels()
        sr = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    arr = np.frombuffer(raw, dtype=np.int16)
    if ch > 1:
        arr = arr.reshape(-1, ch).mean(axis=1).astype(np.int16)
    if sr != 16000 and len(arr) > 0:
        import scipy.signal
        n_target = int(len(arr) * 16000 / sr)
        arr = np.clip(scipy.signal.resample(arr.astype(np.float32), n_target), -32768, 32767).astype(np.int16)
    return arr


def score_stream(detector: OpenWakeWordDetector, int16_audio: np.ndarray) -> Dict[str, Any]:
    detector.reset(clear_preprocessor=True)
    padded = np.concatenate([int16_audio, np.zeros(9600, dtype=np.int16)])
    scores: List[float] = []
    confirmed = 0
    candidates = 0
    for idx in range(0, len(padded) - 1280 + 1, 1280):
        chunk = padded[idx : idx + 1280]
        res = detector.feed_audio(chunk)
        scores.append(float(detector._latest_score))
        if res:
            candidates += 1
            if res.get("status") == "WAKE_CONFIRMED":
                confirmed += 1
    stats = compute_pcm_signal_stats(int16_audio, sample_rate=16000, channels=1)
    return {
        **stats,
        "frames_evaluated": len(scores),
        "max_score": round(max(scores) if scores else 0.0, 4),
        "p95_score": round(float(np.percentile(scores, 95)) if scores else 0.0, 4),
        "last_score": round(scores[-1] if scores else 0.0, 4),
        "hits_above_threshold": sum(s >= detector.wake_threshold for s in scores),
        "confirmed_events": confirmed,
    }


def list_pyaudio_input_devices() -> None:
    from services.audio.pyaudio_compat import pyaudio
    pa = pyaudio.PyAudio()
    try:
        for i in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(i)
            if info.get("maxInputChannels", 0) > 0:
                name = info.get("name", "")
                api = pa.get_host_api_info_by_index(info.get("hostApi", 0)).get("name", "")
                virt = is_virtual_audio_device_name(name)
                print(
                    f"[{i:2d}] api={api:<19} rate={int(info.get('defaultSampleRate', 0)):>5} "
                    f"ch={info.get('maxInputChannels')} virtual={str(virt):<5} name={name}"
                )
    finally:
        pa.terminate()


def main() -> int:
    parser = argparse.ArgumentParser(description="Diagnose trained hey_sam.onnx model and pipeline")
    parser.add_argument("--model", default="models/wakeword/hey_sam.onnx")
    parser.add_argument("--threshold", type=float, default=0.38)
    parser.add_argument("--list-devices", action="store_true")
    args = parser.parse_args()

    model_path = ROOT / args.model
    if args.list_devices:
        print("=== Input Audio Devices ===")
        list_pyaudio_input_devices()

    print("=== ONNX Metadata ===")
    meta = inspect_onnx_metadata(model_path)
    print(meta)

    det = OpenWakeWordDetector(model_path=str(model_path), wake_threshold=args.threshold)
    assert det.start(), f"Failed to start OpenWakeWordDetector for {model_path}"

    print("\n=== Controlled Audio Signal & Wakeword Scoring ===")
    silence = np.zeros(16000 * 2, dtype=np.int16)
    print("SILENCE:", score_stream(det, silence))

    rng = np.random.default_rng(42)
    noise = (rng.normal(0.0, 0.005, size=16000 * 2) * 32767.0).astype(np.int16)
    print("LOW_NOISE:", score_stream(det, noise))

    samples = [
        "tools/wakeword_testing/recordings/synthetic_neg.wav",
        "tools/wakeword_testing/recordings/test_mic_rec_20260925_121326.wav",
        "tools/wakeword_testing/recordings/hey_sam_test_20260925_125001.wav",
    ]
    for rel in samples:
        wav_path = ROOT / rel
        if wav_path.exists():
            arr = load_wav_16k_mono_int16(wav_path)
            print(f"{rel}:", score_stream(det, arr))

    det.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
