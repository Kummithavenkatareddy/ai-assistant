"""
Deterministic Test Tone Playback for Sam (P0.9 Section 4)
"""

import sys
import os
sys.path.insert(0, os.path.abspath("."))

import time
import numpy as np
import pyaudio
from speech.audio_utils import AudioDeviceManager

pa = pyaudio.PyAudio()

def generate_tone(freq=440.0, duration=1.5, sample_rate=44100, volume=0.5, channels=2):
    t = np.linspace(0, duration, int(sample_rate * duration), False)
    mono_tone = (volume * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    int16_mono = (np.clip(mono_tone, -1.0, 1.0) * 32767.0).astype(np.int16)
    if channels == 2:
        stereo = np.column_stack((int16_mono, int16_mono))
        return stereo.tobytes(), sample_rate, channels, mono_tone
    return int16_mono.tobytes(), sample_rate, 1, mono_tone

def play_tone(device_idx, device_name, freq=440.0, duration=1.5, rate=44100, channels=2):
    raw_bytes, sr, ch, float_tone = generate_tone(freq=freq, duration=duration, sample_rate=rate, volume=0.5, channels=channels)
    rms = float(np.sqrt(np.mean(float_tone**2)))
    peak = float(np.max(np.abs(float_tone)))

    print(f"\n[AUDIO][TEST_TONE]")
    print(f"device=[{device_idx}] {device_name}")
    print(f"sample_rate={sr}")
    print(f"duration={duration:.1f}s")
    print(f"rms={rms:.5f}")
    print(f"peak={peak:.5f}")

    try:
        stream = pa.open(
            format=pyaudio.paInt16,
            channels=ch,
            rate=sr,
            output=True,
            output_device_index=device_idx,
            frames_per_buffer=1024
        )
        print("playback_started=True")
        t0 = time.time()
        stream.write(raw_bytes)
        # Proper drain wait so stream is not truncated prematurely
        time.sleep(duration + 0.1)
        stream.stop_stream()
        stream.close()
        elapsed = time.time() - t0
        print(f"playback_completed=True (elapsed={elapsed:.2f}s)")
        return True
    except Exception as e:
        print(f"playback_completed=False (ERROR: {e})")
        return False

print("=" * 60)
print("TESTING AUDIBLE PLAYBACK ON PORTAUDIO CANDIDATES")
print("=" * 60)

# A. PortAudio default output
def_out = pa.get_default_output_device_info()
play_tone(def_out['index'], f"PortAudio Default ({def_out['name']})", freq=440.0, duration=1.5, rate=int(def_out['defaultSampleRate']), channels=int(def_out['maxOutputChannels']))

# B. Explicit Realtek device (DirectSound)
out_dev = AudioDeviceManager.get_output_device(pa, force_recheck=True, caller="test", purpose="test")
play_tone(out_dev.device_index, f"Realtek DirectSound ({out_dev.name})", freq=523.25, duration=1.5, rate=int(out_dev.samplerate), channels=int(out_dev.channels))

# C. Bluetooth Headphones (HONOR CHOICE Earbuds clip) - if available
earbuds_idx = None
for i in range(pa.get_device_count()):
    info = pa.get_device_info_by_index(i)
    if info.get('maxOutputChannels', 0) > 0 and 'honor' in info.get('name', '').lower() and 'directsound' in pa.get_host_api_info_by_index(info.get('hostApi', 0))['name'].lower():
        earbuds_idx = i
        break

if earbuds_idx is not None:
    play_tone(earbuds_idx, "HONOR CHOICE Earbuds (DirectSound)", freq=659.25, duration=1.5, rate=44100, channels=2)

pa.terminate()
print("\n" + "=" * 60)
print("TEST TONES COMPLETE")
print("=" * 60)
