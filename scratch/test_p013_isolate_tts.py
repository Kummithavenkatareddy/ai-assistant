"""
P0.13 Diagnostic Protocol:
Isolate Live TTS from Microphone/Wake, Investigate PCM Duration,
Enforce Physical Realtek Speaker Output, and Validate Physical Audibility.
"""

import os
import sys

# Ensure project root is on sys.path FIRST before any other imports
sys.path.insert(0, os.path.abspath("."))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import time
import argparse
import threading
import numpy as np
import scipy.io.wavfile as wavfile
import winsound

try:
    import pyaudiowpatch as pyaudio
except ImportError:
    try:
        import pyaudio
    except ImportError:
        pyaudio = None

from logs.logger import logger
from speech.audio_utils import AudioDeviceManager, validate_audio_device
from speech.tts_engine import KokoroTTS
from services.tts_service import get_tts_service
from services.wake_word_service import WakeWordService

TEST_TEXT = "Hello. This is Sam."
WAV_PATH = os.path.abspath("debug_live_TTS-DIFF.wav")


def run_test_d():
    print("\n" + "=" * 70)
    print("TEST D: SAVE EXACT LIVE PCM & COMPARE WINDOWS NATIVE VS PORTAUDIO")
    print("=" * 70)

    # 1. Kokoro synthesis
    print("[1] Synthesizing exact PCM with Kokoro ('af_heart')...")
    tts = KokoroTTS()
    tts.initialize()

    import asyncio
    all_samples = []
    sr = 24000

    async def _gen():
        nonlocal sr
        async for samples, sample_rate in tts._kokoro.create_stream(TEST_TEXT, voice=tts._selected_voice, speed=1.0):
            all_samples.append(samples)
            sr = sample_rate

    t_gen_start = time.time()
    asyncio.run(_gen())
    t_gen_end = time.time()

    pcm_float = np.concatenate(all_samples) if all_samples else np.array([], dtype=np.float32)
    duration_sec = len(pcm_float) / sr if sr else 0.0
    print(f"    Raw Output: shape={pcm_float.shape}, dtype={pcm_float.dtype}, samples={len(pcm_float)}, duration={duration_sec:.3f}s")
    print(f"    Generation time: {(t_gen_end - t_gen_start)*1000:.1f}ms")

    # 2. Boost & Stereo conversion (identical to live Sam)
    peak = float(np.max(np.abs(pcm_float))) if len(pcm_float) > 0 else 0.0
    gain = min(0.92 / max(peak, 1e-4), 2.5) if peak > 0 else 1.0
    boosted = np.clip(pcm_float * gain, -1.0, 1.0)
    audio_int16 = (boosted * 32767.0).astype(np.int16)
    stereo_int16 = np.column_stack((audio_int16, audio_int16))
    raw_bytes = stereo_int16.tobytes()

    wavfile.write(WAV_PATH, sr, stereo_int16)
    print(f"    Saved: {WAV_PATH} ({os.path.getsize(WAV_PATH)} bytes)")

    # 3. Windows Native Playback (winsound)
    print("\n[2] Playing via Windows Native winsound...")
    t0 = time.time()
    winsound_pass = False
    try:
        winsound.PlaySound(WAV_PATH, winsound.SND_FILENAME)
        elapsed_a = time.time() - t0
        print(f"    Windows Native Playback: COMPLETED in {elapsed_a:.2f}s (expected={duration_sec:.2f}s)")
        winsound_pass = True
    except Exception as e:
        print(f"    Windows Native Playback FAILED: {e}")

    time.sleep(0.5)

    # 4. Sam PortAudio Playback on Physical Device
    print("\n[3] Playing via PortAudio pinned to physical Realtek speaker...")
    p = pyaudio.PyAudio()
    out_dev = AudioDeviceManager.get_output_device(p, caller="TestD", purpose="speech_synthesis")
    print(f"    Target Device: [{out_dev.device_index}] {out_dev.name} ({out_dev.hostapi}) rate={sr} ch=2")

    val = validate_audio_device(p, direction="OUTPUT", device_index=out_dev.device_index, rate=sr, channels=2)
    print(f"    Validation status: {val.get('status')}")

    t_start = time.perf_counter()
    stream = p.open(
        format=pyaudio.paInt16,
        channels=2,
        rate=sr,
        output=True,
        output_device_index=out_dev.device_index,
        frames_per_buffer=1024
    )
    t_stream_opened = time.perf_counter()

    chunk_size = 4096
    offset = 0
    chunks_written = 0
    while offset < len(raw_bytes):
        stream.write(raw_bytes[offset:offset + chunk_size])
        offset += chunk_size
        chunks_written += 1

    # Drain wait
    elapsed_playback = time.perf_counter() - t_stream_opened
    remaining_drain = max(0.0, duration_sec - elapsed_playback)
    time.sleep(remaining_drain + 0.15)

    stream.stop_stream()
    stream.close()
    p.terminate()
    tts.stop()

    total_pa_elapsed = time.perf_counter() - t_start
    print(f"    Live PortAudio Playback: COMPLETED in {total_pa_elapsed:.2f}s (wrote {chunks_written} chunks)")

    return {
        "wav_saved": os.path.exists(WAV_PATH),
        "winsound_pass": winsound_pass,
        "portaudio_device": out_dev.name,
        "portaudio_device_idx": out_dev.device_index,
        "duration_sec": duration_sec,
        "samples": len(pcm_float),
        "sr": sr,
    }


def run_test_a():
    print("\n" + "=" * 70)
    print("TEST A: TTS ISOLATION (MIC/WAKE/VAD/STT/BARGE-IN DISABLED)")
    print("=" * 70)

    tts_svc = get_tts_service()
    tts_svc.set_barge_in_enabled(False)

    p = AudioDeviceManager.get_pyaudio()
    out_dev = AudioDeviceManager.get_output_device(p, caller="TestA", purpose="speech_synthesis")
    print(f"    Resolved Speaker: [{out_dev.device_index}] {out_dev.name} ({out_dev.hostapi})")

    completed = threading.Event()
    t0 = time.time()
    print(f"    Executing tts_svc.speak('{TEST_TEXT}')...")
    tts_svc.speak(TEST_TEXT, completed_event=completed)

    finished = completed.wait(timeout=10.0)
    elapsed = time.time() - t0
    print(f"    Playback finished: {finished} in {elapsed:.2f}s")
    return finished


def run_test_b():
    print("\n" + "=" * 70)
    print("TEST B: TTS + MICROPHONE ACTIVE, BARGE-IN DISABLED")
    print("=" * 70)

    tts_svc = get_tts_service()
    tts_svc.set_barge_in_enabled(False)

    # Start live wake word service (microphone capturing concurrently)
    wake_svc = WakeWordService()
    started = wake_svc.start()
    print(f"    WakeWordService active: {started} (microphone capturing live)")

    time.sleep(1.0)  # Allow mic capture thread to roll

    completed = threading.Event()
    t0 = time.time()
    print(f"    Executing tts_svc.speak('{TEST_TEXT}') with live mic active...")
    tts_svc.speak(TEST_TEXT, completed_event=completed)

    finished = completed.wait(timeout=10.0)
    elapsed = time.time() - t0
    print(f"    Playback finished: {finished} in {elapsed:.2f}s without interruption")

    wake_svc.stop()
    print("    WakeWordService stopped.")
    return finished


def run_test_c():
    print("\n" + "=" * 70)
    print("TEST C: FULL TTS (MIC ACTIVE + AUDIO OWNERSHIP & BARGE-IN ENABLED)")
    print("=" * 70)

    tts_svc = get_tts_service()
    tts_svc.set_barge_in_enabled(True)

    # Start live wake word service
    wake_svc = WakeWordService()
    started = wake_svc.start()
    print(f"    WakeWordService active: {started}")

    time.sleep(1.0)

    completed = threading.Event()
    t0 = time.time()
    print(f"    Executing tts_svc.speak('{TEST_TEXT}') with barge-in enabled & TTS ownership...")
    tts_svc.speak(TEST_TEXT, completed_event=completed)

    finished = completed.wait(timeout=10.0)
    elapsed = time.time() - t0
    print(f"    Playback finished: {finished} in {elapsed:.2f}s")

    wake_svc.stop()
    print("    WakeWordService stopped.")
    return finished


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="P0.13 Diagnostic Runner")
    parser.add_argument("--step", choices=["all", "test_d", "test_a", "test_b", "test_c"], default="all")
    args = parser.parse_args()

    results = {}

    if args.step in ("all", "test_d"):
        results["test_d"] = run_test_d()

    if args.step in ("all", "test_a"):
        results["test_a"] = run_test_a()

    if args.step in ("all", "test_b"):
        results["test_b"] = run_test_b()

    if args.step in ("all", "test_c"):
        results["test_c"] = run_test_c()

    print("\n" + "=" * 70)
    print("DIAGNOSTIC SUITE RUN COMPLETED")
    print("=" * 70)
