# Phase V4.3 — Wake Word & Audio Transport Continuity

**Status:** Critical Windows 11 `QAudioSource` restart feedback loop **FOUND & FIXED** (verified live on Intel SST hardware!). Wake/manual event separation complete.

---

## 1. The Infinite `QAudioSource` Restart Loop (`seq=0,1,0,1` & 48% Audio Loss)

### Live Reproduction (`FloatingDockWindow` + Real Intel SST Mic)
```text
OUT_CHANGED t=351006.244 id='Speaker (Realtek(R) Audio)'
IN_CHANGED  t=351006.314 id='Microphone Array (Intel® Smart Sound Technology for Digital Microphones)'
OUT_CHANGED t=351006.574 id='Speaker (Realtek(R) Audio)'
IN_CHANGED  t=351006.643 id='Microphone Array (Intel® Smart Sound Technology for Digital Microphones)'
...
SEQS: [0, 1, 0, 1, 0, 1, 0, 1, 2, 0, 1, 0, 1]
DTS:  [83.2, 227.5, 82.7, 241.7, 74.3, 254.6, 73.5, 85.5, 185.5, 83.7, 245.5, 83.5]
TOTAL_FRAMES_IN_2S: 13   (~6.5 fps — ~48% of audio lost!)
```
Opening `QAudioSource` caused Windows Core Audio / Qt Multimedia to emit spurious `audioOutputsChanged` and `audioInputsChanged` notifications for the **exact same** device IDs. `DockAudioDeviceManager` forwarded them unconditionally, `FloatingDockWindow._on_audio_devices_changed()` tore down and restarted `QAudioSource`, wiped `_fifo`, reset `self._sequence = 0`, and starved both **OpenWakeWord** (needs 16 contiguous 80 ms frames!) and **Whisper STT**!

### Fix Applied ([dock_audio.py](file:///c:/Users/kvred/projects/ai-assistant/ui/dock_audio.py), [floating_dock.py](file:///c:/Users/kvred/projects/ai-assistant/ui/floating_dock.py), [audio_ingress.py](file:///c:/Users/kvred/projects/ai-assistant/server/audio_ingress.py))
- `DockAudioDeviceManager` tracks `_last_input_id` / `_last_output_id` and suppresses spurious notifications when resolved IDs did not actually change; emits distinct `input_device_changed` / `output_device_changed`.
- `FloatingDockWindow` connects only `input_device_changed` to `_on_audio_devices_changed()`.
- `DockMicCapture.switch_device_if_active()` returns `False` (no restart) when the resolved input ID matches `self._device_id` and capture is active.
- `server/audio_ingress.py` adds `sequence_restarts` and `total_samples_received` session counters.

### Verified Live Post-Fix (`FloatingDockWindow` + Real Intel SST Mic)
```text
SEQS: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23]
DTS:  [83.0, 74.6, 79.8, 83.8, 74.1, 84.0, 83.3, 74.2, 84.5, 75.0, 83.9, 74.1, 83.5, 84.0, 73.9, 83.9, 83.7, 73.6, 82.8, 84.3, 73.5, 83.0, 74.4]
TOTAL_FRAMES_IN_2S: 24   (12.0 fps — 100.0% continuous, ZERO restarts!)
```

---

## 2. Operating Modes & Event Separation

- **`MIC_OFF`:** default privacy-safe startup; zero capture/streaming.
- **`WAKE_STANDBY`:** new dock context-menu toggle `"Hands-Free Wake Standby (Hey SAM)"` streams uninterrupted 16 kHz PCM to `OpenWakeWordDetector` **without** sending `MANUAL_LISTEN_START`.
- **`ACTIVE_LISTENING`:** manual mic click emits distinct **`MANUAL_LISTEN_ACTIVATED`** (never `WAKE_WORD_DETECTED`!) in [session.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/voice/session.py).
- **Admission Ack Guard:** `notify_task_admitted()` skips `"On it: ..."` for `WAITING_FOR_USER`, `CLARIFICATION_REQUIRED`, and `WAITING_APPROVAL`.

---

## 3. Investigation of Historical `test_25_genuine_sustained_speech_triggers_barge_in`

Inspected `tests/core/test_phase3_barge_in.py:609–625`:
- The fixture feeds a pure 2-tone sine (`0.032 * sin(300Hz) + 0.032 * sin(600Hz)`, RMS `~0.032`).
- Silero neural VAD rejects synthetic dual-sine waveforms as non-speech, and `0.032` sits below the acoustic fallback threshold (`0.035`).
- **Decision:** Do **NOT** weaken Silero VAD or lower echo-rejection thresholds just to make a synthetic sine pass. Genuine physical owner speech barge-in protection is intentionally preserved.
