# Phase 9R-D — Repository Integrity & Checkpoint Report (`02`)

---

## 1. Read-Only Git State & Workspace Diagnostics

Observed at completion of all Phase `9R-D` source edits and test runs (zero mutating Git commands executed):

- **Branch & Base HEAD:** `agents-hardening` at `33e50d47c2adc95a9a0c6349118d19cc6cd5125f`
- **`git status --short` Line Count:** **`629`** (`' M': 261`, `' D': 208`, `'??': 160`, encompassing canonical source consolidation from `9R-C0..C9`, Phase `9R-D` fixes/reports, and `scratch/`).
- **`git diff --cached --stat`:** Empty (`0` staged entries).
- **`git diff --stat` (tracked paths):** `469 files changed, 7606 insertions(+), 81326 deletions(-)`.
- **`git diff --check`:** `rc = 2` (`7` lines total: intentional Markdown `<br>` double-space in `ARCHITECTURE.md:6` and `docs/architecture.md:3`, plus trailing blank line at EOF in `tests/hardening/test_oct13_defect_regressions.py:339`, `tests/hardening/test_pending_interaction_routing.py:287`, and `tests/workflows/test_orchestration_reliability.py:214`). Zero whitespace issues in any edited Python production file.
- **Tracked Chrome Profile Entries (`git ls-files -- scratch/chrome_profile/`):** **`507`** preserved untouched on disk.
- **`providers/resource_manager/` Tracking (`git ls-files -- providers/resource_manager/`):** **`0`** (canonical source live on disk across `7` `.py` modules; zero production imports of legacy `models.resource_manager`, verified by `test_architecture_rules.py`).

---

## 2. Phase `9R-C9` -> `9R-D` Reconciled Baseline Evidence

- `scratch/rd_reconcile.py` (`scratch/rd_reconcile.json`): verified all `162` rows of `04_COMPATIBILITY_RETIREMENT_REGISTER.csv` (`152` Class `A`, `2` Class `C`, `8` Class `D`; `154 RETIRED`, `8 RETAINED_CANONICAL_OR_DRIVER`) and confirmed all deleted extra legacy files remain absent.
- Verified `10` unique `MigrationSpec` IDs across `persistence/migrations/v001..v003` (`001`–`010`), noting that `MEMORY_MANAGER_MIGRATIONS` and `LAYERED_MEMORY_MIGRATIONS` share `_MIGRATION_CONFLICT_RES` (`007_memory_legacy_episodic_migration`).
- Reconciled all `11` tests of retired `tests/core/test_agent_pool_architecture.py` and `24` tests of retired `tests/architecture/test_conversation_task_router.py` into `10_HISTORICAL_TEST_COVERAGE_RECONCILIATION.csv`.

---

## 3. Reviewed Selective Git Staging Checklist (For Future Explicit User Authorization)

Never run `git add -A`. Exclude `scratch/`, `database/`, `.env*`, `models/`, `agent/`, `node_modules/`, `dist/`, `build/`, and `src-tauri/target/`. Stage only canonical source, tests, docs, and packaging assets:

```powershell
git add agents/ bootstrap/ capabilities/ config/ contracts/ core/ docs/ events/ execution/ frontend/src/ frontend/package.json frontend/package-lock.json frontend/tsconfig.json frontend/vite.config.ts frontend/index.html interaction/ logs/ memory/ orchestration/ persistence/ pipelines/ providers/resource_manager/ providers/ scripts/ security/ server/ services/ src-tauri/src/ src-tauri/Cargo.toml src-tauri/tauri.conf.json src-tauri/capabilities/ tests/ tools/ workflows/ build_packaging/ AGENTS.md ARCHITECTURE.md README.md pytest.ini main.py pyproject.toml requirements.txt .gitignore
```

Remove historical `scratch/chrome_profile/` (`507` tracked entries) and unreferenced `models/resource_manager/` physical mirror only after explicit user confirmation (`git rm -r --cached -- scratch/chrome_profile/`).
