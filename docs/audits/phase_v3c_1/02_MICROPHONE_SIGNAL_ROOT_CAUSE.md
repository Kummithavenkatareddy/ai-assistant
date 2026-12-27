# Phase V3-C.1 — 02. Microphone Signal Root Cause

**Status:** Root cause reproduced live on physical Windows 11 hardware and fixed!

## 1. Live Hardware Probe Results (`scratch/probe_mic_devices.py`)

Measured across every non-virtual input device on this Windows 11 laptop (`0.25s`–`0.3s` raw PCM probe each):

| Device Index | Host API | Channels | Sample Rate | RMS | Peak | Nonzero Ratio | Left/Right RMS | Physical Device Name |
|---:|---|---:|---:|---:|---:|---:|---|---|
| `0` | MME | 2 | 44100 | `0.00003` | `0.00018` | `0.504` | `c0=0.00003, c1=0.00003` | Microsoft Sound Mapper - Input |
| `1` | MME | 2 | 44100 | `0.00001` | `0.00006` | `0.396` | `c0=0.00002, c1=0.00002` | Microphone Array (Intel® Smart) |
| **`8`** | **Windows DirectSound** | **2** | **44100** | **`0.14971`** | **`0.79021`** | **`0.425`** | **`c0=0.16832, c1=0.23289`** | **Microphone Array (Intel® Smart Sound Technology for Digital Microphones)** |
| `17` | Windows WASAPI | 2 | 48000 | `0.00001` | `0.00015` | `0.422` | `c0=0.00002, c1=0.00002` | Microphone Array (Intel® Smart Sound Technology for Digital Microphones) |

## 2. Exact Root Cause

`services/audio/audio_utils.py:369` previously hardcoded host-API priority as:
`WASAPI > DirectSound > MME`

On this Windows 11 Intel Smart Sound Technology array, **WASAPI shared-mode (48000 Hz)** delivered near-zero signal (`rms=0.00001`, `peak=0.00015`), causing OpenWakeWord diagnostics to report `rms=0.00000 / peak=0.00000 / score=0.0007 / BELOW_THRESHOLD`!  
**Windows DirectSound (44100 Hz)** on the **exact same physical microphone array** delivered **`rms=0.14971, peak=0.79021`** — **~15,000× stronger real live audio**, with zero stereo cancellation!

## 3. Fixes Applied (Zero Hardcoded Device Index)

1. **`services/audio/audio_utils.py:369–379`:** Switched default input host-API priority to **`DirectSound > WASAPI > MME`** (with explicit `SAM_INPUT_API=WASAPI|DIRECTSOUND|MME` override if ever needed). Never hardcodes a numeric device index (which was proven to shift between `8` and `7` across scans!).
2. **`services/audio/audio_input_runtime.py`:** Added bounded privacy-safe signal telemetry (`rms`, `peak`, `nonzero_ratio`, `zero_signal_warning` triggered after ~2.4s / 30 frames of `peak < 0.0005` during enabled capture) so a dead input stream is surfaced honestly instead of masked as healthy listening.

Verified live resolution:
```text
[AUDIO_DEVICE] RESOLVED_ONCE
name="Microphone Array (Intel® Smart Sound Technology for Digital Microphones)"
hostapi="Windows DirectSound"
sample_rate=44100
channels=2
RESAMPLE_TARGET=16000
```

Physical owner speech, wake-word triggering, and Whisper transcription remain **PENDING physical owner retest**.
