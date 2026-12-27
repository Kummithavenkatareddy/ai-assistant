# Native Audio Closure — 07. Final Handover

**Verdict:** **`READY FOR PHYSICAL RETEST`** *(explicitly **not** `AUDIO_FIXED` until the owner confirms real speech recognition, quiet-room waveform stillness, and physically audible playback on their hardware).*

---

## 1. Summary of Changes Completed

1. **Replaced Stale PyAudio DirectSound I/O with Pure `PySide6.QtMultimedia` ([`ui/dock_audio.py`](../../../ui/dock_audio.py))**
   - Eliminated the **83.3% stale looping DMA buffer** reproduced on Intel SST (`PyAudio DirectSound`: `30` frames, `5` unique SHA-256 hashes, `25` duplicates, looping `RMS=0.24..0.31`).
   - Verified **`QAudioSource`** native `16 kHz` mono `Int16` capture with zero resampling: **`31 / 31` unique frames (`0` duplicates, `39,680` samples, quiet-room `RMS=0.00001..0.00028`)**.
   - Replaced blocking `write()` output with pull-mode `_PCMReadDevice` + `QAudioSink`, draining cleanly before sending `PLAYBACK_COMPLETED` (`0.35s` tone → `0.500s` total elapsed, `EVENTS_ELAPSED=0.329s`).
   - Built-in SHA-256 duplicate-frame monitoring (`duplicate_frames` counter exposed in diagnostics).

2. **Unified System-Default Device Management ([`ui/dock_audio.py`](../../../ui/dock_audio.py), [`ui/floating_dock.py`](../../../ui/floating_dock.py))**
   - Implemented `DockAudioDeviceManager` defaulting to `FOLLOW_SYSTEM_DEFAULT` for both input and output.
   - Uses stable Core Audio hex endpoint IDs (`bytes(dev.id()).hex()`) instead of shifting PortAudio indices.
   - Zero hardcoded hardware names or backends (no Intel SST / Realtek / OnePlus / DirectSound / WASAPI hardcoding).
   - Subscribes to `QMediaDevices.audioInputsChanged` and `audioOutputsChanged`: never opens the mic while muted; cleanly stops/flushes/increments `generation`/reopens when actively listening; resolves active Windows default speaker at playback time.

3. **Removed Fake Waveform Animation & Manual Ack Barge-In Race ([`ui/floating_dock.py`](../../../ui/floating_dock.py), [`interaction/voice/session.py`](../../../interaction/voice/session.py), [`server/ws.py`](../../../server/ws.py))**
   - Removed the fake sine-wave fallback in `_WaveformWidget.paintEvent()`; bars render strictly from real fresh PCM RMS (`> 0.001`).
   - Added `skip_spoken_ack: bool = False` to `ConversationSession.activate()`; `MANUAL_LISTEN_START` jumps straight to `ACTIVE_LISTENING` with zero `"I'm here"` spoken ack/echo and zero false barge-in cancellation.

4. **Standalone Audio Diagnostics Mode ([`ui/system_tray.py`](../../../ui/system_tray.py), [`ui/launcher.py`](../../../ui/launcher.py), [`scripts/launch_sam.ps1`](../../../scripts/launch_sam.ps1))**
   - Upgraded `_AudioDiagnosticsDialog` with Microphone/Speaker dropdowns, live input meter, `frames`/`dup` counters, **Test Microphone**, **Test Speaker (Tone)**, **Test SAM Voice**, and **Restore Defaults**.
   - Added `--audio-diag` / `-AudioDiag` launcher switch to open audio diagnostics instantly without starting OVMS or backend models.

5. **Test Stability Fix ([`tests/ui/test_dock_audio_transport.py`](../../../tests/ui/test_dock_audio_transport.py))**
   - Switched `QCoreApplication` → `QtWidgets.QApplication` in `test_dock_speaker_playback_sam2_orders_and_acks_after_completion` so the combined pytest run executes cleanly without Qt GUI teardown crashes.

---

## 2. Verification Evidence

- **Fresh PCM SHA-256 live hardware check (`scratch/verify_qt_dock_audio.py`):** `31/31` unique (`0` duplicates), `rms=0.00001..0.00028` (quiet room), replacing PyAudio DirectSound `5/30` unique (`25` duplicates, `83.3%` stale replay).
- **Live `QAudioSink` drain check:** `status=COMPLETED`, `device_name='Speaker (Realtek(R) Audio)'`, `expected_sec=0.35`, `elapsed_sec=0.5`, `EVENTS_ELAPSED=0.329`.
- **Single clean combined regression (`task-1456`):** **`97 passed in 71.86s (0:01:11)`** (exit code `0`).
- **Process/repo hygiene:** Base commit `a3600c8` preserved; zero commits, resets, stashes, or pushes; no stray owned `ovms` / `main.py` / `ui.launcher` processes left running.

---

## 3. Deliverables Checklist (`docs/audits/native_audio_closure/`)

1. [SIGNAL_FRESHNESS_ROOT_CAUSE.md](SIGNAL_FRESHNESS_ROOT_CAUSE.md)
2. [AUDIO_ADAPTER_COMPARISON.md](AUDIO_ADAPTER_COMPARISON.md)
3. [SYSTEM_DEFAULT_DEVICE_MANAGEMENT.md](SYSTEM_DEFAULT_DEVICE_MANAGEMENT.md)
4. [WAVEFORM_AND_CONVERSATION_LIFECYCLE.md](WAVEFORM_AND_CONVERSATION_LIFECYCLE.md)
5. [LIVE_AUDIO_ACCEPTANCE.csv](LIVE_AUDIO_ACCEPTANCE.csv)
6. [REGRESSION_AND_OWNER_RETEST.md](REGRESSION_AND_OWNER_RETEST.md)
7. [FINAL_HANDOVER.md](FINAL_HANDOVER.md)

---

## 4. Owner Retest Commands

```powershell
# 1. Fast standalone Qt Multimedia diagnostics (no OVMS / no models)
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -AudioDiag

# 2. Full SAM application launch (dock + tray + backend + OVMS)
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -StartOvms
```

---

## 5. Frozen Boundaries & Open Gates

- **Architecture preserved:** Floating dock (`PySide6` + `QtMultimedia`) = sole conversational UI & physical audio I/O owner; backend (`CLIENT_INGRESS`) = sole processing/intelligence owner; React dashboard = 5-section management/monitoring UI (zero chat/mic/speaker); OVMS Profile B (`unified`, `Qwen3-VL-4B-Instruct` INT4 on `http://127.0.0.1:8101/v1`).
- **Disabled flags:** `SAM_VISUAL_ESCALATION_ENABLED=0`, `SAM_PERCEPTION_ALLOW_CLOUD_VISION=0`.
- **Open owner gates:** `AUDIO_FIXED` (awaiting physical speech/audibility confirmation), `PHYSICAL_SAFETY_PENDING`, `V2-B BLOCKED`.
