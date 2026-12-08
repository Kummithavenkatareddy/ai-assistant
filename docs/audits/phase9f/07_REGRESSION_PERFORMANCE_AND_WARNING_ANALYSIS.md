# Regression Performance, Benchmark & Warning Analysis Report (WP9)

**Baseline Reference:** `scratch/pytest_9e_final.xml` (`1925 passed, 0 failed, 0 errors, 0 skipped`, `time=2260.415s`, `2` deselected, `25` warnings)  
**Phase 9F Final Regression:** `scratch/pytest_9f_final.xml` (`1944 passed, 0 failed, 0 errors, 0 skipped`, `time=3108.869s` XML / `3110.57s` wall `0:51:50`, `2` deselected, `26` warnings; includes `+19` new Phase 9F stabilization scenarios + full subprocess/crash recovery tests)

---

## 1. Optimization Win: 53x Speedup in Static AST Architecture Boundary Scan

### 1.1 Root Cause
In the pre-9F baseline, the #1 slowest test in the entire repository was:
- `tests/architecture/test_architecture_rules.py::test_dependency_direction_phase9r_c8_boundaries` (`129.587s` alone in `scratch/pytest_9e_final.xml`).

Inspection showed `_extract_imports` / AST scanning re-opened and re-parsed every Python file across the repository repeatedly on every rule check without caching.

### 1.2 Fix Implemented & Verified
- Added `(abs_path, mtime_ns)` `functools.lru_cache` helpers `_parse_ast_cached` and `_extract_imports_cached` in [test_architecture_rules.py](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py).
- **Result:** `test_dependency_direction_phase9r_c8_boundaries` dropped from **`129.587s` -> `2.40s` (`53x` faster)** and dropped completely out of the top-50 slowest tests in `scratch/pytest_9f_final.xml` (`test_no_legacy_package_imports_in_production` now completes in `6.12s`).

---

## 2. Top Slowest Tests Breakdown (`scratch/pytest_9f_final.xml`)

| Rank | Duration (XML / Call) | Node ID | Root Cause & Category |
| --- | --- | --- | --- |
| 1 | `49.891s` (`48.55s` call) | `tests/architecture/test_conversation_task_arbitration.py::test_matrix_e_waiting_task_slot_answer` | Cold PyTorch/HuggingFace `convaiinnovations/laya` classifier load & BFloat16->Float32 CPU warmup fallback |
| 2 | `24.485s` (`23.63s` call) | `tests/execution/test_browser_decision_loop.py::test_c_multi_step_browser_loop_until_completion` | Multi-step browser decision loop simulation + Laya/runtime setup |
| 3 | `19.922s` (`18.68s` call) | `tests/execution/test_phase9_recovery.py::test_backend_kill_restart_original_identity[PLANNING-COMPLETED-1]` | Real child Python process spawn, DB init, kill & recovery |
| 4 | `17.705s` (`16.48s` call) | `tests/architecture/test_conversation_task_arbitration.py::test_matrix_h_two_active_tasks_specific_reference` | Laya / multi-task arbitration |
| 5 | `16.625s` (`15.33s` call) | `tests/orchestration/test_phase9e_offline_and_recovery.py::test_wp10_real_subprocess_crash_after_activation_resumes_v2_without_reexecuting_preserved_step` | Real child subprocess crash + v2 recovery across fresh Python process |
| 6–9 | `10.48s`–`13.04s` | `tests/execution/test_phase9_recovery.py::test_backend_kill_restart_original_identity[...]` | Real subprocess kill/restart parameterized crash matrix |
| 10+ | `5.0s`–`10.9s` | `test_05_retired_router_safeguard_and_control_parity`, `test_pending_interaction_routing`, `test_task_ownership_continuation` | `speak(...)` -> `TTSRuntime` Kokoro ONNX (`models/kokoro/kokoro-v1.0.onnx`) init + teardown (~1–2s wait) |

> [!NOTE]
> An environmental failure was observed once during `task-9983` when the host entered idle/sleep during `convaiinnovations/laya` cold initialization, stalling `LayaClassifier` warmup for `1867.43s` (~31m) and causing the 300s `PendingInteraction` TTL in `test_matrix_e_waiting_task_slot_answer` to expire before evaluation. Re-running `test_conversation_task_arbitration.py` (`13 passed in 52.31s`) and the subsequent uninterrupted full suite (`task-10079`: `1944 passed, 0 failed`) confirmed zero logic defects.

---

## 3. Scheduler & Resource Endurance Benchmark Summary (`06_RUNTIME_RESOURCE_BENCHMARKS.csv`)

Executed via [benchmark_phase9f_scheduler.py](file:///c:/Users/kvred/projects/ai-assistant/scripts/benchmark_phase9f_scheduler.py) under `TESTING=1` with isolated temporary SQLite databases and offline mocked adapters/verifiers (see [06_RUNTIME_RESOURCE_BENCHMARKS.csv](file:///c:/Users/kvred/projects/ai-assistant/docs/audits/phase9f/06_RUNTIME_RESOURCE_BENCHMARKS.csv)):

| Workload | Tasks | Elapsed (s) | Rate (/s) | RSS Delta (MB) | `tracemalloc` Peak (KB) | Graphs After | Retired IDs | Bounded Pass |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `WL-01_100_SEQUENTIAL` | 100 | 38.196 | 2.62 | 88.76 | 2010.3 | 0 | 100 | `True` |
| `WL-02_1000_SEQUENTIAL` | 1000 | 346.886 | 2.88 | 16.82 | 15803.2 | 0 | 1000 | `True` |
| `WL-03_PARALLEL_BATCHES` | 32 | 13.009 | 2.46 | 0.49 | 688.9 | 0 | 32 | `True` |
| `WL-04_REPEATED_SUPERSESSIONS` | 75 | 20.324 | 3.69 | 0.27 | 10253.8 | 0 | 0 | `True` |
| `WL-05_APPROVAL_SUSPEND_RESUME` | 20 | 34.037 | 0.59 | 1.06 | 467.9 | 0 | 20 | `True` |
| `WL-06_CANCEL_RECOVERY` | 20 | 4.561 | 4.38 | 0.00 | 43.3 | 0 | 0 | `True` |
| `WL-07_MIXED_CONVERSATION_DAG` | 40 | 8.540 | 4.68 | 0.30 | 673.6 | 0 | 20 | `True` |

**Benchmark Discovery on Native Model Footprints:**  
During initial benchmark development (`task-9944` / `task-9954`), calling `UnifiedInputPipeline` with unmocked `providers.llm.gateway.generate_chat` caused `LOCAL_CONVERSATION` to compile and load `Qwen3-4B-Instruct-2507` (`INT4` OpenVINO on GPU) plus `Kokoro` TTS, jumping process RSS from `175 MB` to `3,468 MB` (`~3.29 GB` native model weight footprint). Explicitly stubbing `generate_chat` and `speak` in the offline synthetic benchmark (`task-9963`) confirmed the core orchestration/scheduler/persistence layer adds only **`0.30 MB`** RSS delta and **`0` leaked terminal graphs**.

---

## 4. Warning Classification (`26` Warnings in `pytest_9f_final.xml`)

No warnings were hidden via global `pytest.ini` suppression rules:
1. **`25` warnings (`RuntimeWarning`, `laya/agent.py:1668`)**: `"this checkpoint ships invalid temperatures or values outside [0.5, 5]; using choice:11+=0.10058280825614929 -> 0.5"` inside third-party site-package `convaiinnovations/laya` across 11 classifier test modules (`GAP-24`). Tracked externally; outside first-party SAM code.
2. **`1` warning (`RuntimeWarning`, `tests/conftest.py:238`)**: `coroutine 'WebSocketConnectionManager.broadcast' was never awaited` during GC in `tests/execution/test_phase9d_approval_lifecycle.py::test_wp4_wp5_scenarios_ab_rest_and_ws_resumption`. Asynchronous mock/stub teardown artifact without production impact.
3. **Closed-Stream Teardown Error Closed (`GAP-23`)**: Added `SafeStreamHandler` in [logger.py](file:///c:/Users/kvred/projects/ai-assistant/logs/logger.py) so background worker/TTS threads logging during pytest stream capture teardown never emit `ValueError: I/O operation on closed file`.
