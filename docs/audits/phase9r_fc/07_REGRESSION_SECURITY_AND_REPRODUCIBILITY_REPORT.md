# Phase 9R-FC — Regression, Security & Reproducibility Report (`07`)

---

## 1. Backend Offline Regression (`scratch/pytest_9rfc_final.xml`)

Executed **after all final Phase `9R-FC` cleanup deletions, moves, and test/spec alignments**:

```powershell
$env:TESTING='1'
.\agent\Scripts\python.exe -m pytest tests/ `
  -m "not hardware and not live_app and not live_llm and not benchmark" `
  --junitxml=scratch/pytest_9rfc_final.xml `
  --durations=30 `
  -q --tb=short
```

| Metric | Observed Post-Cleanup Result | Notes |
| :--- | :---: | :--- |
| Collected Tests | **`1,881`** | Delta of `-1` vs `9R-D` (`1,882`): retired 4 obsolete `core.task_lifecycle` assertions and added 3 canonical `SystemEventType`/`ExecutionRoute` tests in `tests/core/test_deterministic_routing.py` |
| Executed Offline Tests | **`1,879`** | **`100%` pass rate (`0` failed, `0` errors, `0` skipped)** |
| Deselected (`hardware`/`live_app`/`live_llm`/`benchmark`) | **`2`** | Hardware/live tests guarded by `TESTING=1` |
| Elapsed Time | **`1115.19s`** (`0:18:35`) | `152.87s` faster than `9R-D` |
| Warnings | `26` (all third-party `laya/agent.py:1668`) | Zero SAM deprecation/runtime warnings |
| Side-Effect Check | `PROD_DB_ENV_MUTATIONS=0`, `ROOT_WAVS=[]` | Zero writes to `.env`, `database/*`, or root WAVs |

---

## 2. Frontend Regression & Production Build

Executed after deleting orphaned `frontend/src/components/voice/VoiceStateLabel.tsx`:

- `cd frontend; npm test -- --run`: **`11` test files passed (`11`), `61` tests passed (`61`)** in `5.79s`.
- `cd frontend; npm run build` (`tsc && vite build`): **PASSED**, `1,621 modules transformed`, built in `3.08s`.

---

## 3. Security, Architecture & Packaging Integrity

- **Architecture & Anti-Resurrection Rules (`tests/architecture/test_architecture_rules.py`):** **`17/17` passed** (including `core/execution_failure.py`, `core/task_lifecycle.py`, and `providers/tts/kokoro_tts.py` added to `RETIRED_LEGACY_FILES`; `0` `BaseTool.execute` overrides; `0` `models.resource_manager` references in active code/tests).
- **AST Dependency Edges (`scratch/rd_ast_edges.py`):** `403` scanned active production Python modules, `1,318` edges (`696` `module_runtime`, `184` `package_init`, `465` `dynamic`, `5` `TYPE_CHECKING`), **`runtime_top_level_scc_count = 0`** (`6` union SCCs, `max_scc = 45`).
- **Packaging Hidden Imports (`scratch/check_spec_imports.py`):** **`CHECKED=250 MISSING=0`** after removing deleted `"core.task_lifecycle"`.
- **Clean-Source Snapshot Validation (`scratch/rd_verify_snapshot.py`):** **`FINAL_SNAPSHOT_COPIED=570 RC=0 STDOUT=SNAPSHOT_9RD_OK 29 VERIFIED`** (verifies isolated boot, `29` builtin tools registered, execution via `ToolCallingLayer`, verification via `TerminalVerifier`, and clean `shutdown()` without `database/`, `.env`, `scratch/`, or `models/resource_manager/`).
- **Pre-existing Blocker Note:** `PyInstaller` remains uninstalled in `.\agent\Scripts\python.exe`, blocking native sidecar executable creation (`src-tauri/binaries/sam-backend`) until release toolchain installation; committed reproducibility still awaits explicit user Git staging/commit authorization.
