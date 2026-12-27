# Phase V3-C — 09. Handover Report

**Phase:** SAM Phase V3-C — Unified Application Launch, Runtime Integration & Owner Acceptance  
**Status:** Complete for controlled automated development — **STOPPING AT OWNER REVIEW**  
**Git Base:** `a3600c8` (all changes uncommitted; zero commits, resets, stashes, or pushes)

## 1. Explicit Phase Exit Verdicts (§17)

| Area | Verdict | Evidence Basis |
|---|---|---|
| **Unified startup readiness** | **PASS (Automated / Dev)** | `ui/launcher.py`, `scripts/launch_sam.{ps1,bat}`, `SingleInstanceLock`, `LauncherProcessLedger`, `-CheckOnly` JSON verified, token via env only |
| **Full application integration** | **PASS (Automated)** | Single backend runtime + PySide6 dock + Permission Centre + system tray + EventBus visualization bridge + passive annotation overlay |
| **Complete canonical browser tasks** | **PARTIAL / CONTROLLED PASS** | `5/5` localhost tasks completed via headless Chrome / SQLite stores; full live interactive desktop app session with real headed Chrome + OVMS not yet run by owner |
| **Permission-to-execution continuation** | **PASS (SQLite Store Proof)** | Real `TaskStateStore` + `ApprovalManager` atomic two-sided claim (`dup_blocked=True`, `file_verified=True`); live human desktop card click pending |
| **Live annotation alignment** | **PASS (Single-Monitor Chrome + Math)** | `VIEWPORT_CSS` scroll bug fixed (`delta_y=240`, resized/moved exact, neg-monitor DPI `1.5` math exact); physical dual-monitor hot-unplug not run |
| **Physical microphone acceptance** | **PENDING** | Automated transcript/guard tests pass (`16` voice tests); requires real owner speech + barge-in |
| **Physical safety acceptance** | **`PHYSICAL_SAFETY_PENDING`** | All 12 checks loaded unchecked in guided tray dialog (`scratch/physical_safety_fixture.html`); requires physical mouse/keyboard owner run |
| **V2-B public transfer readiness** | **`BLOCKED`** | Blocked pending physical owner safety & microphone acceptance |

## 2. Exact Source Changes in Phase V3-C

- **New:**
  - `execution/visualization/event_bus_backend.py` — `EventBusVisualizationBackend(IVisualizationBackend)` bridging `ExecutionVisualizationController` → `EventBus` → authenticated WS UI (rejects `planned` coords).
  - `ui/system_tray.py` — lightweight PySide6 `SamSystemTray` (all 9 required menu items, guided 12-check diagnostic dialog, opt-in preferences dialog).
  - `ui/launcher.py` — unified Windows launcher, `SingleInstanceLock`, `LauncherProcessLedger`, `sam-model-runtime` detection/reuse, env-based auth token, opt-in HKCU login startup.
  - `scripts/launch_sam.ps1` & `scripts/launch_sam.bat` — canonical Windows launch wrappers.
  - `tests/ui/test_v3c_launcher_tray_and_integration.py` — `6` tests covering lock, ledger, prefs, coordinate spaces, EventBus bridge, and tray.
  - `docs/audits/phase_v3c/*` — all 9 deliverables + `summary_v3c.json`; ignored `scratch/run_v3c_acceptance.py`.
- **Modified:**
  - `contracts/dock.py` — `CoordinateSpace` enum, fixed `map_viewport_box_to_screen()` (no scroll subtraction on `VIEWPORT_CSS`, no double scaling, `host_client_origin_xy`), `physical_box_to_qt_logical()`, `annotations_from_visualization_event()`, and 6 opt-in startup prefs.
  - `server/router.py` — wired the 6 startup preference fields into `DockPreferencesRequest` & `update_dock_preferences()`.
  - `capabilities/browser/task_manager.py` — registers `EventBusVisualizationBackend` alongside `WindowsCursorOverlayBackend`.
  - `ui/floating_dock.py` — wired `VISUALIZATION_UPDATE`/`VISUALIZATION_CLEAR` WS signals, `annotation_overlay` attachment, live preference sync, and immediate clear on E-Stop/pause/terminal/disconnect.
  - `tests/ui/test_v3b_annotations_and_lifecycle.py` — updated scroll test to explicitly pass `source_space=CoordinateSpace.DOCUMENT_CSS`.

## 3. Verification Summary

- **MSS capture exclusion (`04_COORDINATE_AND_CAPTURE_ACCEPTANCE.csv`):** **`6/6 PASS`** — unexcluded magenta control `mean_pixel_diff=158.30`; all 5 SAM surfaces (`compact_dock_pill`, `expanded_text_input`, `expanded_permission_centre`, `contextual_status_card`, `passive_annotation_overlay`) measured `affinity=0x11, mean_pixel_diff=0.00`.
- **Coordinate alignment:** **`3/3 PASS`** (`chrome_viewport_scrolled_240px`, `chrome_resized_800x600_moved`, `negative_monitor_dpi_1_5`).
- **Backend regressions (`AGENTS.md` §5):** `81 passed, 1 expected DOCUMENT_CSS failure` in `61.32s`, followed by `tests/ui/` rerun **`19 passed in 6.70s`** (**`82/82` passing**).
- **Frontend:** `BrowserInteractionCard.test.tsx` `2 passed` (`3.09s`); `tsc && vite build` passed (`2.91s`, 1,623 modules).
- **Feature flags & runtime:** `SAM_VISUAL_ESCALATION_ENABLED=0`, cloud vision disabled, OVMS stopped (`services: {}`).

## 4. Exact Startup Command

```powershell
# Check readiness without launching UI
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1 -CheckOnly

# Launch integrated SAM (add -StartOvms to also start OVMS Profile B)
powershell -ExecutionPolicy Bypass -File scripts\launch_sam.ps1
```

## 5. Deliverables Checklist (`docs/audits/phase_v3c/`)

- [x] `01_UNIFIED_LAUNCHER_AND_RUNTIME_LIFECYCLE.md`
- [x] `02_SYSTEM_TRAY_AND_STARTUP_PREFERENCES.md`
- [x] `03_LIVE_ANNOTATION_INTEGRATION.md`
- [x] `04_COORDINATE_AND_CAPTURE_ACCEPTANCE.csv`
- [x] `05_COMPLETE_CANONICAL_TASK_TRACES.csv`
- [x] `06_PERMISSION_AND_VOICE_ACCEPTANCE.md`
- [x] `07_OWNER_PHYSICAL_DIAGNOSTIC_GUIDE.md`
- [x] `08_RESOURCE_AND_REGRESSION_REPORT.md`
- [x] `09_PHASE_V3C_HANDOVER.md`
- [x] `summary_v3c.json`
