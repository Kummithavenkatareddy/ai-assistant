"""
Comprehensive TTS & Audio Output Diagnostic Script for Sam (P0.9)
"""

import sys
import os
sys.path.insert(0, os.path.abspath("."))

import time
import math
import struct
import numpy as np
import pyaudio

print("=" * 70)
print("P0.9 DIAGNOSTIC: INVESTIGATE SAM TTS OUTPUT")
print("=" * 70)

pa = pyaudio.PyAudio()
device_count = pa.get_device_count()

# ---------------------------------------------------------------------------
# SECTION 3: ENUMERATE ALL OUTPUT DEVICES
# ---------------------------------------------------------------------------
print("\n[AUDIO][OUTPUT_DEVICE_LIST]")
print("idx | name | host API | channels | rate | latencies")
print("-" * 70)

output_devices = []
for i in range(device_count):
    try:
        info = pa.get_device_info_by_index(i)
        max_out = info.get('maxOutputChannels', 0)
        if max_out > 0:
            host_api_name = pa.get_host_api_info_by_index(info.get('hostApi', 0)).get('name', 'Unknown')
            name = info.get('name', 'Unknown')
            rate = int(info.get('defaultSampleRate', 0))
            low_lat = info.get('defaultLowOutputLatency', 0)
            high_lat = info.get('defaultHighOutputLatency', 0)
            output_devices.append({
                "index": i,
                "name": name,
                "host_api": host_api_name,
                "channels": max_out,
                "rate": rate,
                "low_lat": low_lat,
                "high_lat": high_lat,
                "info": info
            })
            print(f"{i:2d} | {name} | {host_api_name} | {max_out}ch | {rate}Hz | low={low_lat:.3f}s high={high_lat:.3f}s")
    except Exception as exc:
        print(f"Error checking device {i}: {exc}")

# ---------------------------------------------------------------------------
# SECTION 2: TRACE PLAYBACK DEVICE
# ---------------------------------------------------------------------------
print("\n" + "=" * 70)
print("SECTION 2: TRACE PLAYBACK DEVICE & DEFAULTS")
print("=" * 70)

from speech.audio_utils import AudioDeviceManager
out_dev = AudioDeviceManager.get_output_device(pa, force_recheck=True, caller="diagnostics", purpose="speech_synthesis")
dev_info = pa.get_device_info_by_index(out_dev.device_index)

print("[TTS][OUTPUT_DEVICE]")
print(f"index={out_dev.device_index}")
print(f"name=\"{out_dev.name}\"")
print(f"host_api=\"{out_dev.hostapi}\"")
print(f"max_output_channels={dev_info.get('maxOutputChannels')}")
print(f"default_sample_rate={dev_info.get('defaultSampleRate')}")
print(f"default_low_output_latency={dev_info.get('defaultLowOutputLatency', 0):.4f}")
print(f"default_high_output_latency={dev_info.get('defaultHighOutputLatency', 0):.4f}")

# PortAudio Default Output
pa_default_out = None
try:
    pa_default_out = pa.get_default_output_device_info()
    pa_def_host = pa.get_host_api_info_by_index(pa_default_out['hostApi'])['name']
    print(f"\nPortAudio Default Output Device:")
    print(f"  index={pa_default_out['index']}")
    print(f"  name=\"{pa_default_out['name']}\"")
    print(f"  host_api=\"{pa_def_host}\"")
    print(f"  default_rate={pa_default_out['defaultSampleRate']}")
    print(f"  channels={pa_default_out['maxOutputChannels']}")
except Exception as e:
    print(f"PortAudio Default Output: ERROR ({e})")

# Check if Sam's device matches PortAudio default output
if pa_default_out:
    is_match = (out_dev.device_index == pa_default_out['index'])
    print(f"\nMatch between Sam's selected device and PortAudio Default: {is_match}")
    if not is_match:
        print(f"  WARNING: Sam selected index {out_dev.device_index} ('{out_dev.name}')")
        print(f"  BUT PortAudio default is index {pa_default_out['index']} ('{pa_default_out['name']}')")

# Windows Default Multimedia and Communications Endpoint via Windows Core Audio (IMMDeviceEnumerator)
print("\nWindows Core Audio API Query:")
try:
    import ctypes
    from ctypes import wintypes
    import comtypes
    from comtypes import client, GUID, CLSCTX_ALL, COMMETHOD, HRESULT, STDMETHOD
    from comtypes import IUnknown

    class IMMDevice(IUnknown):
        _iid_ = GUID('{D666063F-1587-4E43-81F1-B948E807363F}')

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID('{A95664D2-9614-4F35-A746-DE8DB63617E6}')
        _methods_ = [
            COMMETHOD([], HRESULT, 'EnumAudioEndpoints',
                      (['in'], ctypes.c_int, 'dataFlow'),
                      (['in'], ctypes.c_ulong, 'dwStateMask'),
                      (['out'], ctypes.POINTER(ctypes.c_void_p), 'ppDevices')),
            COMMETHOD([], HRESULT, 'GetDefaultAudioEndpoint',
                      (['in'], ctypes.c_int, 'dataFlow'),
                      (['in'], ctypes.c_int, 'role'),
                      (['out'], ctypes.POINTER(ctypes.POINTER(IMMDevice)), 'ppEndpoint')),
            COMMETHOD([], HRESULT, 'GetDevice',
                      (['in'], ctypes.c_wchar_p, 'pwstrId'),
                      (['out'], ctypes.POINTER(ctypes.POINTER(IMMDevice)), 'ppDevice')),
            COMMETHOD([], HRESULT, 'RegisterEndpointNotificationCallback'),
            COMMETHOD([], HRESULT, 'UnregisterEndpointNotificationCallback'),
        ]

    # IPropertyStore for friendly name
    class IPropertyStore(IUnknown):
        _iid_ = GUID('{886d8eeb-8cf2-4446-8d02-cdba1dbdcf99}')

    # IAudioEndpointVolume for volume / mute
    class IAudioEndpointVolume(IUnknown):
        _iid_ = GUID('{5CDF2C82-841E-4546-9722-0CF74078229A}')
        _methods_ = [
            COMMETHOD([], HRESULT, 'RegisterControlChangeNotify'),
            COMMETHOD([], HRESULT, 'UnregisterControlChangeNotify'),
            COMMETHOD([], HRESULT, 'GetChannelCount', (['out'], ctypes.POINTER(ctypes.c_uint), 'pnChannelCount')),
            COMMETHOD([], HRESULT, 'SetMasterVolumeLevel'),
            COMMETHOD([], HRESULT, 'SetMasterVolumeLevelScalar'),
            COMMETHOD([], HRESULT, 'GetMasterVolumeLevel', (['out'], ctypes.POINTER(ctypes.c_float), 'pfLevelDB')),
            COMMETHOD([], HRESULT, 'GetMasterVolumeLevelScalar', (['out'], ctypes.POINTER(ctypes.c_float), 'pfLevel')),
            COMMETHOD([], HRESULT, 'SetChannelVolumeLevel'),
            COMMETHOD([], HRESULT, 'SetChannelVolumeLevelScalar'),
            COMMETHOD([], HRESULT, 'GetChannelVolumeLevel'),
            COMMETHOD([], HRESULT, 'GetChannelVolumeLevelScalar'),
            COMMETHOD([], HRESULT, 'SetMute', (['in'], wintypes.BOOL, 'bMute'), (['in'], ctypes.c_void_p, 'pguidEventContext')),
            COMMETHOD([], HRESULT, 'GetMute', (['out'], ctypes.POINTER(wintypes.BOOL), 'pbMute')),
            COMMETHOD([], HRESULT, 'GetVolumeStepInfo'),
            COMMETHOD([], HRESULT, 'VolumeStepUp'),
            COMMETHOD([], HRESULT, 'VolumeStepDown'),
            COMMETHOD([], HRESULT, 'QueryHardwareSupport'),
            COMMETHOD([], HRESULT, 'GetVolumeRange'),
        ]

    IMMDevice._methods_ = [
        COMMETHOD([], HRESULT, 'Activate',
                  (['in'], ctypes.POINTER(GUID), 'iid'),
                  (['in'], ctypes.c_ulong, 'dwClsCtx'),
                  (['in'], ctypes.c_void_p, 'pActivationParams'),
                  (['out'], ctypes.POINTER(ctypes.c_void_p), 'ppInterface')),
        COMMETHOD([], HRESULT, 'OpenPropertyStore',
                  (['in'], ctypes.c_ulong, 'stgmAccess'),
                  (['out'], ctypes.POINTER(ctypes.c_void_p), 'ppProperties')),
        COMMETHOD([], HRESULT, 'GetId',
                  (['out'], ctypes.POINTER(ctypes.c_wchar_p), 'ppstrId')),
        COMMETHOD([], HRESULT, 'GetState',
                  (['out'], ctypes.POINTER(ctypes.c_ulong), 'pdwState')),
    ]

    CLSID_MMDeviceEnumerator = GUID('{BCDE0395-E52F-467C-8E3D-C4579291692E}')
    enumerator = client.CreateObject(CLSID_MMDeviceEnumerator, interface=IMMDeviceEnumerator)

    # eRender = 0, eConsole = 0, eMultimedia = 1, eCommunications = 2
    for role_name, role_val in [("eConsole (Default)", 0), ("eMultimedia", 1), ("eCommunications", 2)]:
        try:
            p_dev = enumerator.GetDefaultAudioEndpoint(0, role_val)
            dev_id = p_dev.GetId()
            # Query volume and mute
            p_vol_ptr = ctypes.c_void_p()
            hr = p_dev.Activate(ctypes.byref(IAudioEndpointVolume._iid_), CLSCTX_ALL, None, ctypes.byref(p_vol_ptr))
            vol_interface = ctypes.cast(p_vol_ptr, ctypes.POINTER(IAudioEndpointVolume))
            mute_val = wintypes.BOOL()
            vol_val = ctypes.c_float()
            vol_interface.GetMute(ctypes.byref(mute_val))
            vol_interface.GetMasterVolumeLevelScalar(ctypes.byref(vol_val))
            print(f"  Windows Default {role_name}:")
            print(f"    Endpoint ID: {dev_id}")
            print(f"    Muted: {bool(mute_val.value)}")
            print(f"    Master Volume: {vol_val.value * 100:.1f}%")
            print(f"    [AUDIO][WINDOWS_OUTPUT_STATE] role={role_name} id='{dev_id}' muted={bool(mute_val.value)} volume={vol_val.value * 100:.1f}%")
        except Exception as ep_err:
            print(f"  Windows Default {role_name}: ERROR ({ep_err})")

except Exception as com_err:
    print(f"  Windows Core Audio COM error: {com_err}")

# ---------------------------------------------------------------------------
# SECTION 1: TRACE TTS AUDIO DATA (KOKORO GENERATION)
# ---------------------------------------------------------------------------
print("\n" + "=" * 70)
print("SECTION 1: TRACE KOKORO TTS AUDIO DATA")
print("=" * 70)

import asyncio
from speech.tts_engine import KokoroTTS

tts = KokoroTTS()
tts.initialize()

print(f"Kokoro model path: {tts.model_path}")
print(f"Kokoro active voice: {tts._selected_voice}")

async def test_generation():
    test_text = "Testing audio generation for Sam. Can you hear me?"
    all_samples = []
    sr = 24000
    t0 = time.time()
    async for samples, sample_rate in tts._kokoro.create_stream(test_text, voice=tts._selected_voice, speed=1.0):
        all_samples.append(samples)
        sr = sample_rate
    elapsed = time.time() - t0
    full_audio = np.concatenate(all_samples) if all_samples else np.array([], dtype=np.float32)
    return full_audio, sr, elapsed

audio, kokoro_sr, gen_sec = asyncio.run(test_generation())
if len(audio) > 0:
    rms = float(np.sqrt(np.mean(audio**2)))
    peak = float(np.max(np.abs(audio)))
    dur_ms = (len(audio) / kokoro_sr) * 1000
    print("[TTS][GENERATED]")
    print(f"sample_rate={kokoro_sr}")
    print(f"channels=1")
    print(f"dtype={audio.dtype}")
    print(f"samples={len(audio)}")
    print(f"duration_ms={dur_ms:.1f}")
    print(f"min={float(np.min(audio)):.5f}")
    print(f"max={float(np.max(audio)):.5f}")
    print(f"rms={rms:.5f}")
    print(f"peak={peak:.5f}")
    print(f"generation_time={gen_sec:.2f}s")
    if rms > 0.01:
        print("-> VERDICT: Kokoro is generating healthy, non-zero audio waveform!")
    else:
        print("-> VERDICT: WARNING! Waveform is silent or near-zero!")
else:
    print("[TTS][GENERATED] NO AUDIO GENERATED (samples=0)")

# ---------------------------------------------------------------------------
# SECTION 5: CHECK SAMPLE FORMAT & COMPATIBILITY
# ---------------------------------------------------------------------------
print("\n" + "=" * 70)
print("SECTION 5: CHECK SAMPLE FORMAT COMPATIBILITY")
print("=" * 70)
print(f"Kokoro generates: rate={kokoro_sr}Hz, channels=1 (mono), dtype=float32")

# Test whether the selected device supports 24000Hz mono
for dev in [out_dev.device_index, pa_default_out['index'] if pa_default_out else 0]:
    d_info = pa.get_device_info_by_index(dev)
    d_name = d_info['name']
    d_api = pa.get_host_api_info_by_index(d_info['hostApi'])['name']
    print(f"\nTesting device [{dev}] '{d_name}' ({d_api}):")
    for rate in [24000, 44100, 48000]:
        for ch in [1, 2]:
            try:
                supported = pa.is_format_supported(
                    rate,
                    output_device=dev,
                    output_channels=ch,
                    output_format=pyaudio.paInt16
                )
                print(f"  Format {rate}Hz, {ch}ch, paInt16: SUPPORTED")
            except Exception as e:
                print(f"  Format {rate}Hz, {ch}ch, paInt16: UNSUPPORTED ({e})")

# ---------------------------------------------------------------------------
# SECTION 4: TEST DIRECT PLAYBACK (TEST TONE)
# ---------------------------------------------------------------------------
print("\n" + "=" * 70)
print("SECTION 4: TEST DIRECT PLAYBACK (TEST TONES)")
print("=" * 70)

def generate_tone(freq=440.0, duration=1.0, sample_rate=48000, volume=0.5, channels=2):
    t = np.linspace(0, duration, int(sample_rate * duration), False)
    mono_tone = (volume * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    int16_mono = (np.clip(mono_tone, -1.0, 1.0) * 32767.0).astype(np.int16)
    if channels == 2:
        stereo = np.column_stack((int16_mono, int16_mono))
        return stereo.tobytes(), sample_rate, channels, mono_tone
    return int16_mono.tobytes(), sample_rate, 1, mono_tone

def play_test_tone(dev_idx, dev_label, rate=48000, channels=2, tone_freq=440.0, duration=1.0):
    raw_bytes, sr, ch, float_tone = generate_tone(freq=tone_freq, duration=duration, sample_rate=rate, channels=channels)
    rms = float(np.sqrt(np.mean(float_tone**2)))
    peak = float(np.max(np.abs(float_tone)))
    print(f"\n[AUDIO][TEST_TONE]")
    print(f"device=[{dev_idx}] {dev_label}")
    print(f"sample_rate={sr}")
    print(f"channels={ch}")
    print(f"duration={duration}s")
    print(f"rms={rms:.5f}")
    print(f"peak={peak:.5f}")
    try:
        t0 = time.time()
        print(f"playback_started=True")
        stream = pa.open(
            format=pyaudio.paInt16,
            channels=ch,
            rate=sr,
            output=True,
            output_device_index=dev_idx,
            frames_per_buffer=1024
        )
        stream.write(raw_bytes)
        # Check stream drain before closing
        time.sleep(0.3)
        stream.stop_stream()
        stream.close()
        elapsed = time.time() - t0
        print(f"playback_completed=True (elapsed={elapsed:.2f}s)")
        return True
    except Exception as e:
        print(f"playback_completed=False (ERROR: {e})")
        return False

# Test A: PortAudio default output device
if pa_default_out:
    print("\n--- TEST A: PortAudio Default Output ---")
    play_test_tone(pa_default_out['index'], f"PortAudio Default ({pa_default_out['name']})", rate=int(pa_default_out['defaultSampleRate']), channels=int(pa_default_out['maxOutputChannels']))

# Test B: Sam's selected output device
print("\n--- TEST B: Sam's Selected Device ---")
play_test_tone(out_dev.device_index, f"Sam's Resolved Output ({out_dev.name})", rate=int(out_dev.samplerate), channels=int(out_dev.channels))

# Test C: Kokoro native 24000Hz mono playback on Sam's device (What Sam's code actually does!)
print("\n--- TEST C: Sam's Actual Kokoro Playback Path (24000Hz, 1ch, stop_stream immediate) ---")
try:
    audio_int16 = (np.clip(audio[:24000], -1.0, 1.0) * 32767.0).astype(np.int16) # 1 sec of Kokoro speech
    stream = pa.open(
        format=pyaudio.paInt16,
        channels=1,
        rate=kokoro_sr,
        output=True,
        output_device_index=out_dev.device_index,
        frames_per_buffer=1024
    )
    print("Stream created successfully for 24000Hz 1ch!")
    t0 = time.time()
    stream.write(audio_int16.tobytes())
    # Notice: Sam's code immediately called stop_stream and close!
    print(f"Wrote {len(audio_int16)} samples in {time.time() - t0:.4f}s. Now waiting 1.2s for drain...")
    time.sleep(1.2)
    stream.stop_stream()
    stream.close()
    print("Kokoro test playback finished.")
except Exception as e:
    print(f"Kokoro 24000Hz 1ch stream ERROR: {e}")

pa.terminate()
print("\n" + "=" * 70)
print("DIAGNOSTIC COMPLETED")
print("=" * 70)
