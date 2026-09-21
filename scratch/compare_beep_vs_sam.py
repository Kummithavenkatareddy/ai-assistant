"""
Comprehensive P0.10 Diagnostic Script: Working Beep vs Sam Kokoro Audio Path
"""

import sys
import os
sys.path.insert(0, os.path.abspath("."))

import time
import asyncio
import numpy as np
import scipy.io.wavfile as wavfile
import winsound
import pyaudio
from speech.audio_utils import AudioDeviceManager
from speech.tts_engine import KokoroTTS

print("=" * 70)
print("P0.10 — FINAL TTS OUTPUT DIAGNOSIS & COMPARISON")
print("=" * 70)

pa = pyaudio.PyAudio()

# ---------------------------------------------------------------------------
# 5. VERIFY THE ACTUAL DEVICE
# ---------------------------------------------------------------------------
print("\n--- 5. DEVICE & ENDPOINT VERIFICATION ---")

# Windows default endpoint query via Core Audio COM
import ctypes
from ctypes import wintypes
import comtypes
from comtypes import client, GUID, CLSCTX_ALL, COMMETHOD, HRESULT
from comtypes import IUnknown

class IMMDevice(IUnknown):
    _iid_ = GUID('{D666063F-1587-4E43-81F1-B948E807363F}')
    _methods_ = [
        COMMETHOD([], HRESULT, 'Activate',
                  (['in'], ctypes.POINTER(GUID), 'iid'),
                  (['in'], ctypes.c_ulong, 'dwClsCtx'),
                  (['in'], ctypes.c_void_p, 'pActivationParams'),
                  (['out'], ctypes.POINTER(ctypes.c_void_p), 'ppInterface')),
        COMMETHOD([], HRESULT, 'OpenPropertyStore',
                  (['in'], ctypes.c_ulong, 'stgmAccess'),
                  (['out'], ctypes.c_void_p, 'ppProperties')),
        COMMETHOD([], HRESULT, 'GetId',
                  (['out'], ctypes.POINTER(ctypes.c_wchar_p), 'ppstrId')),
        COMMETHOD([], HRESULT, 'GetState',
                  (['out'], ctypes.POINTER(ctypes.c_ulong), 'pdwState')),
    ]

class IMMDeviceEnumerator(IUnknown):
    _iid_ = GUID('{A95664D2-9614-4F35-A746-DE8DB63617E6}')
    _methods_ = [
        COMMETHOD([], HRESULT, 'EnumAudioEndpoints'),
        COMMETHOD([], HRESULT, 'GetDefaultAudioEndpoint',
                  (['in'], ctypes.c_int, 'dataFlow'),
                  (['in'], ctypes.c_int, 'role'),
                  (['out'], ctypes.POINTER(ctypes.POINTER(IMMDevice)), 'ppEndpoint')),
    ]

class IAudioEndpointVolume(IUnknown):
    _iid_ = GUID('{5CDF2C82-841E-4546-9722-0CF74078229A}')
    _methods_ = [
        COMMETHOD([], HRESULT, 'RegisterControlChangeNotify'),
        COMMETHOD([], HRESULT, 'UnregisterControlChangeNotify'),
        COMMETHOD([], HRESULT, 'GetChannelCount'),
        COMMETHOD([], HRESULT, 'SetMasterVolumeLevel'),
        COMMETHOD([], HRESULT, 'SetMasterVolumeLevelScalar'),
        COMMETHOD([], HRESULT, 'GetMasterVolumeLevel'),
        COMMETHOD([], HRESULT, 'GetMasterVolumeLevelScalar', (['out'], ctypes.POINTER(ctypes.c_float), 'pfLevel')),
        COMMETHOD([], HRESULT, 'SetChannelVolumeLevel'),
        COMMETHOD([], HRESULT, 'SetChannelVolumeLevelScalar'),
        COMMETHOD([], HRESULT, 'GetChannelVolumeLevel'),
        COMMETHOD([], HRESULT, 'GetChannelVolumeLevelScalar'),
        COMMETHOD([], HRESULT, 'SetMute', (['in'], wintypes.BOOL, 'bMute'), (['in'], ctypes.c_void_p, 'pguidEventContext')),
        COMMETHOD([], HRESULT, 'GetMute', (['out'], ctypes.POINTER(wintypes.BOOL), 'pbMute')),
    ]

CLSID_MMDeviceEnumerator = GUID('{BCDE0395-E52F-467C-8E3D-C4579291692E}')
enumerator = client.CreateObject(CLSID_MMDeviceEnumerator, interface=IMMDeviceEnumerator)
endpoint = enumerator.GetDefaultAudioEndpoint(0, 0) # eRender, eConsole
win_dev_id = endpoint.GetId()
vol_ptr = endpoint.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
vol_interface = ctypes.cast(vol_ptr, ctypes.POINTER(IAudioEndpointVolume))
win_mute = bool(vol_interface.GetMute())
win_vol = vol_interface.GetMasterVolumeLevelScalar() * 100.0

import winreg
guid_part = win_dev_id.split('.')[-1]
win_dev_name = "Unknown"
try:
    pk = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, f'SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\MMDevices\\Audio\\Render\\{guid_part}\\Properties')
    n1, _ = winreg.QueryValueEx(pk, '{b3f8fa53-0004-438e-9003-51a46e139bfc},6')
    n2, _ = winreg.QueryValueEx(pk, '{a45c254e-df1c-4efd-8020-67d146a850e0},2')
    win_dev_name = f"{n1} ({n2})"
except Exception:
    pass

print("[AUDIO][WINDOWS_DEFAULT]")
print(f"device_name=\"{win_dev_name}\"")
print(f"device_id=\"{win_dev_id}\"")
print(f"volume={win_vol:.1f}%")
print(f"muted={win_mute}")

out_dev = AudioDeviceManager.resolve_output_device(pa, force_recheck=True, caller="p0_10_diag", purpose="diag")
print("\n[AUDIO][PORTAUDIO_SELECTED]")
print(f"index={out_dev.device_index}")
print(f"name=\"{out_dev.name}\"")
print(f"host_api=\"{out_dev.hostapi}\"")

# ---------------------------------------------------------------------------
# 2. COMPARE RAW PCM FROM KOKORO
# ---------------------------------------------------------------------------
print("\n--- 2. RAW PCM INSPECTION FROM KOKORO ---")
tts = KokoroTTS()
tts.initialize()

fixed_phrase = "Hello. This is Sam speaking."
print(f"Synthesizing fixed phrase: '{fixed_phrase}'")

chunks = []
kokoro_sr = 24000
async def gen_speech():
    global kokoro_sr
    async for samples, sample_rate in tts._kokoro.create_stream(fixed_phrase, voice=tts._selected_voice, speed=1.0):
        chunks.append(samples)
        kokoro_sr = sample_rate

t_gen_0 = time.time()
asyncio.run(gen_speech())
t_gen_elapsed = time.time() - t_gen_0

kokoro_pcm = np.concatenate(chunks) if chunks else np.array([], dtype=np.float32)

pcm_rms = float(np.sqrt(np.mean(kokoro_pcm**2))) if len(kokoro_pcm) > 0 else 0.0
pcm_peak = float(np.max(np.abs(kokoro_pcm))) if len(kokoro_pcm) > 0 else 0.0
pcm_mean = float(np.mean(kokoro_pcm)) if len(kokoro_pcm) > 0 else 0.0
pcm_nonzero = float(np.count_nonzero(np.abs(kokoro_pcm) > 0.001)) / max(len(kokoro_pcm), 1)
nan_count = int(np.isnan(kokoro_pcm).sum())
inf_count = int(np.isinf(kokoro_pcm).sum())

print("[TTS][PCM]")
print(f"sample_rate={kokoro_sr}")
print(f"shape={kokoro_pcm.shape}")
print(f"dtype={kokoro_pcm.dtype}")
print(f"min={float(np.min(kokoro_pcm)):.5f}")
print(f"max={float(np.max(kokoro_pcm)):.5f}")
print(f"mean={pcm_mean:.5f}")
print(f"rms={pcm_rms:.5f}")
print(f"peak={pcm_peak:.5f}")
print(f"nonzero_ratio={pcm_nonzero:.4f}")
print(f"nan_count={nan_count}")
print(f"inf_count={inf_count}")

# ---------------------------------------------------------------------------
# 3. SAVE TEMPORARY WAV FILE (debug_sam_tts.wav)
# ---------------------------------------------------------------------------
print("\n--- 3. SAVING TEMPORARY WAV FILE ---")
wav_path = os.path.abspath("debug_sam_tts.wav")
# Convert float32 [-1, 1] to int16
int16_pcm = (np.clip(kokoro_pcm, -1.0, 1.0) * 32767.0).astype(np.int16)
wavfile.write(wav_path, kokoro_sr, int16_pcm)
wav_dur = len(kokoro_pcm) / kokoro_sr
print(f"Saved: {wav_path} (size={os.path.getsize(wav_path)} bytes, dur={wav_dur:.2f}s)")

# Test Windows native playback of debug_sam_tts.wav
print("\nTesting Windows Native Playback (winsound.PlaySound) of debug_sam_tts.wav:")
t_win0 = time.time()
try:
    winsound.PlaySound(wav_path, winsound.SND_FILENAME)
    print(f"Windows Native Playback: COMPLETED (elapsed={time.time() - t_win0:.2f}s)")
except Exception as e:
    print(f"Windows Native Playback: FAILED ({e})")

# ---------------------------------------------------------------------------
# 1. REPRODUCE BOTH PATHS: TEST A (BEEP) vs TEST B (SAM KOKORO)
# ---------------------------------------------------------------------------
print("\n--- 1. REPRODUCING TEST A (WORKING BEEP) ---")
# The working beep was 44100Hz, 2 channels (stereo), 1.5s
beep_rate = 44100
beep_dur_s = 1.5
t_arr = np.linspace(0, beep_dur_s, int(beep_rate * beep_dur_s), False)
beep_mono = (0.5 * np.sin(2 * np.pi * 440.0 * t_arr)).astype(np.float32)
beep_int16 = (np.clip(beep_mono, -1.0, 1.0) * 32767.0).astype(np.int16)
beep_stereo = np.column_stack((beep_int16, beep_int16)).tobytes()

beep_rms = float(np.sqrt(np.mean(beep_mono**2)))
beep_peak = float(np.max(np.abs(beep_mono)))

# Play beep on PortAudio default/selected
s_beep = pa.open(
    format=pyaudio.paInt16,
    channels=2,
    rate=beep_rate,
    output=True,
    output_device_index=out_dev.device_index,
    frames_per_buffer=1024
)
t_w0 = time.time()
s_beep.write(beep_stereo)
stream_write_beep_ms = (time.time() - t_w0) * 1000

t_drain0 = time.time()
time.sleep(beep_dur_s + 0.1)
physical_wait_beep_ms = (time.time() - t_drain0) * 1000
s_beep.stop_stream()
s_beep.close()

print("[AUDIO_TEST][BEEP]")
print(f"device=\"{out_dev.name}\"")
print(f"device_index={out_dev.device_index}")
print(f"host_api=\"{out_dev.hostapi}\"")
print(f"sample_rate={beep_rate}")
print(f"channels=2")
print(f"dtype=int16")
print(f"samples={len(t_arr)}")
print(f"duration_ms={beep_dur_s * 1000:.1f}")
print(f"rms={beep_rms:.5f}")
print(f"peak={beep_peak:.5f}")
print(f"stream_write_duration_ms={stream_write_beep_ms:.2f}")
print(f"physical_wait_ms={physical_wait_beep_ms:.2f}")

print("\n--- 1. REPRODUCING TEST B (SAM KOKORO EXACT CURRENT PATH) ---")
# Current Sam Kokoro path: 24000Hz, 1 channel (mono), int16 chunks
sam_samples = len(kokoro_pcm)
sam_dur_s = sam_samples / float(kokoro_sr)
raw_bytes = int16_pcm.tobytes()

s_sam = pa.open(
    format=pyaudio.paInt16,
    channels=1,
    rate=kokoro_sr,
    output=True,
    output_device_index=out_dev.device_index,
    frames_per_buffer=1024
)
t_w0 = time.time()
s_sam.write(raw_bytes)
stream_write_sam_ms = (time.time() - t_w0) * 1000

t_drain0 = time.time()
time.sleep(sam_dur_s + 0.15)
physical_wait_sam_ms = (time.time() - t_drain0) * 1000
s_sam.stop_stream()
s_sam.close()

print("[AUDIO_TEST][SAM]")
print(f"device=\"{out_dev.name}\"")
print(f"device_index={out_dev.device_index}")
print(f"host_api=\"{out_dev.hostapi}\"")
print(f"sample_rate={kokoro_sr}")
print(f"channels=1")
print(f"dtype=int16")
print(f"samples={sam_samples}")
print(f"duration_ms={sam_dur_s * 1000:.1f}")
print(f"rms={pcm_rms:.5f}")
print(f"peak={pcm_peak:.5f}")
print(f"stream_write_duration_ms={stream_write_sam_ms:.2f}")
print(f"physical_wait_ms={physical_wait_sam_ms:.2f}")

# ---------------------------------------------------------------------------
# TEST C: KOKORO CONVERTED TO STEREO 44.1kHz / 48kHz (MATCHING THE BEEP FORMAT)
# ---------------------------------------------------------------------------
print("\n--- EXPERIMENT: KOKORO SPEECH CONVERTED TO STEREO (MATCHING BEEP FORMAT) ---")
import scipy.signal
# Resample Kokoro 24000Hz -> 44100Hz
target_rate = 44100
target_samples = int(len(kokoro_pcm) * target_rate / kokoro_sr)
resampled_float = scipy.signal.resample(kokoro_pcm, target_samples).astype(np.float32)
resampled_int16 = (np.clip(resampled_float, -1.0, 1.0) * 32767.0).astype(np.int16)
# Convert mono -> stereo 2-channel
resampled_stereo = np.column_stack((resampled_int16, resampled_int16)).tobytes()

print(f"Playing Kokoro speech converted to STEREO {target_rate}Hz (channels=2):")
s_stereo = pa.open(
    format=pyaudio.paInt16,
    channels=2,
    rate=target_rate,
    output=True,
    output_device_index=out_dev.device_index,
    frames_per_buffer=1024
)
t0 = time.time()
s_stereo.write(resampled_stereo)
time.sleep(wav_dur + 0.15)
s_stereo.stop_stream()
s_stereo.close()
print(f"Stereo speech playback finished in {time.time() - t0:.2f}s!")

pa.terminate()
print("\n" + "=" * 70)
print("P0.10 DIAGNOSTIC COMPLETED")
print("=" * 70)
