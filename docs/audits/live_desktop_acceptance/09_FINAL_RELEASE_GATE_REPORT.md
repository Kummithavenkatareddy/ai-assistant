# Live Desktop Acceptance — 09. Final Release-Gate Report

## **VERDICT: `READY FOR PHYSICAL RETEST`**

All four defects exposed by the owner's first real launch (`scripts\launch_sam.ps1 -StartOvms`) have been reproduced from source, fixed, verified live against real OVMS Profile B (`unified` `Qwen3-VL-4B-Instruct` on Intel Arc GPU) and real `main.py` backend (`BACKEND_MIC`, `SAM_AUTO_START_MIC=0`), and cleanly shut down with zero orphaned processes.

## 1. Acceptance Checklist (§16)

| Requirement | Status | Evidence |
|---|---|---|
| `launch_sam.ps1 -StartOvms` starts unified OVMS Profile B | **PASS (Live)** | `role=unified`, `models=['Qwen3-VL-4B-Instruct']`, `model_verified=True`, `7.65s` |
| Backend readiness probe succeeds | **PASS (Live)** | Fixed `/api/health` 404 → `GET /health` + auth `GET /api/dock/state`, ready in **`8.11s`** |
| Exactly one `AppRuntime` | **PASS (Live)** | Single `main.py` PID `32368`; `SingleInstanceLock` blocks duplicates |
| Local reasoning & visual inference use `http://127.0.0.1:8101/v1` | **PASS (Live)** | Reasoning `981.7 ms`, Vision `2,118.7 ms`, `POST /api/commands` `LOCAL_CONVERSATION` `3,054.2 ms` |
| Zero unintended cloud requests | **PASS (Live)** | `cloud_inference_allowed=False`, zero Gemini/OpenRouter calls |
| Honest privacy-safe microphone defaults | **PASS (Live)** | `dock_state.mic_status='OFF'`, `mic_capturing=False`, `BACKEND_MIC` starts `MUTED`, `listening=False` |
| Dock supports voice without React/Tauri open | **PASS (Hardware Init)** | Launcher sets `SAM_AUDIO_MODE=BACKEND_MIC`; Intel SST mic array acquired cleanly (physical speech pending owner) |
| Dashboard opens on demand (no dead `:5173`) | **PASS (Live)** | Served `frontend/dist` HTTP `200` on owned ephemeral loopback port `63480` |
| Owned-process shutdown succeeds | **PASS (Live)** | `dashboard=stopped_owned`, `backend=stopped_owned`, `ovms=stopped_owned_unified`, `ovms_services_after={}`, `18,433.9 MB` free RAM |
| No unresolved regressions | **PASS** | **`86 passed in 70.95s`** (single clean run) + React `2 passed` + Vite build `5.68s` |
| Physical safety 12-check gate | **`PHYSICAL_SAFETY_PENDING`** | Ready for owner execution via tray → **Run Safety Diagnostics** |
| Physical microphone acceptance | **PENDING** | Ready for owner execution (no fake waveform, honest defaults) |
| **`V2-B` public website execution** | **`BLOCKED`** | Remains blocked until owner completes physical safety & mic retest |

## 2. Modified Files in This Hotfix

- `ui/launcher.py` — `/health` + explicit failure classification + auth check + `role=unified` + Profile B env overrides + OVMS `/v1/models` check + `BACKEND_MIC` / `SAM_AUTO_START_MIC=0` + on-demand `frontend/dist` HTTP server.
- `scripts/launch_sam.ps1` — defaults `-OvmsRole unified`, `-Profile B`, `-AudioMode backend`, `-WaitReadySec 240`.
- `services/audio/audio_input_runtime.py` — added `import os`, `_listening_enabled = SAM_AUTO_START_MIC`, honest `CLIENT_INGRESS` startup (`OFF`/`False`/`False`), `_last_frame_at` & `frames_arriving` tracking.
- `services/assistant_manager.py` — honors explicit `SAM_AUDIO_MODE` at subsystem initialization.
- `core/vision_manager.py` — logs `effective_gateway_vision_provider` and `model_profile`.
- `main.py` — updated startup banner from outdated `desktop_frontend=tauri / pyside_gui=removed` to `desktop_clients=pyside_dock_or_react_tauri`.
- `ui/floating_dock.py` — accepts `on_open_dashboard` callback for live fallback dashboard serving.
- `tests/ui/test_launcher_readiness_hotfix.py` — 4 new targeted tests.

## 3. Exact Owner Retest Command

```powershell
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -StartOvms
```

All owned services and OVMS are left **cleanly stopped** and ready for the owner's launch.

## 4. Feature Flags & Git State

- `SAM_VISUAL_ESCALATION_ENABLED=0`
- Cloud vision disabled (`SAM_PERCEPTION_ALLOW_CLOUD_VISION=0`)
- Base commit: `a3600c8` (all changes preserved uncommitted; zero commits, resets, stashes, or pushes)
