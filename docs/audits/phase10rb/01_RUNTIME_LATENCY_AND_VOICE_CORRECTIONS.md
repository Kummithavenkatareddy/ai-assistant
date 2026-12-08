# SAM — Phase 10R-B: Runtime Latency, Canonical Routing & Microphone Selection Corrections

**Date:** 2026-12-04  
**Phase:** `10R-B` (`Live Voice Responsiveness, Canonical Routing & Microphone Selection Correction`)  
**Status:** `PARTIALLY COMPLETE` (Software fixes, automated suites, build/bundle refresh, and non-mocked Whisper/Kokoro/Qwen3/ONNX latency measurements verified; owner-operated `python main.py --server` + browser live voice acceptance pending)

---

## 1. Confirmed Source-Level Root Causes (Dec 4 `10:24:11–10:32:53` Log Analysis)

The latest browser test (`localhost:5173` on Chrome against `python main.py --server`) proved that **wakeword (`0.928` vs `0.380`) and Whisper NPU STT (`698.6 ms`, `"Hey Sam, are you listening?"`) now function accurately**, and isolated seven downstream causes of the ~57.15-second unresponsiveness, disconnect (`10:27:17.920`), virtual mic fallback, and missing visual feedback:

1. **Microphone Auto-Selection (`WP1` — `AudioInputManager.ts`, `SettingsView.tsx`):**
   - Pre-permission `enumerateDevices()` returned empty labels/IDs, causing Chromium `getUserMedia({ deviceId: undefined })` to acquire `Default - Virtual Mic (Virtual Mic for AudioRelay)`.
   - Chromium's post-permission list places browser alias entries (`"default"` and `"communications"`) first; `choosePreferredPhysicalDevice` previously selected the `"communications"` alias (`Communications - Microphone Array (Intel® Smart Sound Technology for Digital Microphones)` in `10:26:10.745` log), and saving/treating alias or stale `deviceId` values as `explicitRequestedDeviceId` skipped virtual-mic replacement.
   - Switching devices stopped the `MediaStream` before tearing down Worklet/AudioContext capture nodes and did not advance a capture generation or reset backend wake buffers.
2. **Duplicate Classification Path (`WP2` — `session.py`, `main_agent.py`, `layer1_router.py`, `input_pipeline.py`):**
   - `ConversationSession._process_turn_async()` invoked `Layer1IntentRouter().classify()` (triggering Laya for `40.93s + 2.05s`), emitted a `USER_MESSAGE` event, then passed `interaction_decision`/`interaction_type` inside public `metadata` to `UnifiedInputPipeline.submit()`, which stripped those untrusted keys (`Stripped untrusted classification metadata override(s)`) and ran `MainAgent` a second time (`OPENROUTER` `6,447.83 ms`).
   - Neither `Layer1IntentRouter` nor `MainAgent._classify_deterministic()` matched presence/readiness checks like `"are you listening?"` deterministically.
3. **Laya Blocking Init & Dtype/Temperature Mismatch (`WP3` — `laya_classifier.py`):**
   - `LayaIntentClassifier` ran synchronously inside the voice turn on CPU (`cuda=False, xpu=False`), taking **`40.93s`** (`10:26:31.903 -> 10:27:12.837`).
   - Inspection of the cached checkpoint (`convaiinnovations/laya`) showed `float16` safetensors weights paired with `amp_dtype='bf16'` and an out-of-range calibration bucket (`choice:11+: 0.10058...`), triggering `expected scalar type BFloat16 but found Float`, failed partial `.model` harmonization, CPU fallback warnings, and uncalibrated low-confidence `CHAT` (`0.4325`, `2,045.31 ms`).
4. **Qwen3 Cold Startup & Readiness Overhead (`WP4` — `local_conversation_runtime.py`, `assistant_manager.py`, `input_pipeline.py`):**
   - `Qwen3-4B-Instruct-2507` compiled cleanly on GPU (`6.72s`) and generated replies quickly (`932.20 ms` / `0.93s`), but waited lazily until after `6.45s` OpenRouter triage completed, and readiness questions like `"are you listening?"` invoked both OpenRouter and Qwen3.
5. **Slow Wake Acknowledgement & `"Yes, ma'am."` Hallucination (`WP5` — `session.py`, `tts.py`):**
   - Waiting `completed.wait(timeout=2.5)` on uncached `"Hey, I'm here. Go ahead."` delayed `ACTIVATING -> ACTIVE_LISTENING` by **`2.52s`** while buffering `31` room/bleed frames (`rms=0.0006`) into `_activation_audio_buffer`, triggering Whisper NPU hallucination `"Yes, ma'am."` (`UNCERTAIN`).
6. **Sequential Socket Loop Stalling Audio (`WP7` — `server/app.py`, `server/ws.py`, `tts.py`):**
   - Even with `asyncio.to_thread` inside `handle_client_message`, `await ws_manager.handle_client_message(...)` inside `server/app.py`'s `while True: websocket.receive()` paused reading subsequent binary `SAM1` audio frames on that connection during slow `SUBMIT_COMMAND` execution.
   - At `10:27:17.920` (46 seconds after the transcript with zero visible progress or reply), the browser client disconnected (`Client disconnected. Active count: 0` — client close/navigation during stalled wait). At `10:27:29.042`, delayed TTS audio fell back to backend `Speaker (Realtek(R) Audio)` instead of suppressing stale disconnected `CLIENT_INGRESS` audio.
7. **Missing Voice Orb State Distinction (`WP8` — `orbPresentation.ts`, `App.tsx`, `ws.py`):**
   - `orbPresentation.ts` collapsed passive wakeword standby (`IDLE` + `listening=true`), `ACTIVATING` (`WAKE_WORD_DETECTED`), and `ACTIVE_LISTENING` into the same `"Listening"` label and did not handle `TRANSCRIPT_UNCERTAIN`, `LOCAL_CONVERSATION_MODEL_INITIALIZING`, `VOICE_RECOVERABLE_ERROR`, `SPEECH_DETECTED`, or `WAITING_FOR_USER`. `INITIAL_STATE`/`INITIAL_SNAPSHOT` also omitted current `voice_state`.

---

## 2. Exact Files Changed

| Area | File | Summary of Change |
| --- | --- | --- |
| `WP1` Mic Selection | `frontend/src/services/audio/AudioInputManager.ts` | Separated `explicitUserSelection` (`sam.audio.explicitInputDevice`) from auto-resolved hardware; added `isBrowserAudioDeviceAlias` filtering `"default"`/`"communications"` aliases below concrete hardware IDs; serialized `requestPermission()` & `selectDevice()` behind promise locks; fixed stale/unplugged ID recovery; added `captureGeneration`, clean node teardown, and explicit fallback policy reporting (`auto_physical` / `explicit_user` / `default_fallback` / `virtual_fallback`). |
| `WP1` Mic Settings UI | `frontend/src/components/settings/SettingsView.tsx` | Annotated `[Virtual]` / `[OS Alias]`, displayed `selectionPolicy`, `captureGeneration`, active hardware device, explicit virtual warning, and `"Enable Mic"` control whenever not listening. |
| `WP1` Frontend Tests | `frontend/src/services/audio/__tests__/AudioInputManager.test.ts` | Added 4 tests covering pre-permission empty labels + virtual default replacement, concrete vs alias ranking, stale saved ID recovery, explicit virtual preservation, and capture-generation reset on switch. |
| `WP2` Routing | `agents/main_agent.py` | Extended `_GREETING_PATTERNS` for `"are you listening"`, `"can you hear me"`, `"are you awake"`, `"what can you do"` (`< 3ms` L1 `CHAT`). |
| `WP2/3` Router & Laya | `interaction/routing/layer1_router.py`, `interaction/routing/laya_classifier.py`, `config/settings.json` | Disabled Laya cold synchronous blocking in live voice (`laya_enabled_in_live_voice: false` default); added full `nn.Module` CPU `float32` harmonization, temperature calibration check, uncalibrated low-confidence rejection (`< 0.60`), single-flight async init & `get_status()`. |
| `WP2/4` Pipeline & Qwen | `interaction/input_pipeline.py`, `interaction/voice/local_conversation_runtime.py`, `services/assistant_manager.py`, `providers/stt/streaming_stt.py` | Preserved `_UNTRUSTED_CONTROL_METADATA_KEYS` stripping while using single-pass `MainAgent` classification; added `_build_live_readiness_response()` (`< 40ms` warm); added `warmup_async()` + `get_status()` + latency metrics to `LocalConversationRuntime`; fixed `OpenVINOSTT` partial `TypeError` fallback; pre-cached short wake cues asynchronously at startup. |
| `WP5/6` Session & TTS | `interaction/voice/session.py`, `interaction/voice/tts.py`, `interaction/voice/speak.py`, `services/tts_service.py` | Removed duplicate pre-pipeline Laya/Layer1 classification & duplicate `USER_MESSAGE`; shortened `NATURAL_WAKE_ACKS` to `["I'm listening.", "I'm here.", "Go ahead."]`; added TTS cue PCM cache; transitioned `ACTIVATING -> ACTIVE_LISTENING` in `2.24ms`; guarded `_activation_audio_buffer` (`>= 2` frames `rms >= 0.015`) & post-ACK phantom fillers (`"Yes, ma'am."`); triggered Qwen `warmup_async` after transition off the lock; suppressed late playback for disconnected `CLIENT_INGRESS` sessions. |
| `WP7/8` WS & Orb UI | `server/app.py`, `server/ws.py`, `frontend/src/types/events.ts`, `frontend/src/state/orbPresentation.ts`, `frontend/src/App.tsx`, `frontend/src/state/orbPresentation.test.ts` | Decoupled WebSocket `receive()` via `handle_client_text_dispatch()` (background `SUBMIT_COMMAND` + FIFO per-socket control worker queue); included `voice_state` and `laya_ready` in `INITIAL_STATE`/`INITIAL_SNAPSHOT`; reset wake detector on `capture_generation`; mapped all 11 required voice states distinctly in `App.tsx` + `orbPresentation.ts`; added 1-time auto-resume when permission already granted. |
| `WP10` Tests | `tests/services/test_phase10rb_voice_responsiveness.py`, `scripts/select_tests.py` | Added 7 targeted tests across WP2–WP7 and registered suite in `select_tests.py` (`voice` T2). |

---

## 3. Classification Counts, Laya Policy, Continuous Mode & Latency Measurements

- **Microphone Selection Behavior (`WP1`):** Priority is strictly `1. Valid explicit user device -> 2. Concrete non-virtual physical microphone (excluding Chromium default/communications aliases) -> 3. Explicit/reported fallback only when no physical mic exists`. Verified in Chrome/jsdom simulation and clean TypeScript bundle (`dist/assets/index-hMoJ5G5T.js`).
- **Classification Call Counts (`WP2`):**
  - **Before (`"Hey Sam, are you listening?"`):** `2` heavy model classifications (`Laya` `40.93s + 2.05s` -> stripped by pipeline -> `MainAgent` `OpenRouter` `6.45s`) + `Qwen3` (`6.72s + 0.93s`) = **~57.15s** total (`0` user-facing readiness answer before disconnect at `~46s`).
  - **After (`"Hey Sam, are you listening?"`):** `0` Laya calls, `0` OpenRouter calls, `0` Qwen3 calls -> `MainAgent` L1 deterministic match (`2.40 ms`), live readiness response enqueued via `UnifiedInputPipeline` in **`39.47 ms` warm** (`828.73 ms` cold DB init).
- **Laya Initialization Policy (`WP3`):** Disabled by default on interactive live turns (`routing.laya_enabled_in_live_voice = false`), never blocks cold turns for 40s, converts all modules to CPU `float32`, marks warmup failures unready, and refuses uncalibrated predictions `< 0.60`. Full evaluation/re-calibration deferred to Phase 11.
- **Measured Non-Mocked Model & Stage Latencies (`WP9`, Post-Final-Edit on Windows Hardware):**

| Stage / Operation | Dec 4 Baseline Before | Phase 10R-B Measured After | Notes |
| --- | --- | --- | --- |
| Wakeword ONNX inference (`hey_sam.onnx`, `0.380`) | `0.928` live wake | `0.9673` (`3` hits, `WAKE_CONFIRMED` @ `0.940`) | Silence/negatives `<= 0.0012` |
| Wakeword confirm -> `ACTIVE_LISTENING` | `2,520 ms` (`2.52s`) | **`2.243 ms`** | Well below `<= 200 ms` target; cached cue async |
| Deterministic readiness (`"are you listening?"`) | `~57,150 ms` (Laya + OpenRouter + Qwen cold) | **`39.466 ms`** warm (`828.73 ms` cold first DB) | `MainAgent` L1 `2.40 ms`; `0` cloud/Laya/Qwen calls |
| `Kokoro` ONNX cold load | `2,290 ms` (`2.29s`) | **`2,152.53 ms`** | At startup |
| `Kokoro` wake cue synthesis (`"I'm listening."`) | `818.8 ms` (`"Hey, I'm here..."`) | **`2,830.47 ms`** first / **`0.012 ms` cached** | Pre-cached async in `AssistantManager.start()` |
| `OpenVINO Whisper large-v3-int8` (`NPU` cache HIT) | `8.49s` init / `0.699–1.337s` infer | **`9.19s` init / `1,396.59 ms` infer** (`RTF 0.28`) | Real `hey_sam_test_20260925_125001.wav` |
| `Qwen3-4B-Instruct-2507` (`GPU` INT4) cold compile | `6,723 ms` (`6.72s`) | **`4,780.31 ms` solo** (`14.83s` when concurrent w/ NPU load) | Triggered async on wake when policy permits |
| `Qwen3-4B-Instruct-2507` (`GPU` INT4) warm gen | `932.20 ms` (`61` chars) | **`1,097.61 ms`** (`76` chars) / **`181.60 ms`** (`8` chars) | Within `<= 2s` warm first-output budget when pre-warmed |
| Binary `SAM1` audio during blocked `SUBMIT_COMMAND` | Blocked socket `while True: receive()` | **`< 80 ms`** verified non-blocking + FIFO control order | Decoupled `handle_client_text_dispatch` |

- **Continuous Listening (`WP6`):** `inactivity_timeout_enabled: false` preserved (`0.0s` default); consecutive turns remain in `WAITING_FOR_USER <-> TRANSCRIBING` without repeating wakeword; `"stop listening"` cleanly returns to `IDLE`; bounded 30s turn chunk cap (`_max_turn_chunks = 375`).
- **Frontend States (`WP8`):** Orb cleanly differentiates `Microphone disabled`, `Microphone muted`, `Passive wakeword listening`, `Wakeword detected`, `Active listening`, `Speech detected`, `Transcribing`, `Preparing conversational model`, `Understanding your request`, `Speaking`, `Waiting for follow-up` (including uncertain speech prompt), and `Recoverable error`, independently of background tasks and `execution_ready`.

---

## 4. Targeted Post-Final-Edit Test Results (`WP10`)

- **Voice `T2` Impacted Backend + Frontend (`python scripts/select_tests.py --subsystem voice --tier T2 --include-frontend --run`):**
  - Backend: **`100 passed` in `33.98s`** (`14` test files, `0` failures)
  - Frontend targeted Vitest: **`36 passed` in `1.95s`** (`approvalState.test.ts`, `orbPresentation.test.ts`)
  - Frontend build (`tsc && vite build`): **Clean in `2.85s`** (`dist/assets/index-hMoJ5G5T.js`)
- **Routing / Laya / Qwen / WS Bridge Suite (`TESTING=1`, `7` files):** **`90 passed` in `24.43s`** (`0` failures)
- **Full Frontend Vitest (`npm.cmd test -- --run` inside `frontend/`):** **`11` test files, `73 passed` in `5.76s`**
- **Real ONNX Wakeword Diagnostic (`python scripts/diagnose_wakeword_model.py`):** **Passed (`exit 0`)**
- *(Not executed: Full offline `pytest tests/` regression per `AGENTS.md` §5; owner live hardware session remains `PENDING_HARDWARE`.)*

---

## 5. Mandatory Owner-Operated Live Verification Procedure (`python main.py --server`)

Ensure **both** backend and frontend are fresh (start backend cleanly with `python main.py --server`, and open the current frontend in browser via Vite `npm run dev` on `http://localhost:5173` — or latest built bundle — confirming in **Settings -> Microphone** that your physical `Microphone Array` is auto-selected cleanly rather than `AudioRelay` and orb shows **`Passive wakeword listening`**):

1. Say **`"Hey SAM"`** once at normal speaking volume.
2. Confirm **`Wakeword detected -> Active listening`** appears immediately on the orb (`<= 200ms`) and the brief cached acknowledgement plays smoothly.
3. Say **`"Are you listening?"`** and confirm a prompt live readiness reply citing your physical microphone without a multi-second delay.
4. Say **`"Tell me a joke"`** **without** repeating `"Hey SAM"` and confirm a natural spoken reply.
5. Ask one immediate follow-up question (e.g., `"Explain what an event loop is in one sentence"`) **without** repeating `"Hey SAM"`.
6. Remain completely silent for **`20 seconds`** while watching the orb stay in **`Waiting for follow-up`** (no timeout drop back to passive standby).
7. Ask another question after the 20-second pause **without** repeating `"Hey SAM"`.
8. Interrupt SAM mid-speech by speaking clearly while TTS is playing and verify immediate audio cancellation + new turn capture.
9. Say **`"Stop listening."`** and confirm transition back to **`Passive wakeword listening`** (`IDLE`).
10. Click Mute on the microphone button, verify capture stops (`Microphone disabled` / muted indicator) and `[AUDIO_INGRESS_SIGNAL]` stops arriving.
11. Unmute and test **wakeword accuracy over `10` independent trials** (say `"stop listening"` between trials to return to passive standby before each `"Hey SAM"` trial).
12. Record achieved pass rate (`X/10`), subjective response feel, and any UI/audio glitches.

**Remaining Blockers Before Phase 11:** Live owner confirmation of Steps `1–12` (including `>= 8/10` wakeword trials and clean continuous turn-taking in the active browser session) is required before Phase 10R-B closes and Phase 11 begins.
