# Live Desktop Acceptance — 02. Launcher Readiness and Process Lifecycle

## 1. Readiness Handshake Phases (`ui/launcher.py:probe_backend_health`)

| Phase | Trigger | Action |
|---|---|---|
| `connection_refused` | Port not listening yet | Continue bounded polling |
| `probe_timeout` | Single probe timed out | Continue bounded polling |
| `http_401_403` | Auth rejected on `/health` or `/api/dock/state` | Fail fast (actionable auth error) |
| `http_404` | Wrong endpoint / incompatible service on port | Fail fast (port conflict) |
| `http_5xx` | Backend error during probe | Continue until deadline, surface error |
| `invalid_payload` | Non-JSON response on `/health` | Fail fast or report incompatible |
| `incompatible_backend` | Missing `status=='ok'`, `execution_ready`, or `version` | Fail fast (never reuse foreign app!) |
| `initializing` | HTTP live, `execution_ready=False` | Wait (bounded `240s` covers cold Whisper NPU compile) |
| `ready` | `execution_ready=True` AND authenticated `/api/dock/state` returns `200` | Proceed to dock & tray |

## 2. Live Timing Breakdown (Measured)

| Stage | Measured Latency |
|---|---:|
| OVMS `unified` Profile B startup + `/v1/models` verification | **`7.65 s`** |
| Backend launch (`main.py`) → `/health` ready + auth verified | **`8.11 s`** |
| Reasoning inference (`Qwen3-VL-4B-Instruct`, `LOCAL_OK`) | **`981.7 ms`** |
| Vision inference (`Qwen3-VL-4B-Instruct`, PNG `"SAM TEST OK"`) | **`2,118.7 ms`** |
| Real `POST /api/commands` (`"hello sam"`, local fast-path) | **`3,054.2 ms`** |

## 3. On-Demand Dashboard Serving (`ensure_dashboard_available`)

- Checks `preferred_url` (`http://127.0.0.1:5173`) first.
- When the Vite dev server is not running, automatically serves built `frontend/dist` via an owned stdlib `http.server` bound to `127.0.0.1:0` (verified live: `http://127.0.0.1:63480` → `HTTP 200`, `served_ok=True`).
- Stops cleanly inside `LauncherProcessLedger.shutdown_owned()` (`dashboard=stopped_owned`).

## 4. Process Ownership & Clean Shutdown Proof

- `SingleInstanceLock` prevents duplicate launcher invocations and recovers stale locks.
- `LauncherProcessLedger` tracks `owned: bool` and `reused: bool` separately for `ovms`, `backend`, and `dashboard`.
- Verified live shutdown:
  - `dashboard`: `stopped_owned`
  - `backend`: `stopped_owned` (PID `32368`)
  - `ovms`: `stopped_owned_unified`
  - `ovms_after_shutdown_services`: `{}`
  - RAM recovered: `15,222.6 MB` before → `8,519.9 MB` peak free under full load → **`18,433.9 MB` free after shutdown**
- Post-run `Win32_Process` + `Get-NetTCPConnection` check confirmed zero orphaned `ovms` / `main.py` / `ui.launcher` processes and ports `8765`, `8101` free.
