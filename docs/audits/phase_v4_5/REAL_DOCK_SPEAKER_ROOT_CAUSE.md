# Phase V4.5 — Real Dock Speaker Root Cause

**Date:** 2026-12-28  
**Base Commit:** `a3600c8` (uncommitted working tree preserved)

## 1. Confirmed Primary Root Cause (Indisputable Hardware Measurement)

Every single stage of SAM's audio pipeline — Kokoro synthesis, `TTSRuntime`, `WebSocketConnectionManager`, `SAM2` framing, `DockBackendClient`, `DockSpeakerPlayback`, `QAudioSink`, and playback acknowledgement — **was already functioning end-to-end on `Speaker (Realtek(R) Audio)`**.

The **actual reason** the owner heard zero sound (startup greeting, conversational responses, `"WhatsApp is open."`, and diagnostic tones) is:

```text
MY_PID= 11432 EXE= C:\Users\kvred\AppData\Local\Python\pythoncore-3.14-64\python.exe
SESSION[2] pid=11432 name=python.exe vol=0.000 muted=True peak=0.1801 state=1
sid={0.0.0.00000000}.{45d597c8-7b63-4414-9ad8-96f53e3e99de}|\Device\HarddiskVolume3\Users\kvred\AppData\Local\Python\pythoncore-3.14-64\python.exe%b{00000000-0000-0000-0000-000000000000}
```

- **Windows Volume Mixer per-application session for `python.exe` is `MUTED = True` and `VOLUME = 0.000`.**
- Realtek master endpoint (`eConsole`, `eMultimedia`, `eCommunications`) is **unmuted at `1.0` (`0.0 dB`)**.
- Pre-fader `IAudioMeterInformation.GetPeakValue()` on `python.exe`'s Core Audio session hit **`0.1801`** for the `440 Hz` tone and **`0.3652`** for Kokoro speech.
- Post-fader endpoint peak on `Speaker (Realtek(R) Audio)` was **`0.0012`** (both for `QAudioSink` and for `winsound.PlaySound()`!), proving the silence originates strictly inside the Windows per-app mixer mute/zero-volume setting for `python.exe`.

> **OS Settings Policy:** Per owner rule §3, SAM does **not** automatically modify Windows system-wide or per-app audio settings. The owner must unmute **Python** in Windows **Settings → System → Sound → Volume mixer** (set to 100%).

## 2. Diagnostic Guard Added

- Added read-only `probe_windows_app_audio_session()` in `ui/dock_audio.py` using Windows Core Audio (`IAudioSessionManager2`, `ISimpleAudioVolume`, `IAudioEndpointVolume`).
- `DockSpeakerPlayback` now emits:
  - `[DOCK_PLAYBACK_MUTED_SESSION]` WARNING whenever `app_session_muted=True` or `app_session_volume <= 0.01`.
  - `[DOCK_PLAYBACK_MUTED_ENDPOINT]` WARNING whenever the selected speaker endpoint itself is muted or zero.
  - `[DOCK_PLAYBACK_COMPLETED]` INFO with `device`, `chunks`, `payload_bytes`, `bytes_read`, `processed_ms`, `expected_s`, `elapsed_s`, `sink_vol`, `app_muted`, `app_vol`, `ep_muted`, `ep_vol`, and `sink_error`.

## 3. Real Production Dock + Real Backend Verification (`task-2584`)

Ran real `FloatingDockWindow` + `DockBackendClient` + `DockSpeakerPlayback` + `QAudioSink` + `AppRuntime` on port `8765` (NO fake egress lambdas):

| Test | Utterance / Source | Chunks | Payload / Read Bytes | Processed / Expected | Pre-Fader Peak | Mixer State | Terminal |
|------|-------------------|--------|----------------------|----------------------|----------------|-------------|----------|
| **A** | `440 Hz` local tone | `0` | `134,400 / 134,400` | `350.0 / 350.0 ms` | `0.1801` | `app_muted=True, app_vol=0.0` | `COMPLETED` |
| **B** | Local Kokoro speech | `1` | `720,896 / 720,896` | `1,856.6 / 1,877.0 ms` | `0.3652` | `app_muted=True, app_vol=0.0` | `COMPLETED` |
| **C** | Kokoro → `SAM2` WS → real dock | `29` | `1,097,728 / 1,097,728` | `2,846.0 / 2,859.0 ms` | — | `app_muted=True, app_vol=0.0` | `COMPLETED` |
| **D** | Startup greeting (`GREETING-v45-test`) | `33` | `1,236,992 / 1,236,992` | `3,196.6 / 3,221.0 ms` | — | `app_muted=True, app_vol=0.0` | `COMPLETED` |
| **F** | Playback while mic `MUTED` | `27` | `1,007,616 / 1,007,616` | `2,615.3 / 2,624.0 ms` | — | `app_muted=True, app_vol=0.0` | `COMPLETED` |

*Physical audibility remains pending owner unmuting Python in Windows Volume Mixer and confirming sound from the Realtek speakers.*
