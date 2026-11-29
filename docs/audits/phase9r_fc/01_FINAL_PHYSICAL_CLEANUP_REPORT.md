# Phase 9R-FC — Final Physical Repository Cleanup Report (`01`)

**Phase:** `9R-FC` (Duplicate Elimination, Obsolete File Removal & Final Directory Hygiene)  
**Branch / Base HEAD:** `agents-hardening` / `33e50d47c2adc95a9a0c6349118d19cc6cd5125f`  
**Audit Date:** `2026-11-29`

---

## 1. Starting Repository Condition & Rollback Boundary

- **Starting Baseline (`WP 0`):** Branch `agents-hardening`, tracked diff against `HEAD`: `469` files modified/deleted (`7,606+ / 81,326-`), staged index containing `507` `D` removals for `scratch/chrome_profile/` (physical profile preserved), `git diff --check` clean (`rc = 0`), full `9R-D` verification baseline at `1,880` passing backend tests (`2` hardware/live deselected), `61` passing frontend Vitest tests, Vite build clean.
- **Physical Inventory (`scratch/rfc_baseline_inventory.json`):** `1,003` scanned first-party source/doc/config files (`413` `py_prod_modules` including `5` protected `models/resource_manager/` non-test `.py` files = `408` active + `5`, `192` test files, `45` frontend `src/` files), `2` empty directories (`cache/`, `.agents/rules/`), `107` `__pycache__/` directories, stale Nov-6 `build/` (`18` files) and `dist/` (`10,680` files), `.sam_trash/` (`31` files), and `11` historical root Markdown reports.
- **Owner-Reported `core/agents/`:** Physically **already absent** (`Path('core/agents').exists() == False`).
- **Verified Rollback Checkpoint (`scratch/backup_9rfc/manifest_sha256.json`):** All `23` affected source, test, packaging, doc, and asset files were copied with SHA-256 checksums before any deletion, move, or edit (`BACKUP_9RFC_OK`).

---

## 2. Controlled Cleanup Batches Executed

| Batch | Scope & Actions Executed | Verification Immediately After Batch |
| :--- | :--- | :--- |
| **Batch 1 — Caches, Stale Builds & Empty Dirs** | Physically removed `.sam_trash/` (`31` Nov-6 synthetic test `.txt` files), stale Nov-6 `build/` (`18` files) and `dist/` (`10,680` files, zero `.env`/`.db`), empty `cache/` and `.agents/rules/` + `.agents/`, `.pytest_cache/`, and `106` `__pycache__/` directories | Physical directory audit (`0` non-target empty dirs remaining) |
| **Batch 2–4 — Dormant/Obsolete First-Party Source & Consumer Alignment** | Deleted `core/execution_failure.py` (`0` callers), `core/task_lifecycle.py` (`0` prod callers), `providers/tts/kokoro_tts.py` (`0` callers), `providers/tts/__init__.py` & `providers/tts/`; removed `"core.task_lifecycle"` from `build_packaging/sam-backend.spec`; migrated `tests/core/test_deterministic_routing.py` off retired `core.task_lifecycle` onto canonical `SystemEventType`/`ExecutionRoute` (keeping all `3` latency tests); added `core/execution_failure.py`, `core/task_lifecycle.py`, `providers/tts/kokoro_tts.py` to `RETIRED_LEGACY_FILES` in `tests/architecture/test_architecture_rules.py` | `check_spec_imports.py` (`CHECKED=250 MISSING=0`); `pytest` on `test_architecture_rules.py` & `test_deterministic_routing.py` (`23/23 PASSED`) |
| **Batch 5 — Unused Frontend Module** | Deleted orphaned `frontend/src/components/voice/VoiceStateLabel.tsx` (`0` imports/references anywhere in frontend/tests; superseded by `OperationalOrb.tsx`) | `npm test -- --run` (`11 files / 61 passed` in `5.79s`); `tsc && vite build` (`1621 modules` in `3.08s`) |
| **Batch 6 — Root Clutter, Script Fix & Doc Organization** | Deleted obsolete root `build.py` (`46` LOC, copied `.env` into `dist/`) and unreferenced root `app-icon.png` (`0` code/config refs); fixed `scripts/physical_phase3_validation.py:30` stale import (`session_manager` -> `turn_manager`); archived `11` historical root `.md` reports into `docs/audits/historical/` and updated `docs/architecture.md:8` | `import scripts.physical_phase3_validation` (`PHYS3_IMPORT_OK`); `SNAPSHOT_9RD_OK 29 VERIFIED`; `runtime_top_level_scc_count=0` |

---

## 3. Remaining External / Protected Conditions

1. **Protected `models/resource_manager/` Mirror:** Left untouched on disk (`5` Python modules + `policies/providers/requests/results/manager/interfaces` + `__init__`) per explicit restriction until `providers/resource_manager/` (`7` files) is committed into Git history.
2. **PyInstaller Native Sidecar Blocker:** `PyInstaller` remains absent from `.\agent\Scripts\python.exe` (installation prohibited), blocking `build_packaging/build_sidecar.py` and `src-tauri/` native compilation.
3. **Uncommitted Git Working Tree:** Changes remain intentionally unstaged (aside from authorized `git rm --cached -- scratch/chrome_profile/`) pending owner checkpoint authorization.
