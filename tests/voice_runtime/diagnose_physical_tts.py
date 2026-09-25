"""
Physical Speaker TTS Diagnostic Tool for Sam Voice Runtime.

Provides:
1. End-to-end Kokoro synthesis + AudioRuntime resampling inspection.
2. Formatted structured logs matching [TTS][DIAGNOSTIC].
3. Optional physical playback to Realtek speakers via AudioRuntime.
4. Unambiguous status output: PHYSICAL_TTS_TEST=NOT_TESTED until verified by a human ear.

Usage:
    python tests/voice_runtime/diagnose_physical_tts.py
    python tests/voice_runtime/diagnose_physical_tts.py --play
"""

import sys
import os
import time
import argparse
from typing import Optional

# Ensure project root is in sys.path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from voice_runtime.tts_runtime import TTSRuntime
from voice_runtime.audio_output import _resample_to_production_rate
from voice_runtime.audio_runtime import get_audio_runtime


def run_diagnostics(text: str = "Hello. This is Sam. I am ready to help you.", play_audio: bool = False) -> None:
    print("=" * 70)
    print("SAM VOICE RUNTIME - PHYSICAL TTS DIAGNOSTIC TOOL")
    print("=" * 70)

    tts = TTSRuntime()
    try:
        print(f"\n[1] CONFIGURATION")
        print(f"    - Voice:            {tts.voice}")
        print(f"    - Model Path:       {tts.model_path}")
        print(f"    - Config Speed:     {tts.config_speed:.2f}")
        print(f"    - Effective Speed:  {tts.speed:.2f}")
        print(f"    - Language:         {tts.lang}")

        print(f"\n[2] SYNTHESIZING PHRASE")
        print(f"    - Phrase: \"{text}\"")
        t0 = time.time()
        samples, sr = tts.synthesize(text)
        synth_time = time.time() - t0
        in_frames = len(samples)
        in_dur = in_frames / float(sr)
        print(f"    - Synthesis Time:   {synth_time:.3f}s")
        print(f"    - Native SR:        {sr} Hz")
        print(f"    - Native Frames:    {in_frames} (1D Mono)")
        print(f"    - Native Duration:  {in_dur:.3f}s")

        print(f"\n[3] PRODUCTION RESAMPLING (24kHz -> 48kHz Stereo)")
        t1 = time.time()
        resampled, out_sr = _resample_to_production_rate(
            samples,
            sample_rate=sr,
            channels=2,
            correlation="DIAGNOSTIC_RUN",
        )
        resample_time = time.time() - t1
        out_frames = resampled.shape[0]
        out_dur = out_frames / float(out_sr)
        ratio = out_dur / in_dur if in_dur > 0 else 1.0

        print(f"    - Resample Time:    {resample_time:.3f}s")
        print(f"    - Output SR:        {out_sr} Hz")
        print(f"    - Output Shape:     {resampled.shape} (2-channel Stereo)")
        print(f"    - Output Frames:    {out_frames}")
        print(f"    - Output Duration:  {out_dur:.3f}s")
        print(f"    - Duration Ratio:   {ratio:.4f} (Ideal = 1.0000)")

        print(f"\n[4] STRUCTURED TELEMETRY")
        print(f"    [TTS][DIAGNOSTIC]")
        print(f"    tts_request_id=DIAG-0001")
        print(f"    text_length={len(text)}")
        print(f"    config_speed={tts.config_speed:.2f}")
        print(f"    effective_speed={tts.speed:.2f}")
        print(f"    kokoro_input_sample_rate={sr}")
        print(f"    kokoro_output_sample_rate={sr}")
        print(f"    input_frames={in_frames}")
        print(f"    output_frames={out_frames}")
        print(f"    expected_duration_ms={in_dur*1000.0:.2f}")
        print(f"    actual_pcm_duration_ms={in_dur*1000.0:.2f}")
        print(f"    resample_applied=yes")
        print(f"    playback_sample_rate={out_sr}")
        print(f"    playback_duration_ms={out_dur*1000.0:.2f}")
        print(f"    duration_ratio={ratio:.3f}")

        if play_audio:
            print(f"\n[5] PHYSICAL AUDIO PLAYBACK")
            print("    Routing audio to AudioRuntime endpoint...")
            audio_rt = get_audio_runtime()
            success = audio_rt.play_pcm(
                resampled,
                sample_rate=out_sr,
                channels=2,
                request_id="PHYSICAL-DIAG",
                blocking=True,
            )
            print(f"    Playback completed: {success}")
            print("\n" + "=" * 70)
            print("HUMAN AUDIT REQUIRED:")
            print("Did Sam speak at normal, natural conversational speed (approx 2.5s)?")
            print("If yes, human reviewer may certify: PHYSICAL_TTS_TEST=VERIFIED_BY_HUMAN")
            print("=" * 70)
        else:
            print(f"\n[5] PHYSICAL AUDIO PLAYBACK")
            print("    Skipped (pass --play to emit physical sound through speaker).")
            print("=" * 70)
            print("AUDIT STATUS: PHYSICAL_TTS_TEST=NOT_TESTED")
            print("=" * 70)

    finally:
        tts.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sam Voice Runtime Physical TTS Diagnostic")
    parser.add_argument("--play", action="store_true", help="Send audio to physical speaker")
    parser.add_argument("--text", type=str, default="Hello. This is Sam. I am ready to help you.", help="Speech text")
    args = parser.parse_args()

    run_diagnostics(text=args.text, play_audio=args.play)
