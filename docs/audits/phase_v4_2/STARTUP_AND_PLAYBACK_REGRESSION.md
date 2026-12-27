# Phase V4.2 — Startup Readiness & Playback Completion Regression

**Status:** Both defects fixed and verified (`100 passed in 65.63s` via `agent\Scripts\python.exe`).

---

## 1. Premature `VOICE_READY` Ordering Defect

### Observed (`2026-12-27 21:37` Owner Log)
```text
21:37:24,212 [STARTUP] VOICE_READY   (fully_ready: True!)
21:37:25,069 [STARTUP] WAKE_READY
21:37:25,126 [AudioInputRuntime] Registered frame consumer: 'ConversationSession'
21:37:25,126 [AssistantManager] Canonical ConversationSession active
```
`VOICE_READY` fired `0.91 s` **before** wake-word and `ConversationSession` were actually initialized.

### Fix Applied ([assistant_manager.py](file:///c:/Users/kvred/projects/ai-assistant/services/assistant_manager.py))
- Added `_wake_ready`, `_conversation_session_ready`, and `_voice_ready_emitted`.
- `get_startup_readiness()` now exposes `tts_ready`, `stt_ready`, `wake_ready`, `conversation_session_ready`, `voice_initializing`, `voice_ready`, `voice_error`, `fully_ready`, and `voice_state_label`.
- `voice_ready` and `fully_ready` require **all four**: `tts_ready AND stt_ready AND wake_ready AND conversation_session_ready AND NOT voice_initializing`.
- Centralized `_emit_readiness_update(announce_voice_ready=True)` ensures `[STARTUP] VOICE_READY` emits exactly once when the final voice dependency completes.

### Warm-Cache NPU Contention Note (Preserved Baseline)
- V4.1 owner launch achieved **7.09 s warm Whisper NPU cache HIT** (`2026.3.0` cache isolated from global `2026.4.0`) and `FULLY_READY` at ~`14.18 s`.
- Earlier isolated `8766` run measured `13,496.4 ms` `admission_to_schedule_ms` during native OpenVINO NPU blob loading before releasing the GIL; no valid cache was purged or altered.

---

## 2. Playback Completion Premature-ACK Bug (Real Root Cause Found!)

### Previously Mischaracterized Symptom
`tests/ui/test_dock_audio_transport.py::test_dock_speaker_playback_sam2_orders_and_acks_after_completion` failed repeatedly (`0.144 s < 0.20 s` for a `0.25 s` test tone).

### Live Diagnostic Proof (`agent\Scripts\python.exe`)
```text
EVENTS: [('START', 347394.8358527, 0.25, 347394.61108),
         ('COMPLETE', 347395.0411515, {'request_id': 'T1', 'status': 'COMPLETED', 'device_name': 'Speaker (Realtek(R) Audio)', 'expected_sec': 0.25, 'elapsed_sec': 0.43})]
DT_START_TO_END: 0.2052988s
```
**Two real bugs** were found in [dock_audio.py](file:///c:/Users/kvred/projects/ai-assistant/ui/dock_audio.py):
1. `_check_playback_progress()` accepted `QAudio.State.IdleState` immediately after `_PCMReadDevice.finished` without verifying `elapsed >= self._active_expected_sec`.
2. `_active_started_mono = time.monotonic()` was recorded **before** `self._sink.start(self._read_dev)` opened the Windows WASAPI device (`~225 ms` blocking call), causing the drain clock to expire `~225 ms` early!

### Fix Applied
- Wait until `elapsed >= self._active_expected_sec` before emitting `COMPLETED` ACK.
- Stamp `self._active_started_mono = time.monotonic()` **after** `self._sink.start(self._read_dev)` returns so elapsed playback time tracks actual speaker audio rather than WASAPI open latency.
- **Result:** `test_dock_speaker_playback_sam2_orders_and_acks_after_completion` **PASSED** on real Windows hardware audio inside the `100 passed in 65.63s` suite!

---

## 3. Stale Shutdown `INTERRUPTED` Log Fix

### Observed (`2026-12-27 21:39–21:45` Owner Log)
```text
21:39:04,156 [TTSRuntime][COMPLETED] request_id=NOTIFY-task_613467e02cce5cdd9f13189dcd8f3beb acked=True
... (6m 37s later, during clean shutdown) ...
21:45:41,955 [TTS][NOTIFY-task_613467e02cce5cdd9f13189dcd8f3beb][INTERRUPTED]
21:45:41,955 [LATENCY][req_b1fa8a98][PLAYBACK_STOPPED]
```
The utterance had already completed and been ACKed at `21:39:04`; `TTSRuntime` never cleared `_active_request_id` / `_last_request_id`, so `stop()` at shutdown logged a misleading `INTERRUPTED` event.

### Fix Applied ([tts.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/voice/tts.py))
- Clear `_active_request_id` and `_last_request_id` when `TTSState.COMPLETED` is reached (both in `on_client_playback_completed()` and the `CLIENT_EGRESS` completion path).
- Verified by `test_tts_runtime_clears_active_id_on_completion` (**PASSED**).
