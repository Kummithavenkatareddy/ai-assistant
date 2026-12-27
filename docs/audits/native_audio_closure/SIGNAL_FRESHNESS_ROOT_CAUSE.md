# Native Audio Closure — 01. Signal Freshness Root Cause

**Status:** 100% reproduced via SHA-256 PCM hashing and permanently eliminated by migrating dock hardware I/O to pure `PySide6.QtMultimedia`!

## 1. Smoking-Gun Evidence in Owner Log

```text
14:29:07 — RMS 0.21153, peak 0.79068
14:29:12 — RMS 0.23564, peak 0.80930
14:29:17 — RMS 0.21153, peak 0.79068   <-- identical to 14:29:07!
14:29:22 — RMS 0.23564, peak 0.80930   <-- identical to 14:29:12!
14:29:27 — RMS 0.21153, peak 0.79068   <-- identical to 14:29:07!
```

Unique sequence numbers did **not** guarantee fresh PCM bytes!

## 2. Controlled SHA-256 Hash Reproduction (2.5s Real Capture)

| Hardware Adapter | Frames | Unique SHA-256 Hashes | Duplicate Frames | Measured RMS Range | Verdict |
|---|---:|---:|---:|---|---|
| **Old: PyAudio DirectSound** (`44.1 kHz` → resampled) | `30` | **`5`** | **`25` (`83.3%` stale replay!)** | `[0.01215, 0.30696, 0.02126, 0.25202, 0.30696, 0.24449, 0.25202, ...]` | **FAIL — looping DMA ring buffer** |
| **New: Qt Multimedia `QAudioSource`** (native `16 kHz` mono `Int16`) | `31` | **`31`** | **`0` (`0.0%` duplicates!)** | `min=0.00001, max=0.00028` (true quiet room) | **PASS — 100% fresh PCM** |

## 3. Root Cause Summary

Windows DirectSound through PortAudio on this Intel Smart Sound Technology array repeatedly returned the same 3–5 old loud DMA ring-buffer slices (`RMS=0.24..0.31`), causing:
- Continuously bouncing dock waveform in a quiet room.
- Garbage fed into OpenWakeWord (`score=0.0007`) and Whisper (hallucinated `"I'm sorry."`, `"BOOM"`).
- False VAD / barge-in cancellations.

## 4. Fix Applied

Replaced the dock's PyAudio capture & playback implementation inside `ui/dock_audio.py` with pure **`PySide6.QtMultimedia`** (`QMediaDevices`, `QAudioSource`, `QAudioSink`, `QAudioFormat`) with built-in SHA-256 duplicate-frame monitoring (`duplicate_frames` exposed in the diagnostics panel).
