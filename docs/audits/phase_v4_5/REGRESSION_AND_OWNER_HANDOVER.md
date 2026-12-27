# Phase V4.5 — Regression Summary & Owner Handover

**Date:** 2026-12-28  
**Base Commit:** `a3600c8` (branch `automation/browser`; all changes remain uncommitted — zero commits, resets, stashes, or pushes)  
**Status:** **READY FOR OWNER UNMUTE & QUICK PHYSICAL RETEST**

## 1. Fresh Combined Impacted Regression (`scratch/pytest_v4_5.xml`)

Executed on the **exact final source revision** using `agent\Scripts\python.exe` (OpenVINO `2026.3.0`):

- **Result:** **`137 passed in 95.02s (0:01:35)`** — `0` failed, `0` skipped.
- **Files executed (15):**
  - `tests/ui/test_dock_audio_transport.py`
  - `tests/ui/test_floating_dock.py`
  - `tests/ui/test_audio_integration_hotfix.py`
  - `tests/ui/test_startup_connectivity_hotfix.py`
  - `tests/server/test_audio_ingress.py`
  - `tests/server/test_authoritative_endpoints.py`
  - `tests/services/test_frontend_audio_architecture.py`
  - `tests/services/test_phase10r_wake_remediation.py`
  - `tests/stt/test_openvino_stt.py`
  - `tests/planning/test_planner_reliability.py`
  - `tests/planning/test_pydantic_ai_planner.py`
  - `tests/capabilities/test_phase_v4_acceptance.py`
  - `tests/capabilities/test_v4_2_closure.py`
  - `tests/capabilities/test_v4_3_closure.py`
  - `tests/architecture/test_architecture_rules.py`
- **Frontend production build:** `cd frontend; npm run build` (`tsc && vite build`) — **PASS (`4.38s`, `dist/assets/index-B2JWxpp7.js` 340.58 kB)**.

*(Historical `1,944 passed` baseline in `scratch/pytest_9f_final.xml` was not re-run per `AGENTS.md` §5.)*

## 2. Modified Production Files (Uncommitted on `a3600c8`)

- `ui/dock_audio.py` — Read-only `probe_windows_app_audio_session()`, loud `[DOCK_PLAYBACK_MUTED_SESSION]` / `[DOCK_PLAYBACK_MUTED_ENDPOINT]` warnings, full `[DOCK_PLAYBACK_COMPLETED]` telemetry, and `select_input_by_name()` / `select_output_by_name()` stable Qt hex ID selectors.
- `ui/floating_dock.py` — Separated 3 explicit microphone menu actions: `Enable Hands-Free Wake Standby (Hey SAM)`, `Activate Manual Command Listening`, and `Mute Microphone`.
- `interaction/voice/tts.py` — Fixed hardcoded `channels=2` telemetry in `_capture_p019_pcm()` to reflect actual Kokoro `1`-channel mono `float32` shape.
- `server/app.py` — Stopped calling `ws_manager.disconnect(websocket)` inside `finally:` when `ws_manager.connect()` returned `False` (prevented unauthorized WS probes from cancelling the dock's active `StreamingSTT` turn).
- `server/ws.py` — Guarded `disconnect()` with `was_active` and `client_role == "dashboard"` so dashboard disconnects never touch dock audio.
- `server/auth.py` — Added sanitized `route=` and `reason={missing_token|token_mismatch}` to auth warnings (never logs token).
- `frontend/src/services/api.ts`, `frontend/src/services/websocketService.ts`, `frontend/src/hooks/useTaskActivity.ts` — Eliminated the `1,111`-warning auth storm by clearing invalid `sessionStorage` tokens on `401`/`4001`, blocking polling/WS connects without a valid token, and gating task polling on `connected` (`2500 ms`).
- `providers/stt/faster_whisper.py` & `providers/stt/openvino_whisper.py` — Moved short conversational greetings (`hello`, `hi`, `hey`, `bye`, `goodbye`, `see you`) to a context-gated check (`no_speech_prob > 0.40 or audio_dur < 0.6`), keeping subtitle/YouTube artifacts unconditionally filtered.
- `orchestration/recovery/durable_recovery.py` — Preserved durable `output_data` / `result_data` and re-hydrated `ProjectContextCache` for recovered verified `files.discover_project` steps.
- `agents/planner_agent.py` & `capabilities/terminal/tools.py` — Stripped/rejected fabricated placeholder `repo_path` values (`path/to/...`, `<...>`, `your_project`, `example`).

## 3. Critical Action Required from Owner BEFORE Retesting

**Unmute Python in Windows Volume Mixer** (SAM intentionally did not modify OS audio settings):

1. Open **Windows Settings → System → Sound → Volume mixer** (or right-click speaker icon → **Open volume mixer**).
2. Find **Python** (`C:\Users\kvred\AppData\Local\Python\pythoncore-3.14-64\python.exe`).
3. It was measured at **`Muted = True`, `Volume = 0%`** while `Speaker (Realtek(R) Audio)` master volume is `100%`.
4. **Unmute Python** and set its slider to **`100%`**.

## 4. Shortest Owner Retest Procedure

```powershell
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -StartOvms
```

1. Confirm you **hear the startup greeting** from `Speaker (Realtek(R) Audio)`.
2. Right-click the dock → **Enable Hands-Free Wake Standby (Hey SAM)** → say **"Hey SAM"** and then **"Open WhatsApp"** (confirm wake detection + spoken `"WhatsApp is open."`).
3. Click **Mute** → confirm capture stops while spoken notifications remain audible.
4. Close any old stale browser dashboard tabs, then open **Dashboard** from the tray icon → verify Overview/Agents/Tasks/System/Settings connect cleanly without invalid-token warnings.

## 5. Preserved Governance & Safety Posture

- `PHYSICAL_SAFETY_PENDING`
- `V2-B BLOCKED`
- `SAM_VISUAL_ESCALATION_ENABLED=0`
- Cloud vision disabled
- OpenVINO `2026.3.0` persistent Whisper NPU cache (`4.25 GB`) untouched
- All owned processes stopped cleanly; zero listeners left on `8101`/`8765`.
