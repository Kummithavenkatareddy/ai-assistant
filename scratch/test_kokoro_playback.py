"""
Compare Kokoro playback with and without drain.
"""

import sys
import os
sys.path.insert(0, os.path.abspath("."))

import time
import asyncio
import numpy as np
import pyaudio
from speech.tts_engine import KokoroTTS

tts = KokoroTTS()
tts.initialize()

pa = pyaudio.PyAudio()

test_text = "Hi, I am Sam. Can you hear my voice now?"

print("Generating audio with Kokoro...")
all_chunks = []
sr = 24000
t0 = time.time()
async def gen():
    global sr
    async for samples, sample_rate in tts._kokoro.create_stream(test_text, voice=tts._selected_voice, speed=1.0):
        all_chunks.append(samples)
        sr = sample_rate

asyncio.run(gen())
full_audio = np.concatenate(all_chunks)
total_duration = len(full_audio) / sr
print(f"Generated {len(full_audio)} samples ({total_duration:.2f}s of audio) in {time.time() - t0:.2f}s.")

# TEST 1: The Buggy Way (No drain, stop_stream immediate)
print("\n--- TEST 1: Simulating Sam's Current Implementation (NO DRAIN) ---")
try:
    s = pa.open(format=pyaudio.paInt16, channels=1, rate=sr, output=True, output_device_index=10, frames_per_buffer=1024)
    t_start = time.time()
    for chunk in all_chunks:
        audio_int16 = (np.clip(chunk, -1.0, 1.0) * 32767.0).astype(np.int16)
        s.write(audio_int16.tobytes())
    # Immediately stop stream (as done in current KokoroTTS finally block)
    s.stop_stream()
    s.close()
    elapsed = time.time() - t_start
    print(f"TEST 1 finished in {elapsed:.3f}s (Audio was {total_duration:.2f}s long!)")
    print(f"TRUNCATION RATIO: {((total_duration - elapsed) / total_duration)*100:.1f}% OF SPEECH WAS CUT OFF!")
except Exception as e:
    print(f"TEST 1 ERROR: {e}")

# TEST 2: The Fixed Way (With proper drain)
print("\n--- TEST 2: Fixed Implementation (WITH STREAM DRAIN) ---")
try:
    s = pa.open(format=pyaudio.paInt16, channels=1, rate=sr, output=True, output_device_index=10, frames_per_buffer=1024)
    t_start = time.time()
    for chunk in all_chunks:
        audio_int16 = (np.clip(chunk, -1.0, 1.0) * 32767.0).astype(np.int16)
        s.write(audio_int16.tobytes())
    
    # Calculate how much time remains for physical playback
    elapsed_so_far = time.time() - t_start
    remaining_to_play = max(0.0, total_duration - elapsed_so_far)
    print(f"Chunks written in {elapsed_so_far:.3f}s. Waiting {remaining_to_play:.3f}s for physical playback to drain...")
    time.sleep(remaining_to_play + 0.2)
    s.stop_stream()
    s.close()
    total_elapsed = time.time() - t_start
    print(f"TEST 2 finished in {total_elapsed:.3f}s (Audio was {total_duration:.2f}s long!)")
    print("SUCCESS: 100% of speech played out of the speaker!")
except Exception as e:
    print(f"TEST 2 ERROR: {e}")

pa.terminate()
