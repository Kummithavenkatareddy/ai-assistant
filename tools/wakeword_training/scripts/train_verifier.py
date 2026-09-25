"""
Official OpenWakeWord Custom Speaker Verifier Training Script for Sam.

Trains a user-specific speaker verifier (.pkl) on positive "Hey Sam" recordings
and negative speech clips using the official openWakeWord custom verifier framework.

Usage Example:
    python tools/wakeword_training/scripts/train_verifier.py \
        --model models/wakeword/hey_sam.onnx \
        --positive-dir tools/wakeword_training/positive \
        --negative-dir tools/wakeword_training/negative \
        --output models/wakeword/hey_sam_speaker.pkl
"""

import os
import sys
import glob
import wave
import argparse
import pickle


def validate_clip(filepath: str) -> None:
    """Validates that audio clip matches openWakeWord requirements (16kHz, mono, 16-bit PCM)."""
    if not os.path.exists(filepath):
        raise FileNotFoundError(f"Audio file does not exist: {filepath}")

    with wave.open(filepath, "rb") as wf:
        n_ch = wf.getnchannels()
        samp_width = wf.getsampwidth()
        rate = wf.getframerate()
        n_frames = wf.getnframes()

        if n_ch != 1:
            raise ValueError(f"File {filepath} has {n_ch} channels. Must be single-channel (mono).")
        if samp_width != 2:
            raise ValueError(f"File {filepath} has sample width of {samp_width*8} bits. Must be 16-bit PCM.")
        if rate != 16000:
            raise ValueError(f"File {filepath} has sample rate of {rate} Hz. Must be exactly 16000 Hz.")
        if n_frames == 0:
            raise ValueError(f"File {filepath} contains 0 frames (empty file).")


def main():
    parser = argparse.ArgumentParser(description="Train custom OpenWakeWord speaker verifier for Sam.")
    parser.add_argument("--model", required=True, help="Path to base wake word model (.onnx).")
    parser.add_argument("--positive-dir", required=True, help="Directory containing positive 'Hey Sam' WAV recordings.")
    parser.add_argument("--negative-dir", required=True, help="Directory containing negative speech WAV recordings.")
    parser.add_argument("--output", default="models/wakeword/hey_sam_speaker.pkl", help="Output path for verifier (.pkl).")

    args = parser.parse_args()

    print("==================================================")
    print("  Sam Speaker Verifier Training")
    print("==================================================")
    print(f"Base model:     {args.model}")
    print(f"Positive dir:   {args.positive_dir}")
    print(f"Negative dir:   {args.negative_dir}")
    print(f"Output path:    {args.output}")
    print("==================================================")

    # 1. Validate base model
    if not os.path.exists(args.model):
        print(f"[ERROR] Base model not found: '{args.model}'")
        print("Please train or provide the base ONNX model first.")
        sys.exit(1)

    # 2. Collect audio clips
    pos_files = sorted(glob.glob(os.path.join(args.positive_dir, "*.wav")))
    neg_files = sorted(glob.glob(os.path.join(args.negative_dir, "*.wav")))

    if not pos_files:
        print(f"[ERROR] No .wav files found in positive directory: {args.positive_dir}")
        sys.exit(1)
    if not neg_files:
        print(f"[ERROR] No .wav files found in negative directory: {args.negative_dir}")
        sys.exit(1)

    print(f"[INFO] Found {len(pos_files)} positive clips and {len(neg_files)} negative clips.")

    # 3. Validate every clip before training
    print("[INFO] Validating all audio clips (16kHz, mono, 16-bit PCM)...")
    for f in pos_files:
        try:
            validate_clip(f)
        except Exception as exc:
            print(f"[ERROR] Positive clip validation failed: {exc}")
            sys.exit(1)

    for f in neg_files:
        try:
            validate_clip(f)
        except Exception as exc:
            print(f"[ERROR] Negative clip validation failed: {exc}")
            sys.exit(1)

    print("✓ All clips passed format validation.")

    # 4. Train verifier using official openWakeWord framework
    try:
        from openwakeword import train_custom_verifier
    except ImportError:
        print("[ERROR] openwakeword package is not installed or missing train_custom_verifier.")
        sys.exit(1)

    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)

    print("\n[INFO] Starting OpenWakeWord speaker verifier training...")
    try:
        train_custom_verifier(
            positive_reference_clips=pos_files,
            negative_reference_clips=neg_files,
            output_path=args.output,
            model_name=args.model,
            inference_framework="onnx",
        )
    except Exception as exc:
        print(f"[ERROR] Verifier training failed: {exc}")
        sys.exit(1)

    # 5. Verify output file
    if os.path.exists(args.output):
        size_bytes = os.path.getsize(args.output)
        try:
            with open(args.output, "rb") as f:
                loaded = pickle.load(f)
            print(f"\n✓ Training successful! Saved verifier model: {args.output} ({size_bytes} bytes)")
            print(f"  Model type: {type(loaded).__name__}")
        except Exception as exc:
            print(f"[ERROR] Generated verifier file could not be re-loaded: {exc}")
            sys.exit(1)
    else:
        print(f"[ERROR] Expected output file {args.output} was not created.")
        sys.exit(1)

    print("\n==================================================")
    print("Next step: Set in config/settings.json or environment:")
    print("  SAM_WAKEWORD_MODE=custom  (or auto)")
    print(f"  SAM_WAKEWORD_VERIFIER_PATH={args.output}")
    print("==================================================")


if __name__ == "__main__":
    main()
