# Phase V3-C.1 — 09. Final Handover

## **VERDICT: `READY FOR PHYSICAL RETEST`**

All six live defects reported from the owner's physical launch have been root-caused, fixed, and verified via targeted automated tests + real hardware probing + visual screenshot inspection. Note: an externally owned OVMS `unified` process (`PID 7888`, started at `11:20:49` during the owner's earlier launch, serving `Qwen3-VL-4B-Instruct` on `http://127.0.0.1:8101/v1`) was detected and intentionally **preserved** (will be reused automatically by `launch_sam.ps1`).

## 1. Root Causes & Fixes Summary

| Issue | Exact Root Cause | Fix |
|---|---|---|
| **1. Dock microphone flat `0.00000`** | `audio_utils.py:369` preferred **WASAPI** (48 kHz, measured **`rms=0.00001`**!) over **DirectSound** (44.1 kHz, measured **`rms=0.14971, peak=0.79021`** — 15,000× stronger!) | Switched default priority to **`DirectSound > WASAPI > MME`** (env override `SAM_INPUT_API`) + added `zero_signal_warning` after 30 silent frames in `audio_input_runtime.py` |
| **2. Text panel took `14.84s` to collapse** | Dock waited for `COMMAND_ACCEPTED`, which waited for blocking `pipeline.submit()` (`MainAgent`+`PlannerAgent`) | Dock collapses **immediately (`17.29 ms`)** showing **`Sending...`**, preserves draft until early **`COMMAND_RECEIVED`** WS ACK, restores recoverable draft on failure |
| **3. React dashboard `Offline / Invalid session token`** | `api.ts` only loaded session token in Tauri (`isTauri()`); regular browser had `null` token | Added single-use 30s loopback **`POST /api/auth/bootstrap-issue` + `POST /api/auth/bootstrap-exchange`** delivered via `#bootstrap=<code>` **URL fragment** (immediately stripped) |
| **4. React had competing chat/mic/TTS/Files** | Legacy `App.tsx` mounted `PromptInput`, `MessageList`, `FilesView`, `AudioInputManager`, `AudioPlaybackManager` | Replaced with clean 5-section dashboard (**`OVERVIEW | AGENTS | TASKS | SYSTEM | SETTINGS`**), `-24%` smaller JS bundle (`446 → 339 kB`), zero `getUserMedia`/`AudioContext`/composer |
| **5. `PLAYBACK_ACK_TIMEOUT` (`7.95s`/`8.18s`)** | `tts.py:997` checked `if has_client:` instead of `if has_client and is_client_ingress_mode:` | Routes `BACKEND_MIC` speech directly through backend-native speaker output (zero React ACK dependency) |
| **6. Wikipedia → Google search** | `extract_explicit_source_site()` missed `"open <site> and search..."` & `"search <site> for..."`; `browser.search` defaulted silently to Google | Widened generic regex patterns in `url_normalizer.py` & updated `browser.search` in `capabilities/browser/tools.py` to preserve destination site context |
| **7. Ctrl+C traceback in `_tick_visuals`** | Unhandled `KeyboardInterrupt` inside Qt timer | Added clean `SIGINT` handler in `ui/launcher.py` & graceful catch in `FloatingDockWindow._tick_visuals()` |

## 2. Exact Startup Command

```powershell
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -StartOvms
```

## 3. Deliverables (`docs/audits/phase_v3c_1/`)

- [x] `01_DASHBOARD_SIMPLIFICATION.md`
- [x] `02_MICROPHONE_SIGNAL_ROOT_CAUSE.md`
- [x] `03_NATIVE_TTS_PLAYBACK_AND_VOICE_LIFECYCLE.md`
- [x] `04_DOCK_SUBMISSION_RESPONSIVENESS.csv`
- [x] `05_DASHBOARD_AUTHENTICATION_AND_SYNC.md`
- [x] `06_BROWSER_SITE_CONTEXT_AND_VERIFICATION.md`
- [x] `07_LIVE_ACCEPTANCE_AND_REGRESSION.md`
- [x] `08_OWNER_RETEST_GUIDE.md`
- [x] `09_FINAL_HANDOVER.md`
- [x] `screenshots/01_simplified_dashboard_overview.png`
- [x] `screenshots/02_dock_instant_sending_pill.png`

## 4. Open Owner Gates

- `SAM_VISUAL_ESCALATION_ENABLED=0`, cloud vision disabled.
- **`PHYSICAL_SAFETY_PENDING`** (12-check gate), **physical microphone/wake-word/audible Kokoro speaker verification**, and **live headed dashboard auth click-through** remain pending owner execution.
- **`V2-B` public website execution remains `BLOCKED`**.
