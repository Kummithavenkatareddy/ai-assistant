"""
Isolated Wake-Word Test Runner for hey_sam.onnx.

Runs in complete isolation from Sam's production voice and runtime infrastructure.
Provides live continuous scoring, microphone selection, recording, WAV evaluation,
and evaluation dataset summarization.
"""

import argparse
from datetime import datetime
from pathlib import Path
import sys
import time

# Ensure test harness directory is on python path for clean isolated imports
CURRENT_DIR = Path(__file__).resolve().parent
if str(CURRENT_DIR) not in sys.path:
    sys.path.insert(0, str(CURRENT_DIR))

from config import (
    MODEL_ONNX_PATH,
    RECORDINGS_DIR,
    RESULTS_CSV_PATH,
    DEFAULT_THRESHOLD,
    DEFAULT_DISPLAY_INTERVAL,
    validate_model_path,
    ensure_directories,
)
from audio_capture import (
    list_audio_devices,
    print_audio_devices,
    select_input_device,
    MicrophoneStream,
    record_clip,
)
from wakeword_model import (
    print_startup_banner,
    WakeWordModelTester,
)
from evaluator import (
    evaluate_wav_file,
    evaluate_directory_or_file,
)
from result_logger import (
    print_summary,
    log_result,
)


def run_live_score_mode(
    device_index: int | None = None,
    threshold: float = DEFAULT_THRESHOLD,
    display_interval: float = DEFAULT_DISPLAY_INTERVAL,
):
    """
    Continuous live scoring mode:
    Microphone -> 16kHz mono -> hey_sam.onnx -> raw score -> terminal output.
    """
    valid, err_msg = validate_model_path()
    if not valid:
        print(f"\n[ERROR] Model validation failed: {err_msg}")
        sys.exit(1)

    # Resolve device for banner
    dev_info = select_input_device(device_index)
    device_label = f"[{dev_info['index']}] {dev_info['name']} ({dev_info['host_api']})"

    # Print required startup banner
    print_startup_banner(device_name=device_label, threshold=threshold)

    # Initialize model
    print("[1/2] Loading OpenWakeWord inference session...")
    tester = WakeWordModelTester(MODEL_ONNX_PATH)
    print("      Model loaded successfully.\n")

    # Start audio stream
    print("[2/2] Opening audio capture stream...")
    mic_stream = MicrophoneStream(device_index=device_index)
    mic_stream.start()

    print("\n" + "=" * 60)
    print("LIVE SCORING ACTIVE")
    print("Speak naturally or say 'Hey Sam' to observe score fluctuations.")
    print("Press Ctrl+C to stop.")
    print("=" * 60 + "\n")

    last_display_time = 0.0
    in_candidate_state = False

    try:
        while True:
            chunk = mic_stream.read_chunk()
            if chunk is None:
                time.sleep(0.01)
                continue

            score = tester.predict(chunk)
            current_time = time.time()
            now_str = datetime.now().strftime("%H:%M:%S")

            # Check threshold trigger
            if score >= threshold:
                print(f"[{now_str}] score={score:.4f}  <-- candidate", flush=True)
                if not in_candidate_state:
                    print("\n" + "-" * 50, flush=True)
                    print("EXPERIMENTAL WAKE CANDIDATE", flush=True)
                    print(f"score={score:.4f}", flush=True)
                    print(f"timestamp={datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", flush=True)
                    print("-" * 50 + "\n", flush=True)
                    in_candidate_state = True
                last_display_time = current_time
            else:
                in_candidate_state = False
                if current_time - last_display_time >= display_interval:
                    print(f"[{now_str}] score={score:.4f}", flush=True)
                    last_display_time = current_time

    except KeyboardInterrupt:
        print("\n\n[INFO] Live test stopped by user (Ctrl+C).")
    finally:
        mic_stream.close()
        print("[INFO] Audio stream closed safely.")


def run_recording_mode(
    duration: float = 3.0,
    device_index: int | None = None,
    label: str | None = None,
):
    """
    Record a test clip directly to tools/wakeword_testing/recordings/.
    """
    ensure_directories()
    timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
    clean_label = label.replace(" ", "_") if label else "test_clip"
    out_name = f"{clean_label}_{timestamp_str}.wav"
    out_path = RECORDINGS_DIR / out_name

    dev_info = select_input_device(device_index)
    print(f"\nTarget Recording Device: [{dev_info['index']}] {dev_info['name']}")
    print(f"Target File:             {out_path}")
    print(f"Clip Duration:           {duration:.1f} seconds")
    print("\nPreparing to record in 1 second...")
    time.sleep(1.0)

    record_clip(out_path, duration_seconds=duration, device_index=device_index)

    print("\nRecording saved successfully.")
    print("NOTE: Audio recordings remain strictly local and must not be committed to Git.")


def main():
    parser = argparse.ArgumentParser(
        description="Isolated Standalone Test Tool for hey_sam.onnx Wake-Word Model.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "--list-devices",
        action="store_true",
        help="List all available audio input devices and exit.",
    )
    parser.add_argument(
        "--device",
        type=int,
        default=None,
        help="Audio input device index to capture from (default: system default / microphone array).",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=DEFAULT_THRESHOLD,
        help=f"Experimental candidate wake threshold (default: {DEFAULT_THRESHOLD:.2f}).",
    )
    parser.add_argument(
        "--display-interval",
        type=float,
        default=DEFAULT_DISPLAY_INTERVAL,
        help=f"Terminal print throttling interval in seconds (default: {DEFAULT_DISPLAY_INTERVAL:.2f}s).",
    )
    parser.add_argument(
        "--record",
        action="store_true",
        help="Record a 16kHz mono WAV clip to tools/wakeword_testing/recordings/.",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=3.0,
        help="Duration in seconds for recording mode (default: 3.0s).",
    )
    parser.add_argument(
        "--evaluate",
        action="store_true",
        help="Run evaluation against local WAV file(s).",
    )
    parser.add_argument(
        "--audio",
        type=str,
        default=None,
        help="Path to a WAV file or folder of WAV files for evaluation.",
    )
    parser.add_argument(
        "--label",
        type=str,
        default=None,
        help="Label for recording or evaluation (e.g. 'positive', 'negative', 'hey sam', 'hey son').",
    )
    parser.add_argument(
        "--summary",
        action="store_true",
        help="Display summary statistics from tools/wakeword_testing/results/wakeword_results.csv.",
    )

    args = parser.parse_args()

    # 1. Device listing mode
    if args.list_devices:
        print_audio_devices()
        return

    # 2. Summary mode
    if args.summary:
        print_summary(threshold_override=args.threshold)
        return

    # 3. Recording mode
    if args.record:
        run_recording_mode(
            duration=args.duration,
            device_index=args.device,
            label=args.label,
        )
        return

    # 4. Evaluation mode
    if args.evaluate:
        valid, err_msg = validate_model_path()
        if not valid:
            print(f"[ERROR] {err_msg}")
            sys.exit(1)

        print("[Evaluating] Initializing WakeWordModelTester...")
        tester = WakeWordModelTester(MODEL_ONNX_PATH)

        if args.audio:
            target = Path(args.audio)
            if not target.exists():
                # Check relative to RECORDINGS_DIR
                candidate = RECORDINGS_DIR / target.name
                if candidate.exists():
                    target = candidate
                elif (RECORDINGS_DIR / target).exists():
                    target = RECORDINGS_DIR / target

            evaluate_directory_or_file(
                target_path=target,
                model_tester=tester,
                label=args.label,
                threshold=args.threshold,
            )
        else:
            # If no audio file specified, evaluate files in recordings/
            ensure_directories()
            wavs = list(RECORDINGS_DIR.glob("*.wav"))
            if not wavs:
                print(f"\nNo audio specified and no WAV files found in: {RECORDINGS_DIR}")
                print("Usage: python run_test.py --evaluate --audio <path_to_wav>")
                print("Or record first: python run_test.py --record --label 'positive'")
                return
            evaluate_directory_or_file(
                target_path=RECORDINGS_DIR,
                model_tester=tester,
                label=args.label,
                threshold=args.threshold,
            )
        return

    # 5. Default: Live score mode
    run_live_score_mode(
        device_index=args.device,
        threshold=args.threshold,
        display_interval=args.display_interval,
    )


if __name__ == "__main__":
    main()
