"""
Standalone Training Audio Recording Utility for Sam Personalized Wake Word.

Records 16kHz mono 16-bit WAV samples for positive, negative, or background speech.
Does not require the production assistant or wake engine to run.

Usage Examples:
    # Record 30 positive "Hey Sam" clips:
    python tools/wakeword_training/scripts/record_samples.py --mode positive --count 30

    # Record 30 negative background speech clips:
    python tools/wakeword_training/scripts/record_samples.py --mode negative --count 30

    # Custom phrase and duration:
    python tools/wakeword_training/scripts/record_samples.py --phrase "hey sam" --duration 2.0 --count 20
"""

import os
import sys
import time
import argparse
import wave
import numpy as np

try:
    import pyaudiowpatch as pyaudio
except ImportError:
    try:
        import pyaudio
    except ImportError:
        pyaudio = None


SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2  # 16-bit


def validate_wav_file(filepath: str) -> bool:
    """Verifies that the generated WAV file matches openWakeWord training requirements."""
    if not os.path.exists(filepath):
        return False
    try:
        with wave.open(filepath, "rb") as wf:
            n_ch = wf.getnchannels()
            samp_width = wf.getsampwidth()
            rate = wf.getframerate()
            n_frames = wf.getnframes()

            if n_ch != 1 or samp_width != 2 or rate != 16000:
                print(f"[ERROR] Invalid audio format in {filepath}: {n_ch}ch, {samp_width*8}bit, {rate}Hz")
                return False
            if n_frames == 0:
                print(f"[ERROR] Audio file is empty: {filepath}")
                return False
        return True
    except Exception as exc:
        print(f"[ERROR] Could not read WAV file {filepath}: {exc}")
        return False


def record_clip(p: pyaudio.PyAudio, duration: float = 2.0, device_index: int = None) -> bytes:
    """Records duration seconds of audio at 16kHz mono int16."""
    chunk_size = 1024
    stream = p.open(
        format=pyaudio.paInt16,
        channels=CHANNELS,
        rate=SAMPLE_RATE,
        input=True,
        input_device_index=device_index,
        frames_per_buffer=chunk_size,
    )
    frames = []
    num_chunks = int(SAMPLE_RATE / chunk_size * duration)
    try:
        for _ in range(num_chunks):
            data = stream.read(chunk_size, exception_on_overflow=False)
            frames.append(data)
    finally:
        stream.stop_stream()
        stream.close()

    return b"".join(frames)


def main():
    parser = argparse.ArgumentParser(description="Record wake word training samples for Sam.")
    parser.add_argument("--mode", choices=["positive", "negative", "background"], default="positive",
                        help="Recording mode: 'positive' (Hey Sam), 'negative' (other speech), or 'background'.")
    parser.add_argument("--phrase", default="hey sam", help="Target wake phrase to display.")
    parser.add_argument("--count", type=int, default=30, help="Number of samples to record.")
    parser.add_argument("--duration", type=float, default=2.0, help="Duration of each recording in seconds.")
    parser.add_argument("--output", default=None, help="Target directory (defaults to tools/wakeword_training/<mode>/).")
    parser.add_argument("--device", type=int, default=None, help="Microphone device index.")

    args = parser.parse_args()

    if pyaudio is None:
        print("[ERROR] PyAudio is not installed. Please install pyaudio to record audio.")
        sys.exit(1)

    # Resolve output directory
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    target_dir = args.output or os.path.join(base_dir, args.mode)
    os.makedirs(target_dir, exist_ok=True)

    print("==================================================")
    print("  Sam Wake Word Sample Recorder")
    print("==================================================")
    print(f"Mode:          {args.mode.upper()}")
    print(f"Phrase:        '{args.phrase}'" if args.mode == "positive" else f"Mode: {args.mode.upper()} (non-wake speech)")
    print(f"Target count:  {args.count}")
    print(f"Duration:      {args.duration:.1f}s per sample")
    print(f"Output dir:    {target_dir}")
    print("==================================================")

    p = pyaudio.PyAudio()
    recorded_count = 0

    try:
        for idx in range(1, args.count + 1):
            filename = f"{args.mode}_{idx:03d}.wav"
            out_path = os.path.join(target_dir, filename)

            prompt = f"Say: '{args.phrase}'" if args.mode == "positive" else "Say general conversational speech or phrases WITHOUT 'hey sam'"
            print(f"\n[{idx}/{args.count}] Ready to record {filename}")
            print(f"  Prompt: {prompt}")
            input("  Press ENTER and speak immediately... ")

            print(f"  ● Recording {args.duration:.1f}s ...", end="", flush=True)
            audio_bytes = record_clip(p, duration=args.duration, device_index=args.device)
            print(" [Done]")

            # Compute audio energy
            samples = np.frombuffer(audio_bytes, dtype=np.int16).astype(np.float32) / 32768.0
            rms = float(np.sqrt(np.mean(samples ** 2)))
            peak = float(np.max(np.abs(samples)))

            # Save WAV
            with wave.open(out_path, "wb") as wf:
                wf.setnchannels(CHANNELS)
                wf.setsampwidth(SAMPLE_WIDTH)
                wf.setframerate(SAMPLE_RATE)
                wf.writeframes(audio_bytes)

            is_valid = validate_wav_file(out_path)
            if is_valid:
                recorded_count += 1
                status = "GOOD" if peak > 0.05 else "LOW_VOLUME"
                print(f"  ✓ Saved: {filename} (rms={rms:.4f}, peak={peak:.4f}, status={status})")
            else:
                print(f"  ✗ Validation failed for {filename}. Retrying...")

    except KeyboardInterrupt:
        print("\n[INFO] Recording interrupted by user.")
    finally:
        p.terminate()

    print("\n==================================================")
    print(f"Recording session complete. Successfully recorded {recorded_count} samples in {target_dir}.")
    print("==================================================")


if __name__ == "__main__":
    main()
