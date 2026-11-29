# Phase 9R-C9 — Repository Integrity & Reproducibility Report (`02`)

**Phase:** `9R-C9` (Final Repository Consolidation, Compatibility Retirement, Frontend Organization, Reproducibility & Packaging)  
**Branch:** `agents-hardening`  
**Base HEAD:** `33e50d47c2adc95a9a0c6349118d19cc6cd5125f`  
**Git Staging Index (`git diff --cached --stat`):** Empty (`0` staged entries)

---

## 1. Checkpoint, Backup & Clean-Source Verification

1. **Wave `9R-C9.0` Reversible Backup Checkpoint:** `scratch/backup_9rc9/` backed up `1065` first-party files prior to any Phase `9R-C9` deletion/migration alongside `scratch/backup_9rc9/manifest_sha256.json`.
2. **Wave `9R-C9.0` Inventory Breakdown:** `CHANGED=344`, `DELETED=44`, `NEW_1P=354`, `IGNORED=291` recorded in `scratch/repo_inventory_9rc9.json`.
3. **Secret Hygiene Scan:** `SECRET_HITS=5` across the entire repository; **0** hits in production source code and all `5` hits confined strictly to synthetic test payloads (`tests/architecture/test_multi_level_decision_routing.py`, `tests/interaction/test_phase9r_c7_interaction_and_context.py`, `tests/memory/integration/test_memory_scenarios.py`, `tests/memory/policy/test_memory_policy.py`).
4. **Final Clean-Source Snapshot (`scratch/clean_snapshot_9rc9/`):** Built from the post-edit working tree (`FINAL_SNAPSHOT_COPIED=575`, excluding `models/resource_manager/`, `database/`, `.env`, `scratch/`, and compiled/vendor caches). Subprocess isolated boot check under `TESTING=1` succeeded cleanly:
   - Command: `scratch/c9_verify_snapshot.py`
   - Outcome: `RC=0 STDOUT=SNAPSHOT_BOOT_OK 29`
   - Verified absent inside clean snapshot: `models/resource_manager/`, `core/agent_pool.py`, `core/conversation_task_router.py`, `execution/adapters/`.

---

## 2. Preserved Uncommitted / Tracked Boundaries

- `scratch/chrome_profile/`: `507` tracked entries preserved (`git ls-files -- scratch/chrome_profile/` = `507`); untouched on disk.
- `providers/resource_manager/` & `models/resource_manager/`: `0` tracked entries (`git ls-files -- providers/resource_manager/` = `0`). `providers/resource_manager/` is verified in clean snapshot boot; `models/resource_manager/` remains untouched on disk until post-commit cleanup authorization.
- Untracked root debug WAV clutter (`debug_p019_exact_production_pcm.wav`, `debug_p020_exact_production_pcm.wav`) was removed; runtime debug capture remains gated behind `SAM_DEBUG_AUDIO_DUMP=1`.
- `.env` and `database/*.db`: untouched on disk and excluded from clean snapshots and test isolation (`TESTING=1`).

---

## 3. Recommended Post-Approval Git Staging Plan (Not Executed)

Per engineering governance constraints, no mutating Git command (`git add`, `commit`, `push`, `reset`, `stash`, `rm`) was executed. After Phase `9R-D` sign-off and explicit user authorization:

```powershell
# 1. Stage canonical source, tests, docs, packaging, and deletions
git add agents/ bootstrap/ capabilities/ config/ contracts/ core/ docs/ events/ execution/ frontend/ interaction/ memory/ orchestration/ persistence/ providers/ scripts/ security/ server/ services/ src-tauri/ tests/ workflows/ build_packaging/ AGENTS.md ARCHITECTURE.md README.md pytest.ini main.py

# 2. Clean tracked Chrome profile artifacts only if explicitly desired
# git rm -r --cached -- scratch/chrome_profile/

# 3. Verify staging index excludes runtime/local data before commit
git diff --cached --stat
```
