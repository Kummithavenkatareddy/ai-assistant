# Live Desktop Acceptance — 01. Owner Startup Failure Root Cause

**Status:** All 4 root causes reproduced, diagnosed from source, and fixed  
**Git Base:** `a3600c8` (all changes uncommitted; zero commits, resets, stashes, or pushes)

## 1. Original Owner Failure (Sanitized)

```text
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -CheckOnly
-> ovms: { status: "not_running_optional", role: "vision" }, backend_healthy: false

powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -StartOvms
10:55:27.213 [MAIN] PID=16336
10:55:29.794 Authoritative AppRuntime built and wired
10:55:30.865 SAM Desktop Backend Server started successfully
10:55:30.882 SAM_LLM_MODE=CLOUD
10:55:30.901 VisionManager initialized — provider='gemini'
10:55:32.515 TTS_READY
10:55:40.285 OPENVINO_CACHE status=HIT device=NPU load_sec=7.73
10:55:40.286 STT_READY
10:55:41.967 AudioInputRuntime started in exclusive CLIENT_INGRESS mode
10:55:41.970 MIC_STATUS_CHANGED status=ON listening=True streaming=True
10:55:42.068 STARTUP FULLY_READY
...
[SAM LAUNCHER] Backend failed to start:
{'status': 'timeout', 'pid': 16336, 'base_url': 'http://127.0.0.1:8765'}
```

## 2. Four Distinct Root Causes Identified

| # | Symptom | Exact Source Root Cause | Fix Applied |
|---:|---|---|---|
| **1** | Backend hit `FULLY_READY` in ~14.86s, launcher reported `timeout` | `ui/launcher.py` polled **`GET /api/health`**, whereas `server/router.py:78` actually serves **`GET /health`**. Every poll got HTTP `404` and was silently collapsed to `False`. | `probe_backend_health()` now probes **`GET /health`**, validates JSON schema (`status=='ok'`, `version`, `execution_ready is True`), verifies auth via `GET /api/dock/state`, and explicitly classifies `connection_refused`, `http_401_403`, `http_404`, `http_5xx`, `invalid_payload`, `incompatible_backend`, `initializing`, `exited_early`, and `timeout`. |
| **2** | OVMS started `role=vision` & backend ran `SAM_LLM_MODE=CLOUD` | `ui/launcher.py` defaulted `--ovms-role` to **`"vision"`** instead of **`"unified"`**, and never passed Profile B local routing env vars to `main.py`. `config/settings.json` has `mode: "CLOUD"` as repository default. | Launcher now defaults `--ovms-role unified`, validates `GET http://127.0.0.1:8101/v1/models` contains `Qwen3-VL-4B-Instruct`, and applies explicit controlled-session env overrides (`build_backend_env()`) without rewriting `config/settings.json`. |
| **3** | `MIC_STATUS_CHANGED status=ON listening=True streaming=True` with zero real client mic | `services/audio/audio_input_runtime.py:59` initialized `self._listening_enabled = True`, and `start()` (`CLIENT_INGRESS` branch) unconditionally emitted `listening=True, streaming=True` before any frontend connected. Also PySide6 dock had no audio capture stream. | Fixed `AudioInputRuntime` to default `_listening_enabled = SAM_AUTO_START_MIC` (`False`), report honest `OFF` / `listening=False` / `streaming=False` / `frames_arriving=False` until authorized frames arrive, and launcher sets `SAM_AUDIO_MODE=BACKEND_MIC` + `SAM_AUTO_START_MIC=0` so the dock has real physical mic support without React/Tauri. |
| **4** | Legacy `VisionManager` & Tauri startup log lines | `core/vision_manager.py:65` defaulted `provider_name="gemini"` and logged that legacy name regardless of gateway routing. `main.py:118–121` logged `desktop_frontend=tauri` / `pyside_gui=removed`. | `VisionManager.__init__` now logs `effective_gateway_vision_provider` and `model_profile`. `main.py` now logs `desktop_clients=pyside_dock_or_react_tauri`. |

## 3. Corrected Live Startup Evidence (`summary_live_acceptance.json`)

```text
[SAM LAUNCHER] Starting OVMS role='unified' on port 8101 (model=Qwen3-VL-4B-Instruct)...
[OVMS] started_owned | role=unified | endpoint=http://127.0.0.1:8101/v1 | models=['Qwen3-VL-4B-Instruct'] | model_verified=True | latency_sec=7.65s
[CONFIG] model_profile=UNIFIED_MULTIMODAL | reasoning_endpoint=http://127.0.0.1:8101/v1 | reasoning_model=Qwen3-VL-4B-Instruct | vision_provider=local_1 | cloud_inference_allowed=False
[BACKEND] status=started_owned | ready_in=8.11s | probe=GET /health -> 200 ready
[DOCK_STATE] http_status=200 | mic_status='OFF' | mic_capturing=False | state='IDLE'
[AUDIO] Microphone owner started: "Microphone Array (Intel® Smart Sound Technology for Digital Microphones)"
[MIC_STATUS_CHANGED] status='MUTED', listening=False, streaming=True
[COMMAND] http_status=200 | accepted=True | req_ea1c5c15 -> provider=LOCAL_CONVERSATION model=local:Qwen3-VL-4B-Instruct latency_ms=3054.2
[DASHBOARD] url=http://127.0.0.1:63480 | http_status=200 | served_ok=True
[SHUTDOWN] dashboard=stopped_owned, backend=stopped_owned, ovms=stopped_owned_unified | ovms_services_after={} | ram_after=18433.9MB
```

Orphan check confirmed **no** leftover PID `16336` or stray `ovms` / `main.py` processes exist.
