"""
P0.12 Controlled Experiment:
Test A (Windows Native winsound playback of debug_live_sam.wav)
vs
Test B (Sam's live PortAudio playback function with identical PCM)
"""

import os
import sys
sys.path.insert(0, os.path.abspath("."))

import time
import numpy as np
import scipy.io.wavfile as wavfile
import winsound
import pyaudio
from speech.tts_engine import KokoroTTS
from speech.audio_utils import AudioDeviceManager, validate_audio_device

TEST_TEXT = "Hello. This is Sam."
WAV_PATH = os.path.abspath("debug_live_sam.wav")

print("=" * 60)
print("P0.12 STEP 8: CONTROLLED EXPERIMENT")
print("=" * 60)

# 1. Synthesize using Kokoro
print("\n[1] Synthesizing exact PCM with Kokoro ('af_heart')...")
tts = KokoroTTS()
tts.initialize()

all_samples = []
sr = 24000
async def gen():
    global sr
    async for samples, sample_rate in tts._kokoro.create_stream(TEST_TEXT, voice=tts._selected_voice, speed=1.0):
        all_samples.append(samples)
        sr = sample_rate

import asyncio
asyncio.run(gen())

pcm_float = np.concatenate(all_samples)
duration_sec = len(pcm_float) / sr
print(f"    Synthesized {len(pcm_float)} samples ({duration_sec:.3f}s) at {sr}Hz.")

# Convert to boosted stereo int16 exactly as live Sam does
peak = float(np.max(np.abs(pcm_float)))
gain = min(0.92 / max(peak, 1e-4), 2.5) if peak > 0 else 1.0
boosted = np.clip(pcm_float * gain, -1.0, 1.0)
audio_int16 = (boosted * 32767.0).astype(np.int16)
stereo_int16 = np.column_stack((audio_int16, audio_int16))
raw_bytes = stereo_int16.tobytes()

# Save debug_live_sam.wav
wavfile.write(WAV_PATH, sr, stereo_int16)
print(f"    Saved: {WAV_PATH} ({os.path.getsize(WAV_PATH)} bytes)")

# TEST A: Windows Native winsound
print("\n--- TEST A: Windows Native Playback (winsound) ---")
t0 = time.time()
try:
    winsound.PlaySound(WAV_PATH, winsound.SND_FILENAME)
    elapsed_a = time.time() - t0
    print(f"    TEST A: PASS (elapsed={elapsed_a:.2f}s, expected={duration_sec:.2f}s)")
except Exception as e:
    print(f"    TEST A: FAIL ({e})")

time.sleep(1.0)

# TEST B: PortAudio live playback code
print("\n--- TEST B: Sam's Live PortAudio Playback ---")
p = pyaudio.PyAudio()
out_dev = AudioDeviceManager.get_output_device(p, caller="ControlledExperiment", purpose="speech_synthesis")
print(f"    Device: {out_dev.name} (index={out_dev.device_index}, hostapi={out_dev.hostapi})")

val = validate_audio_device(p, direction="OUTPUT", device_index=out_dev.device_index, rate=sr, channels=2)
print(f"    Validation: {val.get('status')}")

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
print(f"    Stream open took: {(t_stream_opened - t_start)*1000:.2f}ms")

chunk_size = 4096
offset = 0
chunks_written = 0
t_write_start = time.perf_counter()
while offset < len(raw_bytes):
    stream.write(raw_bytes[offset:offset + chunk_size])
    offset += chunk_size
    chunks_written += 1
t_write_end = time.perf_counter()
print(f"    Wrote {chunks_written} chunks ({offset} bytes) in {(t_write_end - t_write_start)*1000:.2f}ms")

# Drain
elapsed_playback = time.perf_counter() - t_stream_opened
remaining_drain = max(0.0, duration_sec - elapsed_playback)
print(f"    Remaining drain wait: {remaining_drain:.3f}s of {duration_sec:.3f}s total")
t_drain_start = time.perf_counter()
time.sleep(remaining_drain + 0.15)
t_drain_end = time.perf_counter()
print(f"    Drain wait completed in {(t_drain_end - t_drain_start)*1000:.2f}ms")

stream.stop_stream()
stream.close()
p.terminate()
tts.stop()

total_b_elapsed = time.perf_counter() - t_start
print(f"    TEST B: Total elapsed={total_b_elapsed:.2f}s (expected={duration_sec:.2f}s)")
print("=" * 60)
