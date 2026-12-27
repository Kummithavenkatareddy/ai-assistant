# Phase V4.4 — React Dashboard Live Connectivity

**Evidence Source:** `scratch/run_v4_4_gates2345_live.py` → `scratch/v4_4_e2e_results.json`, plus fresh `frontend` production build (`tsc && vite build`).

## 1. Test Topology

- Isolated live FastAPI backend on `http://127.0.0.1:8766` (real `AppRuntime`, isolated temp SQLite DB, real OVMS `http://127.0.0.1:8101/v1`).
- Built `frontend/dist` served statically on `http://127.0.0.1:5174` (`HTTP 200`).
- Simultaneous real WebSocket clients: `client_role=dashboard` and `client_role=dock`.

## 2. Measured Results

| Check | Result |
|-------|--------|
| `POST /api/auth/bootstrap-issue` | `HTTP 200` |
| `POST /api/auth/bootstrap-exchange` | `HTTP 200` |
| `GET /api/tasks` (exchanged token) | `HTTP 200` |
| `GET /api/agents` (exchanged token) | `HTTP 200` |
| `GET /api/system/telemetry` (exchanged token) | `HTTP 200` |
| `GET /api/settings` (exchanged token) | `HTTP 200` |
| `ws_manager.has_active_audio_clients()` (dashboard only) | **`False`** (correctly excludes dashboard) |
| `ws_manager.has_active_audio_clients()` (dashboard + dock) | **`True`** |
| Live Terminal task WS events received on dashboard | **`88` events** (matching dock's `88`) |
| Sample event types streamed live | `INITIAL_STATE`, `INPUT_ACCEPTED`, `INTERACTION_ROUTED`, `MAIN_AGENT_REQUEST_RECEIVED`, `MAIN_AGENT_CLASSIFICATION_STARTED`, `MAIN_AGENT_INTENT_CLASSIFIED`, `TASK_ADMITTED`, `EXECUTOR_STEP_RECEIVED`, `EXECUTOR_TOOL_SELECTED`, `EXECUTOR_TOOL_DISPATCHED`, `EXECUTOR_RESOURCE_WAITING`, `EXECUTOR_RESOURCE_ACQUIRED`, `CANONICAL_TASK_UPDATED`, `AGENT_STATE`, `USER_EVENT` |
| Close & reopen dashboard WebSocket reconnect | **`True`** |
| `frontend` production build (`tsc && vite build`) | **PASS (`2.67s`, `dist/assets/index-B-XWW8oa.js` 340.15 kB)** |

*Honest note:* Automated verification covered HTTP bootstrap exchange, REST views, live dual-WebSocket streaming, audio-client exclusion, reconnect, and TypeScript/Vite build. Full visual browser click-through from the system tray icon remains a quick owner check.
