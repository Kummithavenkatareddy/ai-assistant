# Phase 9R-C9 — Packaging & Native Build Validation Report (`07`)

---

## 1. PyInstaller Sidecar Spec & Build Scripts Updates

1. **`build_packaging/sam-backend.spec`:**
   - Removed deleted compatibility shim paths (`core.task_state_store`, `core.event_bus`, `core.events`, `core.user_event_stream`, `core.session.contracts`, `interaction.routing.types`, `execution.tools.builtins`, `execution.adapters.files`, `execution.adapters.safe_writer`, `execution.security.path_sanitizer`).
   - Added canonical modules covering `core.cancellation.*`, `execution.verification.*`, `memory.{episodic_memory,layered_memory_manager,memory_layers,memory_manager,models}`, `contracts.agents.*`, `contracts.decision_routing`, `contracts.task_graph`, `contracts.task_state`, `providers.llm.gemini_client`, and `workflows.base.*`.
   - Verified via `scratch/check_spec_imports.py`: **`CHECKED=251 MISSING=0`** (every static hidden import imports cleanly).
2. **`build_packaging/build_sidecar.py`:**
   - Fixed undefined `source_exe` `NameError` at line 63 by checking `dest_exe = dest_dir / "sam-backend.exe"` after `shutil.copytree(DIST_DIR, dest_dir)`.
3. **`tests/packaging/test_production_packaging.py`:**
   - **8 passed in 2.05s** (validates `SAM_DATA_DIR` isolation, `get_canonical_database_path()`, `get_canonical_log_dir()`, `SafeFileWriter` trash redirection, `ConfigManager`, and cross-restart persistence).
4. **Clean-Source Snapshot Boot Validation:**
   - `scratch/c9_verify_snapshot.py` copied `575` clean source/config files into `scratch/clean_snapshot_9rc9/` (excluding `models/resource_manager/`, `database/`, `.env`, `scratch/`) and booted `build_runtime(..., isolated=True)` cleanly: **`RC=0 STDOUT=SNAPSHOT_BOOT_OK 29`**.

---

## 2. Native Build Validation & Observed Toolchain Blockers

| Check | Status | Exact Observed Output / Blocker |
| :--- | :--- | :--- |
| Frontend `tsc && vite build` | **PASSED** | `1621 modules transformed` in `3.15s` -> `frontend/dist/` |
| `sam-backend.spec` import audit | **PASSED** | `CHECKED=251 MISSING=0` |
| `tests/packaging/test_production_packaging.py` | **PASSED** | `8 passed in 2.05s` |
| PyInstaller sidecar compilation (`sam-backend.exe`) | **NOT_RUN (BLOCKED)** | `PyInstaller` is NOT installed in `.\agent\Scripts\python.exe` (`where.exe pyinstaller` empty; unauthorized package installation prohibited) |
| Tauri Rust `cargo check` in `src-tauri/` | **BLOCKED (Exit 101)** | `tauri-build` build script failed with `resource path binaries\sam-backend doesn't exist` (per `src-tauri/tauri.conf.json:bundle.resources`), directly caused by the missing PyInstaller sidecar binary |
| Full Tauri NSIS bundle (`npx tauri build`) | **NOT_RUN (BLOCKED)** | Depends on PyInstaller sidecar binary at `src-tauri/binaries/sam-backend/` |
