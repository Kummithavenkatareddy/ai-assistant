# Native Windows Development Readiness & Packaging Boundary Report (WP10 / GAP-06)

**Addresses:** Original Phase 9A `GAP-06` (`cargo check` / `tauri dev` blocked on missing bundled sidecar resource `binaries/sam-backend`).  
**Primary Files:**
- [tauri.conf.json](file:///c:/Users/kvred/projects/ai-assistant/src-tauri/tauri.conf.json) (unchanged production sidecar enforcement)
- [tauri.dev.conf.json](file:///c:/Users/kvred/projects/ai-assistant/src-tauri/tauri.dev.conf.json) (new source-mode dev overlay)
- [backend.rs](file:///c:/Users/kvred/projects/ai-assistant/src-tauri/src/backend.rs)
- [dialog.rs](file:///c:/Users/kvred/projects/ai-assistant/src-tauri/src/commands/dialog.rs)
- [package.json](file:///c:/Users/kvred/projects/ai-assistant/frontend/package.json) (`tauri:dev` script)
- [test_phase9f_runtime_stabilization.py](file:///c:/Users/kvred/projects/ai-assistant/tests/orchestration/test_phase9f_runtime_stabilization.py) (`test_wp10_source_mode_tauri_dev_config_and_readiness_contract`)

---

## 1. Environment Audit (`WP10`)

| Tool / Component | Status Observed | Exact Version / Path / Notes |
| --- | --- | --- |
| Python virtualenv | Installed | `Python 3.14.3` (`.\agent\Scripts\python.exe`), `pytest 9.1.1`, `fastapi 0.138.0` |
| Node / npm | Installed | `Node v24.14.0`, `npm 11.9.0` |
| Rust / Cargo | Installed | `rustc 1.99.1`, `cargo 1.99.1` |
| Tauri CLI | Configured | `@tauri-apps/cli ^2.12.4` in `frontend/package.json` |
| PyInstaller | **NOT INSTALLED (`BLOCKED`)** | Not installed in `agent\` (unauthorized package installation intentionally avoided per Phase 9F governance) |

---

## 2. Source-Mode Dev Overlay Architecture Without Weakening Release Safety

1. **Separated Dev Overlay (`src-tauri/tauri.dev.conf.json`):**
   - Sets `"bundle": { "resources": null }` so `tauri-build` does NOT abort source-mode `cargo check` / `tauri dev` for an unbuilt PyInstaller `binaries/sam-backend` directory.
   - Added `"tauri:dev": "tauri dev --config ../src-tauri/tauri.dev.conf.json"` to `frontend/package.json`.
   - **`src-tauri/tauri.conf.json` was NOT weakened:** production builds without the dev overlay still strictly require `"binaries/sam-backend"`.
2. **Debug vs Release Backend Launch & Single-Owner Guard (`src-tauri/src/backend.rs`):**
   - Debug builds resolve `agent\Scripts\python.exe` (or `python3`/`python`) via `resolve_dev_python()` and spawn the source FastAPI backend (`server.app`) when internal backend spawn is enabled.
   - Release builds strictly refuse missing sidecar executables instead of silently falling back to a dev Python interpreter.
   - Honors `SAM_DISABLE_INTERNAL_BACKEND=1` single-owner backend guard so externally managed backend servers never collide with Tauri sidecar spawning.
3. **True `/health` Readiness Polling (`backend.rs` & `dialog.rs`):**
   - Replaced naive "child PID exists" readiness check with real `TcpStream` HTTP `GET /health` check inside `BackendManager::is_ready()`, and wired Tauri command `get_backend_status` in `src-tauri/src/commands/dialog.rs` directly to `backend.is_ready()`.

---

## 3. Verified Commands & Exact Scope Status

1. **Source-mode Dev Overlay Compilation (`task-9970`):**
   - Command: `$env:TAURI_CONFIG='{"bundle":{"resources":null}}'; cargo check --manifest-path src-tauri/Cargo.toml --offline`
   - Outcome: **`Finished dev profile [unoptimized + debuginfo] target(s) in 11.32s` (`DEV_CARGO_RC=0`)**
2. **Release Refusal Verification (`task-9970`):**
   - Command: `Remove-Item Env:TAURI_CONFIG; cargo check --manifest-path src-tauri/Cargo.toml --offline`
   - Outcome: **`PROD_CARGO_RC=101`** (`resource path binaries\sam-backend doesn't exist`), proving release builds fail closed when bundled sidecar artifacts are absent.
3. **Automated Source/Config Contract Verification:**
   - `tests/orchestration/test_phase9f_runtime_stabilization.py::test_wp10_source_mode_tauri_dev_config_and_readiness_contract`: **`PASSED`**.
4. **Native Packaged Sidecar Binary / NSIS Installer Build (`build_packaging/build_sidecar.py`, `tauri build`):**
   - Status: **`BLOCKED`** — `pyinstaller` is not installed in `agent\`, and unauthorized installation is explicitly prohibited in Phase 9F. No live Windows Tauri window smoke run (`tauri:dev` GUI process) was launched during offline testing.
