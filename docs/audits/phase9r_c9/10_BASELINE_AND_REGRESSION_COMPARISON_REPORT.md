# Phase 9R-C9 — Baseline & Regression Comparison Report (`10`)

---

## 1. Pre-C9 vs Post-C9 Offline Guarded `pytest` Comparison

**Command Executed (identical guard & flags):**
```powershell
$env:TESTING="1"
.\agent\Scripts\python.exe -m pytest tests/ --collect-only -q
.\agent\Scripts\python.exe -m pytest tests/ -m "not hardware and not live_app and not live_llm and not benchmark" -q --tb=short --durations=30
```

| Metric | Pre-C9 Baseline (`scratch/pytest_9rc9_baseline.xml`) | Post-C9 Final (`scratch/pytest_9rc9_full.xml`) | Delta |
| :--- | :---: | :---: | :---: |
| Collected Tests | `1899` | `1878` | `-21` |
| Executed Offline Tests | `1897` | `1876` | `-21` |
| Deselected (`hardware`/`live_app`/`live_llm`/`benchmark`) | `2` | `2` | `0` |
| **Passed** | **`1897`** | **`1876`** | `-21` (100% pass rate preserved) |
| Failed | `0` | `0` | `0` |
| Errors | `0` | `0` | `0` |
| Skipped | `0` | `0` | `0` |
| Warnings (`laya/agent.py:1668`) | `20` | `25` | `+5` (from `laya` model loads inside canonical routing tests) |
| Total Elapsed Time | `1078.31s` (`1077.519s` XML) | `1044.14s` (`1043.974s` XML) | `-34.17s` faster |

---

## 2. Accounting for the `-21` Collected Test Delta

1. **Retired Pure-Legacy Unit Suites (`-35` tests):**
   - `tests/architecture/test_conversation_task_router.py` (`-24` tests targeting retired `core.conversation_task_router`)
   - `tests/core/test_agent_pool_architecture.py` (`-11` tests targeting retired `core.agent_pool`)
2. **Replacement & New Verification Tests (`+14` net tests across canonical paths):**
   - `tests/interaction/test_canonical_input_routing.py` (`+4` canonical routing & safeguard tests)
   - `tests/orchestration/test_worker_projection.py` (`+4` canonical scheduler worker/bounded runner/projection tests)
   - `tests/security/test_phase9r_c9_followups.py` (`+6` C9.1 security/verification/isolation/overflow/voice-race tests)
   - `tests/architecture/test_architecture_rules.py` (`+1` `test_phase9r_c9_compatibility_shims_and_dormant_modules_retired`)
   - Net adjustment (`-1` duplicate router assertion consolidated in `test_long_running_tasks.py`): `-35 + 15 - 1 = -21` exact match (`1899 - 21 = 1878`).

Full node-by-node migration details are recorded in [09_FILE_AND_TEST_MIGRATION_MAP.csv](09_FILE_AND_TEST_MIGRATION_MAP.csv).

---

## 3. Frontend & Acceptance Comparison

| Suite | Result | Duration / Scope |
| :--- | :--- | :--- |
| Frontend Vitest (`cd frontend; npm test -- --run`) | **11 files / 61 tests PASSED** | `5.22s` (up from `9 files / 55 tests` pre-C9.6) |
| Frontend Bundle (`cd frontend; npm run build`) | **PASSED** (`tsc && vite build`) | `1621 modules`, `3.15s` |
| Phase `9R-C9` Acceptance (`scripts/run_acceptance_9rc9.py`) | **20/20 PASSED (`failed=0`)** | `scratch/acceptance_9rc9_results.json` |
