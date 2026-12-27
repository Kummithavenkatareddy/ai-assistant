# Phase V4-D — 08. Voice and Application Integration

## 1. Owner Physical Audio Confirmation Recorded (11/11 Passing)

The owner physically completed and confirmed the full **11/11** Qt Multimedia audio checklist:
1. Windows default microphone detection
2. Windows default speaker detection
3. Quiet-room waveform stillness
4. Live speech waveform responsiveness
5. Audible test tone
6. Audible Kokoro spoken sentence
7. Bluetooth output switching
8. Restoration of Windows default output
9. Microphone switching
10. Manual speech transcription
11. Successful spoken response

**Decision:** The current pure `PySide6.QtMultimedia` dock-owned audio architecture (`CLIENT_INGRESS`, `SAM1`/`SAM2`, `FOLLOW_SYSTEM_DEFAULT`) is **accepted** for these tested owner scenarios. Audio architecture development was **not** reopened in Phase V4.

## 2. Targeted Playback-Time Barge-In Hardening

- **Root defect found in [`interaction/voice/session.py`](../../../interaction/voice/session.py):** When checking whether physical TTS playback is active during `PROCESSING`/`SPEAKING`, line 1356 checked only `tts_svc.is_playback_active() or tts_svc.is_speaking()`. In dock-owned `CLIENT_INGRESS` mode, physical playback runs inside the floating dock rather than the backend process — so `is_playback_active` evaluated to `False`!
- **Minimal fix applied:** `is_playback_active` now checks `bool(self._active_playback_request_id)` first (set on `TTS_PLAYING`, cleared on `PLAYBACK_COMPLETED`), ensuring dock-owned playback consistently activates the elevated speaker-bleed threshold (`0.020` with VAD / `0.035` energy floor).
- **Pre-existing test observation:** `tests/core/test_phase3_barge_in.py::TestPhase3BargeIn::test_25_genuine_sustained_speech_triggers_barge_in` fails both in the combined suite and in isolation (`AssertionError: SPEAKING != TRANSCRIBING`). It feeds a flat DC constant array (`np.full(1280, 0.04)`) at `rms=0.03` (< `0.035`), which real Silero/WebRTC VAD rejects as non-speech. Left strictly untouched (thresholds were NOT lowered and the test was NOT skipped or weakened).

## 3. Deterministic Layer-1 Capability Routing

Updated [`interaction/routing/layer1_router.py`](../../../interaction/routing/layer1_router.py) with `_is_v4_capability_task()`, evaluated **before** generic `_INFORMATIONAL_CHAT_PATTERNS`, eliminating `0`-model-call misroutes:
- `"What is the status of my AI Assistant project?"` → `TASK` (`4.089 ms`)
- `"What branch am I on?"` → `TASK` (`0.585 ms`)
- `"What was the last commit?"` → `TASK` (`0.457 ms`)
- `"What song is playing?"` → `TASK` (`0.543 ms`)
- `"Read Rahul's recent messages"` → `TASK` (`0.956 ms`)
- `"Reply to Rahul that I'll send the report tonight"` → `TASK` (`1.957 ms`)
- `"Skip track"` → `TASK` (`0.699 ms`)

## 4. Remaining Live Coexistence Checks (Owner Supervised)

- Acoustic coexistence with **Spotify actively playing** on laptop speakers while speaking commands and listening to Kokoro responses.
- Intentional real user barge-in during active speaker playback (verifying no self-echo or music triggers a WhatsApp approval).
- Manual Permission Centre fallback remains intact for any uncertain voice approval.
