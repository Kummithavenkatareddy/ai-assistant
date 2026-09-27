"""
Evaluation Utility for Sam Personalized Wake Word System.

Evaluates base openWakeWord model and custom speaker verifier against test audio directories.
Measures:
- True detections & Missed detections
- False activations
- Verifier accept/reject counts
- Detection latencies (wake model, verifier, end-to-end)

Supports evaluation across separate categories:
  A. Enrolled voice saying "Hey Sam"
  B. Enrolled voice saying similar phrases ("Hey Pam", "Hey Dan", etc.)
  C. Other voices saying "Hey Sam"
  D. Other voices saying similar phrases
  E. Background noise
  F. Music
  G. Keyboard / mouse clicks
  H. Normal conversation
  I. Speech containing "Sam" alone

Usage Example:
    python tools/wakeword_training/scripts/evaluate_wakeword.py \
        --model models/wakeword/hey_sam.onnx \
        --verifier models/wakeword/hey_sam_speaker.pkl \
        --test-dir tools/wakeword_training/validation \
        --wake-threshold 0.5 \
        --verifier-threshold 0.5
"""

import os
import sys
import glob
import time
import wave
import argparse
import numpy as np

# Ensure project root is in sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from providers.wakeword.openwakeword_provider import OpenWakeWordDetector
from services.wakeword.speaker_verifier import SpeakerWakeVerifier


def read_wav_16k_mono(filepath: str) -> np.ndarray:
    """Reads WAV file and returns int16 numpy array."""
    with wave.open(filepath, "rb") as wf:
        n_ch = wf.getnchannels()
        samp_width = wf.getsampwidth()
        rate = wf.getframerate()
        frames = wf.readframes(wf.getnframes())

        arr = np.frombuffer(frames, dtype=np.int16)
        if n_ch > 1:
            arr = arr.reshape(-1, n_ch).mean(axis=1).astype(np.int16)
        return arr


def evaluate_clip(detector: OpenWakeWordDetector, audio_arr: np.ndarray, chunk_size: int = 1280):
    """Processes audio clip in 80ms chunks through the detector and returns detection metrics."""
    detector.reset()
    detected_event = None
    latencies = []

    for i in range(0, len(audio_arr) - chunk_size, chunk_size):
        chunk = audio_arr[i : i + chunk_size]
        t0 = time.perf_counter()
        event = detector.feed_audio(chunk)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        latencies.append(elapsed_ms)

        if event and event.get("status") == "WAKE_CONFIRMED":
            detected_event = event
            break

    avg_latency = float(np.mean(latencies)) if latencies else 0.0
    return detected_event, avg_latency


def main():
    parser = argparse.ArgumentParser(description="Evaluate personalized wake word system for Sam.")
    parser.add_argument("--model", required=True, help="Path to base hey_sam.onnx model.")
    parser.add_argument("--verifier", default=None, help="Path to custom speaker verifier .pkl (optional).")
    parser.add_argument("--test-dir", required=True, help="Directory containing test audio or categorized subfolders.")
    parser.add_argument("--wake-threshold", type=float, default=0.5, help="Wake model activation threshold.")
    parser.add_argument("--verifier-threshold", type=float, default=0.5, help="Speaker verifier confidence threshold.")

    args = parser.parse_args()

    print("==================================================")
    print("  Sam Personalized Wake Word Evaluation")
    print("==================================================")
    print(f"Base model:           {args.model}")
    print(f"Speaker verifier:     {args.verifier or 'None (Base Only)'}")
    print(f"Test directory:       {args.test_dir}")
    print(f"Wake threshold:       {args.wake_threshold:.2f}")
    print(f"Verifier threshold:   {args.verifier_threshold:.2f}")
    print("==================================================")

    # Initialize verifier if provided
    verifier = None
    if args.verifier and os.path.exists(args.verifier):
        verifier = SpeakerWakeVerifier(verifier_path=args.verifier, threshold=args.verifier_threshold)
        print(f"[INFO] Loaded speaker verifier from {args.verifier}")

    detector = OpenWakeWordDetector(
        model_path=args.model,
        wake_threshold=args.wake_threshold,
        verifier=verifier,
    )
    started = detector.start()
    if not started:
        print(f"[ERROR] Failed to initialize detector with model '{args.model}'")
        sys.exit(1)

    # Locate categories (either subdirectories or root test-dir)
    categories = [d for d in os.listdir(args.test_dir) if os.path.isdir(os.path.join(args.test_dir, d))]
    if not categories:
        categories = ["default"]

    results_by_cat = {}

    for cat in categories:
        cat_dir = os.path.join(args.test_dir, cat) if cat != "default" else args.test_dir
        wav_files = sorted(glob.glob(os.path.join(cat_dir, "*.wav")))
        if not wav_files:
            continue

        cat_metrics = {
            "total_clips": len(wav_files),
            "wake_candidates": 0,
            "wake_confirmed": 0,
            "verifier_rejected": 0,
            "latencies_ms": [],
        }

        print(f"\n[Evaluating Category] '{cat}' ({len(wav_files)} clips)...")
        for f in wav_files:
            try:
                audio = read_wav_16k_mono(f)
                event, lat_ms = evaluate_clip(detector, audio)
                cat_metrics["latencies_ms"].append(lat_ms)

                if event:
                    cat_metrics["wake_confirmed"] += 1
                else:
                    if detector._candidate_count > cat_metrics["wake_candidates"]:
                        cat_metrics["verifier_rejected"] += 1

                cat_metrics["wake_candidates"] = detector._candidate_count
            except Exception as exc:
                print(f"  [WARN] Failed to process {f}: {exc}")

        results_by_cat[cat] = cat_metrics

    # Print summary report
    print("\n==================================================")
    print("  EVALUATION SUMMARY REPORT")
    print("==================================================")
    for cat, res in results_by_cat.items():
        total = res["total_clips"]
        confirmed = res["wake_confirmed"]
        rejected = res["verifier_rejected"]
        avg_lat = float(np.mean(res["latencies_ms"])) if res["latencies_ms"] else 0.0

        rate = (confirmed / total * 100.0) if total > 0 else 0.0
        print(f"\nCategory: [{cat.upper()}] (n={total})")
        print(f"  Confirmed Wake Events:   {confirmed}/{total} ({rate:.1f}%)")
        print(f"  Verifier Rejections:     {rejected}")
        print(f"  Avg Chunk Latency:       {avg_lat:.2f} ms")

    print("\n==================================================")
    print("Evaluation completed successfully.")
    print("==================================================")


if __name__ == "__main__":
    main()
