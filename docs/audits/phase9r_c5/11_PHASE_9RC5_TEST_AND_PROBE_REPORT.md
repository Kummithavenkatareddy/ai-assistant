# Phase 9R-C5 Test & Dynamic Probe Report

**Phase:** 9R-C5.7  

---

## 1. Full Offline Backend Pytest Sweep

Command:
```powershell
$env:TESTING='1'; .\agent\Scripts\python.exe -m pytest tests/ -m "not hardware and not live_app and not live_llm and not benchmark" --junitxml=scratch/pytest_9rc5_full.xml -q --tb=short
```

Observed Summary:
- **Collected:** `1,861` tests total
- **Passed:** **`1,859`** (`+23` new tests over the `1,836` `9R-C5.0` starting baseline: `22` new Phase `9R-C5` test functions + `test_dependency_direction_phase9r_c5_boundaries`)
- **Failed:** **`0`**
- **Errors:** **`0`**
- **Skipped:** **`0`**
- **Deselected (`-m` filter):** **`2`** (`tests/e2e/test_desktop_native_e2e.py::TestDesktopNativeE2E::test_native_binary_exists` and `test_native_desktop_process_launch_and_health_poll`)
- **Duration:** `1156.82s` (`0:19:16`), JUnit artifact: [scratch/pytest_9rc5_full.xml](file:///c:/Users/kvred/projects/ai-assistant/scratch/pytest_9rc5_full.xml)
- **Warnings:** `1` (`RuntimeWarning` from `laya/agent.py:1668` on pre-existing model checkpoint config)

---

## 2. Architecture Rules Verification

Command:
```powershell
$env:TESTING='1'; .\agent\Scripts\python.exe -m pytest tests/architecture/test_architecture_rules.py -q --tb=short
```
Result: **`13 passed in 15.09s`** (0 failed).

---

## 3. Guarded Dynamic Probe (`scratch/run_probe_9rc5.py`)

Artifact: [scratch/probe_9rc5_results.json](file:///c:/Users/kvred/projects/ai-assistant/scratch/probe_9rc5_results.json)  
Result: **`27 / 27 PASS`** (`0` failed, **`PROD_DB_TOUCHES = 0`**, **`LIVE_LLM_CALLS = 0`**).

Covered scenario groups:
- `S01`–`S03`: `ContextVar` propagation in `BoundedAgentCallRunner`, isolated runtime shutdown safety, authoritative `startup()` / `shutdown()` cycle
- `S04`: Shim class identity for `AgentHarness`, `ResourceManager`, `TaskStateStore`
- `S05`–`S13`: `BaseTool.execute` template enforcement on all default tools, forged `confirmed`/`_confirmed` rejection, missing capability rejection, dual-override `TypeError` block, migrated read-only adapter execution, fail-closed `verify()`
- `S14`–`S17`: Nested mapping `> depth 6` rejection, conflicting WhatsApp identity metadata `CONFIRMATION_REQUIRED`, `ApprovalManager` schema defaults callback + cryptographic audit ledger verification, argument tamper mismatch rejection
- `S18`–`S21`: Historical Task/Approval & ContactDB schema upgrades, atomic mid-migration rollback, 6-thread concurrent initialization
- `S22`–`S27`: Bidirectional shared-DB coexistence (`MemoryManager` <-> `LayeredMemoryManager`), lossless legacy `episodic_memories` -> `task_episode_strategies` migration in both init orders, fail-closed rejection on unrecognized `episodic_memories` table, unified persistence DB + `:memory:` cleanup

---

## 4. Frontend & Fresh Subprocess Import Checks

- **Fresh Subprocess Imports:** `FRESH_IMPORTS_OK` (`execution.harness`, `execution.resources`, `execution.tools.base`, `persistence.task_state_store`, `persistence.migrations`, `security.approval_manager`, `memory.memory_manager`, `memory.layered_memory_manager`, `bootstrap.composition`, `server.app`)
- **Frontend Unit Tests (`cd frontend; npm test -- --run`):** `Test Files 9 passed (9)`, **`Tests 55 passed (55)`** (`8.01s`)
- **Frontend Production Build (`cd frontend; npm run build`):** `tsc && vite build` clean (`1621 modules transformed`, built in `5.73s`)
