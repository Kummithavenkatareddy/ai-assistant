# Phase V4.5 — Audio Format Contract & Explicit Laptop Endpoints

**Date:** 2026-12-28

## 1. PCM Format Audit (`CHANNELS=2, SAMPLES=29696, FRAMES=29696, BYTES=118784, DTYPE=float32`)

- **Verdict:** **Incorrect telemetry only — NOT an encoding/decoding defect.**
- `interaction/voice/tts.py:897` called `_capture_p019_pcm(audio_test_id, samples, sample_rate, 2)`, **hardcoding `channels=2`**.
- Actual Kokoro ndarray output is **1D mono `float32`**: `29,696 × 4 bytes = 118,784 bytes` (`1.237 s` at `24 kHz`).
- **Fix Applied:** Compute actual `_gen_channels = 1 if np.asarray(samples).ndim == 1 else max(1, int(np.asarray(samples).shape[1]))` and pass it to `_capture_p019_pcm()`.

## 2. Single Authoritative Format Pipeline (Zero Double Conversion)

| Stage | Sample Rate | Channels | Format / Dtype | Verified |
|-------|-------------|----------|----------------|----------|
| Kokoro synthesis | `24,000 Hz` | `1` (mono) | `float32` | Yes (`tts.py`) |
| `SAM2` WS transport (`server/ws.py`) | `24,000 Hz` | `1` (mono) | `pcm_s16le` (`int16`) | Yes (`channels=1`, `29–33` chunks) |
| `DockSpeakerPlayback` resample | `24,000 → 48,000 Hz` | `1 → 2` (single interleave) | `SampleFormat.Float` (`float32`) | Yes (`dev.preferredFormat()`) |
| `QAudioSink` Realtek output | `48,000 Hz` | `2` (stereo) | `SampleFormat.Float` | Yes (`Error.NoError`, `bytes_read == payload_bytes`) |

## 3. Stable Qt Core Audio Endpoint IDs (Explicit Laptop Recovery Selection)

Enumerated live via `PySide6.QtMultimedia.QMediaDevices` (no temporary indices, no OS changes, AudioRelay virtual endpoints excluded):

| Role | Description | Stable Qt Hex Endpoint ID | Preferred Format |
|------|-------------|---------------------------|------------------|
| **Input (selected)** | `Microphone Array (Intel® Smart Sound Technology for Digital Microphones)` | `7b302e302e312e30303030303030307d2e7b30623730643836642d353862382d346466652d613231652d3430633161366234666661337d` | `48000 Hz`, `2 ch`, `Float` |
| **Output (selected)** | `Speaker (Realtek(R) Audio)` | `7b302e302e302e30303030303030307d2e7b34356435393763382d376236332d343431342d396164382d3936663533653365393964657d` | `48000 Hz`, `2 ch`, `Float` |
| Input (ignored) | `Virtual Mic (Virtual Mic for AudioRelay)` | *(not selected)* | `48000 Hz`, `2 ch`, `Float` |
| Output (ignored) | `Virtual Speakers (Virtual Speakers for AudioRelay)` | *(not selected)* | `48000 Hz`, `2 ch`, `Float` |

Added `DockAudioDeviceManager.select_input_by_name()` and `select_output_by_name()` in `ui/dock_audio.py`, preserving `FOLLOW_SYSTEM_DEFAULT` and strict non-fallback behavior when an explicit endpoint is unavailable.
