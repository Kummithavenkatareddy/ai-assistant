# SAM — Phase 10R: Wakeword Root Cause & Voice Remediation Report

**Date:** 2026-12-04  
**Phase:** `10R` (`Real Runtime Wakeword Failure Remediation & Continuous Listening Acceptance`)  
**Status:** `PARTIALLY COMPLETE` (Root causes isolated and fixed in codebase; offline/headless, Tauri/Vite build, and stored-WAV real ONNX checks passed; live owner microphone/speaker acoustic hardware verification pending)

---

## 1. Executive Summary

Desktop testing on December 4, 2026 revealed that spoken `"Hey SAM"` wakeword detection failed continuously in production, live audio frames arrived up to `7956.7ms` late, continuous voice exited after `12.0s` of inactivity, startup greetings rendered twice, background EpisodicMemory summarization triggered heavy OpenRouter LLM calls on trivial window switches, deterministic WhatsApp planning failed validation on `"contact_name"`, and the UI orb displayed `109 other active tasks` while `IDLE`.

Systematic forensic log analysis (`logs/sam.log`), PyAudio device inspection, real ONNX diagnostic evaluation (`scripts/diagnose_wakeword_model.py`), and end-to-end audio ingress/UI/runtime tracing proved that **`models/wakeword/hey_sam.onnx` (`214,454` bytes) is healthy and accurate** (`score=0.940 -> 0.9673`, `WAKE_CONFIRMED` on positive speech WAV; `0.0007` on silence). Wakeword failure was caused by silent virtual microphone capture (`AudioRelay` virtual mic capturing all-zero `rms=0.0000` PCM frames), coupled with Web Audio capture/resampling bugs and WebSocket event-loop blocking during synchronous LLM triage.

---

## 2. Verified Root Causes (`logs/sam.log` & Controlled Probes)

### 2.1 Primary Wakeword Failure — Virtual Microphone Zero-Signal Capture
- **Observed Dec 4 Runtime Evidence:** `AudioDeviceManager.resolve_input_device()` (`services/audio/audio_utils.py`) did not filter virtual audio drivers and selected Windows WASAPI index `14` (`Virtual Mic (Virtual Mic for AudioRelay)`, `48kHz, 2ch`) instead of the physical microphone WASAPI index `15` (`Microphone Array (Intel® Smart Sound Technology for Digital Microphones)`, `48kHz, 2ch`).
- **Frontend Capture Gap:** `AudioInputManager.ts` passed `deviceId: undefined` when no mic was manually chosen (no device dropdown existed in `SettingsView.tsx`), causing the browser WebView2 `getUserMedia` stream to open the silent OS default virtual microphone.
- **Audio Pipeline Signal Evidence:** All `1,838` frames delivered to wakeword detection during the Dec 4 run contained flat zero PCM (`rms=0.0000`), producing constant baseline score `score=0.0007` across the entire session.
- **Worklet & Graph Defects (`AudioWorkletCode.ts`, `AudioInputManager.ts`):**
  - `AudioWorkletCode.ts` dropped multi-channel stereo averaging and fractional sample-rate carryover across render quanta (`pos - inLen` / `lastSample`), introducing block-boundary discontinuity distortion on `48kHz -> 16kHz` downsampling.
  - `AudioInputManager.ts` lacked a `workletNode -> muted GainNode(0) -> ctx.destination` graph sink, lacked `MediaStreamTrack` mute/unmute/devicechange listeners, and exposed no signal diagnostics or device selection UI.
  - `WakeWordService.start()` and `SamWakeWordEngine.__init__()` eagerly resolved PyAudio hardware even when `CLIENT_INGRESS` (browser/Tauri WebSocket mic streaming) was the active audio source.

### 2.2 Secondary Voice & Orchestration Latency (`age=7956.7ms`)
- **WebSocket Event-Loop Stall (`server/ws.py`):** `SUBMIT_COMMAND`, `RESOLVE_APPROVAL`, `CANCEL_TASK`, and `MODIFY_TASK` invoked synchronous handlers (`pipeline.submit()`, etc.) directly on the FastAPI/Uvicorn `asyncio` event loop thread. During `req_4a8d0c0c`, synchronous `MainAgent.classify_sync()` (`OpenRouter` `7,536.20ms`) stalled the event loop, causing incoming client audio frames to queue with `age=7956.7ms`.
- **Activation Synchronization (`interaction/voice/session.py`):** `ConversationSession.on_audio_frame()` called synchronous `activate()` blocking up to `completed.wait(timeout=2.0)` on non-capture threads even under `CLIENT_INGRESS`.

### 2.3 Continuous Voice Auto-Exit (`12.0s` Timeout)
- `ConversationSession` (`interaction/voice/session.py`) and `config/settings.json` enforced `conversation_mode_timeout: 12.0s` (`Inactivity timer started (12.0s)`), prematurely dropping continuous voice back into wakeword-only standby during natural pauses.

### 2.4 Non-Wakeword Production Bugs Surfaced in Dec 4 Evidence
1. **Background EpisodicMemory Summarization Tagged as Foreground Voice Command (`memory/episodic_memory.py`):** Window-tracking episodes without `is_foreground(False)` / `BACKGROUND_MEMORY` context triggered OpenRouter summarization (`12–40s`) logged with `source=VOICE trigger=USER_COMMAND user_initiated=true` on transient `<60s` Chrome/Antigravity/SnippingTool window flips.
2. **Deterministic WhatsApp Tool Parameter Mismatch (`orchestration/planning/planner.py`):** Deterministic planner mapped `"whatsapp.send_message"` using `"contact"` instead of required `"contact_name"`, raising `PlanValidationError: Task 'step_1' missing required parameter 'contact_name' for tool 'whatsapp.send_message'`.
3. **109 Ghost Active Tasks While IDLE (`contracts/events.py`, `events/projections/tasks.py`, `server/ws.py`, `server/router.py`, `orbPresentation.ts`):** `database/memory.db` contained `110` parked historical `WAITING_FOR_USER` rows dated `2026-11-24 17:05:21` with `waiting_reason='Recovery requires review of the original request'` (plus `COMPLETED: 55, FAILED: 130, CANCELLED: 10`), causing `useTaskActivity` + `orbPresentation.ts` to project `1` foreground + `109 other active tasks` while `IDLE`.
4. **Duplicate Startup Greeting (`interaction/voice/speak.py`, `services/assistant_manager.py`, `server/ws.py`, `frontend/src/App.tsx`):** `AssistantManager.release_initial_greeting()` emitted `GREETING` on `EventBus`, and `self.speech.speak(greeting)` invoked `_ensure_user_event(greeting)` producing a second `SAM_RESPONSE` (`ev_2`) with a distinct `event_id`; neither `ws._conversation_history` nor `App.tsx` deduplicated them.
5. **Local Conversational Model Confusion:** Dec 4 logs showed `SAM_LLM_MODE=CLOUD` while routing `CHAT` to `local_conversation` (`Qwen3-4B-Instruct-2507` GPU, `20.84s` cold load + `1.45s` warm inference). Inspection of `tests/core/test_phase2d_local_conversation_model.py` confirmed this is intentional `RoutingPolicy.CONVERSATIONAL` fast-path behavior (`SAM_LLM_MODE` governs `CLOUD_AGENT`).

---

## 3. Real Wakeword ONNX Model Diagnostic Baseline (`models/wakeword/hey_sam.onnx`)

Re-executed post-final-edit via `python scripts/diagnose_wakeword_model.py`:

- **Model File:** `models/wakeword/hey_sam.onnx` (`214,454` bytes)
- **Tensor Signatures:** Input `x` shape `[1, 16, 96]` (`tensor(float)`), Output `sigmoid` shape `[1, 1]` (`tensor(float)`)
- **Active Threshold:** `0.380` (preserved unchanged per project constraints)

| Audio Sample | Length (samples) | RMS | Peak | Nonzero Ratio | Clipping Ratio | Frames | Max Score | p95 Score | Hits >= 0.380 | Confirmed Events |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `SILENCE` (synthetic) | `32,000` | `0.0` | `0.0` | `0.0` | `0.0` | `32` | `0.0007` | `0.0007` | `0` | `0` |
| `LOW_NOISE` (synthetic) | `32,000` | `0.005006` | `0.021942` | `0.995` | `0.0` | `32` | `0.001` | `0.0009` | `0` | `0` |
| `synthetic_neg.wav` | `32,000` | `0.00151` | `0.005951` | `0.9842` | `0.0` | `32` | `0.0008` | `0.0008` | `0` | `0` |
| `test_mic_rec_20260925_121326.wav` | `15,360` | `0.0001` | `0.000916` | `0.721` | `0.0` | `19` | `0.001` | `0.0009` | `0` | `0` |
| `hey_sam_test_20260925_125001.wav` | `79,360` | `0.040241` | `0.579712` | `0.784` | `0.0` | `69` | `0.9673` | `0.0228` | `3` | `1` (`0.940 -> 0.967`) |

**Detected Windows Input Devices:** WASAPI index `14` (`Virtual Mic (Virtual Mic for AudioRelay)`, `virtual=True`) vs physical WASAPI index `15` (`Microphone Array (Intel® Smart Sound Technology for Digital Microphones)`, `48kHz, 2ch, virtual=False`).

---

## 4. Implemented Remediations (`WP1–WP6`)

| Work Package | Files Modified / Added | Summary of Concrete Fix |
| --- | --- | --- |
| `WP1` Audio & Device Routing | `services/audio/audio_utils.py`, `services/wake_word_service.py`, `services/wakeword/engine.py`, `providers/wakeword/openwakeword_provider.py`, `server/audio_ingress.py`, `services/audio/audio_input_runtime.py` | Added `VIRTUAL_AUDIO_DEVICE_KEYWORDS`, `is_virtual_audio_device_name()`, and `compute_pcm_signal_stats()`; prioritized physical mics over virtual drivers in `resolve_input_device()` & `diagnose_and_verify_microphone()`; bypassed physical PyAudio init under `CLIENT_INGRESS` (`device_index=-1`); added `interval_ms`, `queue_age_ms`, `[AUDIO_INGRESS_SIGNAL]`, `record_ingress_signal`, and extended `/api/audio/microphone` / status telemetry. |
| `WP2` Frontend Web Audio & UI Mic Controls | `frontend/src/services/audio/AudioWorkletCode.ts`, `frontend/src/services/audio/AudioInputManager.ts`, `frontend/src/components/settings/SettingsView.tsx`, `frontend/src/types/events.ts`, `frontend/src/App.tsx` | Implemented stereo-to-mono averaging and `lastSample` fractional linear interpolation carryover in `AudioWorkletCode.ts`; added Stage 1/2 RMS/peak/nonzero/clipping telemetry; added `GainNode(0)` sink connection, `localStorage` device persistence, auto-selection of physical mic over virtual drivers, `track.onmute`/`onunmute` + `ondevicechange`, `track_meta` reporting, live Microphone Selector + RMS meter + Refresh/Enable buttons in `SettingsView.tsx`, and `voiceReadiness` hints in `App.tsx`. |
| `WP3` Non-Blocking Audio & Continuous Mode | `server/ws.py`, `interaction/voice/session.py`, `config/settings.json` | Offloaded synchronous `SUBMIT_COMMAND`, `RESOLVE_APPROVAL`, `CANCEL_TASK`, and `MODIFY_TASK` calls onto worker threads via `asyncio.to_thread(...)`; added `async_ack` non-blocking activation path under `CLIENT_INGRESS` in `ConversationSession.on_audio_frame()`; set `inactivity_timeout_enabled: false` (`inactivity_timeout_seconds = 0.0` default) unless explicitly enabled. |
| `WP4` Readiness Telemetry & Ghost Tasks | `contracts/events.py`, `events/projections/tasks.py`, `server/schemas.py`, `server/router.py`, `server/ws.py`, `frontend/src/types/tasks.ts`, `frontend/src/state/orbPresentation.ts` | Added `is_parked_historical` classification for `Recovery requires review of the original request` rows so `database/memory.db` remains untouched while `INITIAL_SNAPSHOT`, `/api/tasks?status=ACTIVE`, `/api/system/telemetry`, and `orbPresentation.ts` exclude historical parked tasks (`include_parked=true` opt-in); added `_build_voice_readiness()` reporting ingress/mic/virtual-mic warnings. |
| `WP5` Memory, Planner & Greeting Hygiene | `memory/episodic_memory.py`, `orchestration/planning/planner.py`, `interaction/voice/speak.py`, `services/assistant_manager.py`, `interaction/input_pipeline.py` | Scoped EpisodicMemory background summarization as `BACKGROUND` / `BACKGROUND_MEMORY` (`user_initiated=False`, `set_is_foreground(False)`) and skipped LLM summarization on `<60s` or `<=2`-app `<180s` flips with zero commands/conversations; fixed `"whatsapp.send_message"` deterministic planner mapping to `"contact_name"`; added `mark_user_event_emitted()` and greeting dedup across `ws._conversation_history` and `App.tsx`. |
| `WP6` Regression & Diagnostic Tooling | `scripts/diagnose_wakeword_model.py`, `tests/services/test_phase10r_wake_remediation.py`, `scripts/select_tests.py`, `frontend/src/services/audio/AudioInputManager.test.ts`, `frontend/src/state/orbPresentation.test.ts` | Added repeatable `T4` real-ONNX wakeword diagnostic script; added `10` targeted Python tests and new frontend Vitest unit tests covering virtual mic filtering, signal telemetry, `AudioInputManager` capture/selection, parked task suppression, and dedup. |

---

## 5. Verification Summary (All Executed Post-Final-Edit, Zero Failures)

- **Voice `T2` Impacted Backend + Frontend Suite (`python scripts/select_tests.py --subsystem voice --tier T2 --include-frontend --run`):**
  - Backend: **`86 passed` in `53.35s`** across `12` test files (`test_phase10r_wake_remediation.py` [10], `test_phase10_continuous_voice.py` [11], `test_voice_session.py` [20], plus audio ingress/STT/TTS/wakeword suites).
  - Frontend targeted Vitest: **`35 passed` in `3.93s`**.
  - Frontend TypeScript & Vite production bundle (`tsc && vite build`): **Passed in `4.78s`**.
- **Impacted `T3` Core / Architecture / Server / WhatsApp / Memory Suite (`TESTING=1`, `8` files):**
  - Executed `test_phase9r_c3_contract_neutrality.py`, `test_architecture_rules.py`, `test_websocket_bridge.py`, `test_fastapi_server.py`, `test_task_ux_endpoints.py`, `test_whatsapp_resolution_remediation.py`, `test_phase2d_local_conversation_model.py`, `test_phase9r_c7_memory_and_provider_lifecycle.py`: **`86 passed` in `105.13s`**.
- **Full Frontend Vitest Suite (`npm.cmd test -- --run`):**
  - **`11 test files, 68 passed` in `5.33s`**.
- **Tauri Rust Compilation (`cargo check --manifest-path src-tauri/Cargo.toml`):**
  - **Passed in `28.57s`**.
- **Live Server Boot & `/health` Smoke (`uvicorn server.app:app`, `TESTING=1`, isolated `SAM_DATA_DIR`):**
  - Returned HTTP 200 `{'status': 'ok', 'execution_ready': True, 'system_state': 'IDLE', 'uptime_seconds': 2.27, 'version': '2.0.0', 'vad_active': False, 'audio_frames_received': 0}` in **`3.83s`**.
- **Targeted `T4` Real ONNX Diagnostic (`python scripts/diagnose_wakeword_model.py`):**
  - **Passed** (`hey_sam_test_20260925_125001.wav` -> `max_score=0.9673`, `hits_above_threshold=3`, `confirmed_events=1`).

*(Consistent with `AGENTS.md` §5 and `docs/TESTING.md`, full offline `T5` regression `pytest tests/` was not run; physical owner-spoken microphone and loudspeaker hardware tests remain outside headless CLI capability.)*
