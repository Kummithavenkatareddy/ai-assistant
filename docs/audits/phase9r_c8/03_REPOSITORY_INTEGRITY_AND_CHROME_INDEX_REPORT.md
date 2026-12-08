# Repository Integrity, Browser Profile Index & Cleanup Proposal (`9R-C8`)

**Phase:** `9R-C8`
**Branch:** `agents-hardening`
**Base HEAD:** `33e50d47c2adc95a9a0c6349118d19cc6cd5125f`

---

## 1. Repository State & Workspace Boundaries Verified

All `AGENTS.md` repository hygiene invariants were strictly respected throughout Phase `9R-C8`:

- **No Git Mutations Performed:** Zero `git add`, `git commit`, `git push`, `git reset`, `git stash`, or `git rm` commands were executed.
- **Working Tree Diagnostics (Post-Edit Observed):**
  - `git diff --shortstat`: `388 files changed, 7373 insertions(+), 73899 deletions(-)`
  - `git diff --cached --shortstat`: empty (zero staged changes)
  - `git diff --check`: 3 trailing blank-line notices across legacy test files (`tests/hardening/test_oct13_defect_regressions.py`, `tests/hardening/test_pending_interaction_routing.py`, `tests/workflows/test_orchestration_reliability.py`)
  - `git status --short` line count: `496` entries (modified tracked shims/callers, new canonical `capabilities/*`, `bootstrap/capabilities.py`, `contracts/capability.py`, `tests/capabilities/*`, `tests/events/test_phase9r_c8_followups.py`, and pre-existing untracked directories/deliverables)
- **Backup Snapshot:** `255` pre-C8 target files backed up to `scratch/backup_9rc8/` with `scratch/backup_9rc8/manifest_sha256.json`.
- **Preserved Runtime Assets:** Local SQLite DBs (`database/*.db`), `.env`, `models/` weights, and browser profile data remain untouched on disk; offline probes reported `PROD_DB_TOUCHES=0`, `LIVE_LLM_CALLS=0`, `EXTERNAL_APP_LAUNCHES=0`.

---

## 2. `scratch/chrome_profile/` Historical Index Reconciliation

- **Index Count (`git ls-files -- scratch/chrome_profile/`):** `507`
- **HEAD Commit Count (`git ls-tree -r --name-only HEAD scratch/chrome_profile/`):** `507`
- **Status Divergence:** `0` modified/deleted in `git status`

`scratch/chrome_profile/` was committed historically at `HEAD` (`507` files). In keeping with the strict no-index-mutation rule for Phase `9R-C8`, those `507` index entries were **left untouched**. When ready for commit cleanup (recommended prior to or during `9R-C9`), remove only index tracking while preserving working-directory browser profile files:

```powershell
# Proposal only — DO NOT run without explicit authorization
git rm -r --cached scratch/chrome_profile/
```

---

## 3. `providers/resource_manager/` vs `models/resource_manager/` Reconciliation

- **Tracked Files in `git ls-files`:**
  - `providers/resource_manager/`: `0` (untracked canonical home)
  - `models/resource_manager/`: `0` (untracked physical mirror kept intact)
- **Physical Mirror File Parity (7 `.py` files):**
  `__init__.py`, `interfaces.py`, `manager.py`, `policies.py`, `providers.py`, `requests.py`, `results.py`
  All 7 files share **100% semantic equivalence** (`SEMANTIC_PARITY: True` for all 7 modules when normalizing CRLF/LF and `models.resource_manager` -> `providers.resource_manager` internal package imports). `models/resource_manager/` remains intact pending Git commit of `providers/resource_manager/` in a later authorized commit wave.

---

## 4. Recommended Selective Staging & Untracking Plan (For User Review Only)

No index commands have been executed. When ready to commit Phases `9R-C4`–`9R-C8`:

1. Stage canonical packages, contracts, bootstrap, tests, packaging, and updated shims selectively (excluding `scratch/`, `database/`, `.env`, `agent/`, and `models/`).
2. Explicitly verify `git diff --cached --stat` before committing so no temporary test DBs, caches, or local secrets are staged.
3. Defer deletion of compatibility shims (`execution/adapters/*`, `execution/drivers/*`, `execution/verification/*`, `execution/tools/builtins.py`, `workflows/{browser,spotify,whatsapp}/workflow.py`, `core/capability_registry.py`, `core/workflow_state_machine.py`, `orchestration/planning/browser_planner.py`) to Phase `9R-C9`.
