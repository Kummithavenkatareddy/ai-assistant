# Phase V3-C — 01. Unified Launcher and Runtime Lifecycle

**Status:** Implemented (`ui/launcher.py`, `scripts/launch_sam.ps1`, `scripts/launch_sam.bat`)  
**Git Base:** `a3600c8` (all changes uncommitted; zero commits, resets, stashes, or pushes)

## 1. Canonical Windows Launch Entrypoints

No competing model server, browser framework, or Electron shell was introduced. All launching routes through one canonical Python module wrapped by thin Windows scripts:

- **PowerShell:** `powershell -ExecutionPolicy Bypass -File scripts/launch_sam.ps1 [-StartOvms] [-CheckOnly] [-HostAddress 127.0.0.1] [-Port 8765] [-DashboardUrl http://127.0.0.1:5173]`
- **Batch / shortcut:** `scripts\launch_sam.bat`
- **Direct Python:** `python -m ui.launcher`

### Verified `--check-only` Readiness Output
```json
{
  "ovms": {
    "status": "not_running_optional",
    "role": "vision"
  },
  "backend_healthy": false,
  "base_url": "http://127.0.0.1:8765",
  "owned": []
}
```

## 2. Single-Instance Protection (`SingleInstanceLock`)

- Uses atomic file creation (`os.O_CREAT | os.O_EXCL`) at `%LOCALAPPDATA%\SAM\sam_launcher.lock` storing `{pid, started_at}`.
- Rejects duplicate SAM application instances (`exit code 2`).
- Checks PID liveness via `psutil.Process(pid)` and safely self-heals stale locks left behind by crashed processes.
- Verified in `tests/ui/test_v3c_launcher_tray_and_integration.py::test_single_instance_lock_blocks_duplicate_and_recovers_stale`.

## 3. Process Ownership Ledger (`LauncherProcessLedger`)

Persists diagnostic metadata at `%LOCALAPPDATA%\SAM\runtime_ledger.json`. Every dependency (`ovms`, `backend`) records `owned: bool` and `reused: bool`:

| Scenario | Behavior | Ownership |
|---|---|---|
| Existing compatible OVMS detected via `sam-model-runtime\scripts\status.ps1 -Json` | Reused in place | `owned=False`, `reused=True` (preserved on Quit) |
| Missing OVMS + `--start-ovms` passed | Starts via `sam-model-runtime\scripts\start-model.ps1` | `owned=True` (stopped via `stop-model.ps1` on Quit) |
| Missing OVMS without `--start-ovms` | Skips OVMS startup cleanly (`not_running_optional`) | None |
| Healthy backend already serving `/api/health` | Reused in place | `owned=False`, `reused=True` (preserved on Quit) |
| Backend not running | Spawns `main.py --host ... --port ...` with `SAM_AUTH_TOKEN` in **environment** (never CLI args) | `owned=True` (gracefully terminated on Quit) |

- **Never** kills processes blindly by executable name or port number.
- Unrelated Chrome instances and externally owned model runtimes are untouched.
- Auth token is NEVER passed via `--token` CLI arguments.

## 4. Controlled Shutdown Sequence (`_quit_sam` + `ledger.shutdown_owned`)

1. Immediately clears `PassiveAnnotationOverlay` (`clear_all("quit_sam")`).
2. Best-effort requests `/api/perception/stop` to revoke active observation consent.
3. Stops `DockBackendClient` WebSocket/HTTP threads and closes the PySide6 app cleanly.
4. Shuts down **only** `owned=True` subprocesses (backend terminated gracefully with timeout fallback; OVMS stopped via `stop-model.ps1 -Role <role>` only if started by this launcher).
5. Releases `SingleInstanceLock`.

Hiding the floating dock (`self.hide()`) or closing the React dashboard tab does **not** terminate SAM or cancel active tasks (`app.setQuitOnLastWindowClosed(False)`).

## 5. External Prerequisites & Lightweight Packaging

- No model weights are bundled into SAM and no automatic model downloads occur.
- External dependencies:
  - Python environment (`PySide6 6.11.2`, `httpx`, `websockets`, `psutil`, `mss`, `numpy`, `playwright`).
  - System Google Chrome (`C:\Program Files\Google\Chrome\Application\chrome.exe`).
  - Optional independent model runtime: `C:\Users\kvred\projects\sam-model-runtime` (OVMS Profile B, Qwen3-VL-4B-Instruct INT4 on Intel Arc GPU).
  - Existing React dashboard built via `npm run build` inside `frontend/`.
- Production defaults preserved: `SAM_VISUAL_ESCALATION_ENABLED=0`, `SAM_PERCEPTION_ALLOW_CLOUD_VISION=0`.
