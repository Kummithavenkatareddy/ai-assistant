# SAM — Orchestration Acceptance & Native Source-Mode Readiness (Phase 9G)

**Scope:** WP2 Lifecycle Safety Closure, WP3 Canonical Orchestration Workflows (`1–12`), and WP4 Source-Mode Native Windows Readiness (`tauri:dev`).

---

## 1. WP2 Phase 9F Lifecycle & Safety Condition Closure

All remaining subtle edge conditions identified between Phase 9F review and Phase 9G verification were fixed and regression-tested:

1. **Retired Tombstone Eviction vs Durable Inactive Plans ([scheduler.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/scheduling/scheduler.py)):**  
   `DeterministicScheduler.submit_graph` now verifies `store.get_task_plan_by_id(graph_id)` before admitting a graph ID, rejecting inactive/`FENCED`/`SUPERSEDED`/`COMPLETED`/`FAILED`/`CANCELLED` durable plans even after `_retired_graph_ids` evicts old in-memory tombstones (`_max_retired_graph_ids`).  
   *Test:* `test_9g_retired_tombstone_eviction_blocked_by_durable_inactive_plan` (PASSED).
2. **Pre-Admission Settlement Slot Reservation ([modification_coordinator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/lifecycle/modification_coordinator.py)):**  
   When an active in-flight attempt exists and `wait_for_settlement` is `False`, `PlanModificationCoordinator.modify_task_detailed` acquires a bounded settlement slot **before** calling `admit_modification_and_fence_tx`. Saturation immediately returns `SETTLEMENT_CAPACITY_EXCEEDED` without fencing or stranding running `v1`, and post-admission paths release semaphore slots cleanly in `try/finally`.  
   *Test:* `test_9g_pre_admission_settlement_capacity_preserves_active_running_v1` (PASSED).
3. **Complete Scheduler Parent Fence & Waiter Cleanup Across All Modification Exits ([modification_coordinator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/lifecycle/modification_coordinator.py)):**  
   Added `_clear_scheduler_parent_fence(scheduler, target_tid)` on every exit path that clears the durable parent fence (`PAUSED` activation, `SETTLEMENT_TIMEOUT`, `TASK_CANCELLED_DURING_SETTLEMENT`, `BLOCKED_BY_UNCERTAINTY`, `CLARIFICATION_REQUIRED`, `OFFLINE_PLANNING_UNAVAILABLE`, `REPLACEMENT_PLANNING_FAILED`, and `VERSION_CONFLICT`).  
   *Test:* `test_9g_paused_modification_and_error_exit_clear_scheduler_parent_fence_and_waiters` (PASSED).
4. **Runtime Generation Staleness Guard ([composition.py](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/composition.py), [orchestrator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/orchestrator.py), [outcome_evaluator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/lifecycle/outcome_evaluator.py), [modification_coordinator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/lifecycle/modification_coordinator.py)):**  
   `build_runtime` binds `runtime.runtime_generation` and an active-runtime predicate onto `Orchestrator.bind_runtime_generation`. Settlement workers, parent finalization (`OutcomeEvaluationService.finalize_parent`), and parent scheduling (`Orchestrator._schedule_parent`) check `is_runtime_stale()` and exit cleanly without mutating `TaskStateStore` when shut down or superseded by a newer `AppRuntime`.  
   *Test:* `test_9g_runtime_generation_staleness_prevents_old_orchestrator_mutation` (PASSED).

---

## 2. WP3 Canonical Orchestration Acceptance Matrix (`1–12`)

Every canonical workflow maps to directly executed offline tests (detailed test IDs recorded in [TEST_SELECTION_AND_COVERAGE_MANIFEST.csv](file:///c:/Users/kvred/projects/ai-assistant/docs/audits/phase9g/TEST_SELECTION_AND_COVERAGE_MANIFEST.csv)):

| Workflow # | Workflow | Latest Result | Verified Owner Modules |
| --- | --- | --- | --- |
| `1` | Simple deterministic task (no confirmation) | PASSED | `DeterministicScheduler`, `Orchestrator`, `RuleEngine` |
| `2` | Multi-step sequential DAG | PASSED | `Orchestrator`, `DeterministicScheduler`, `VerifierAgent` |
| `3` | Confirmation-gated action (approved via REST/WS) | PASSED | `ApprovalManager`, `Orchestrator`, `ws_manager` |
| `4` | Confirmation-gated action (rejected; 0 executions) | PASSED | `ApprovalManager`, `Orchestrator`, `ToolCallingLayer` |
| `5` | Clarification pause (`WAITING_FOR_USER`), answer & resume | PASSED | `Layer1IntentRouter`, `PendingInteractionResolver`, `PlanModificationCoordinator` |
| `6` | Live modification during execution & supersession `v1 -> v2` | PASSED | `PlanModificationCoordinator`, `TaskStateStore`, `DeterministicScheduler` |
| `7` | Modification while `WAITING_FOR_APPROVAL` (revokes stale approval) | PASSED | `ApprovalManager.revoke_approvals_for_plan`, `PlanModificationCoordinator` |
| `8` | Completed-effect preservation across modification | PASSED | `PlanModificationCoordinator._reconcile_steps`, `StepDisposition.PRESERVE` |
| `9` | Cancellation during execution / waiting | PASSED | `TaskCancellationCoordinator`, `CancellationToken` |
| `10` | Uncertainty quarantine (`OUTCOME_UNKNOWN`) | PASSED | `TaskStateStore`, `PlanModificationCoordinator` |
| `11` | Ordinary conversation without spurious task creation | PASSED | `UnifiedInputPipeline`, `MainAgent`, `ConversationTaskArbitration` |
| `12` | Restart and durable queue recovery | PASSED | `DurableQueueRecoveryService`, `TaskStateStore` |

Architectural integrity (`tests/architecture/test_architecture_rules.py`) and frontend reconciliation (`approvalState.test.ts` + `orbPresentation.test.ts`, `34 passed` + `tsc && vite build`) also passed in our latest post-edit runs.

---

## 3. WP4 Native Windows Source-Mode Development Readiness

### Verified Checks
1. **Packaging Overlay Separation ([tauri.conf.json](file:///c:/Users/kvred/projects/ai-assistant/src-tauri/tauri.conf.json), [tauri.dev.conf.json](file:///c:/Users/kvred/projects/ai-assistant/src-tauri/tauri.dev.conf.json), [package.json](file:///c:/Users/kvred/projects/ai-assistant/frontend/package.json)):**  
   - `src-tauri/tauri.conf.json` preserves `binaries/sam-backend` for release builds.  
   - `src-tauri/tauri.dev.conf.json` overrides `bundle.resources = null`, wired cleanly into `frontend/package.json` script `tauri:dev` (`tauri dev --config ../src-tauri/tauri.dev.conf.json`).
   - Verified via `test_wp10_source_mode_tauri_dev_config_and_readiness_contract`.
2. **Rust Desktop Crate Compilation (`cargo check`):**  
   - Default `cargo check --manifest-path src-tauri/Cargo.toml` fails intentionally if no compiled PyInstaller sidecar exists (`resource path binaries\sam-backend doesn't exist`).
   - With dev overlay `TAURI_CONFIG='{"bundle":{"resources":null}}' cargo check --manifest-path src-tauri/Cargo.toml`, Rust compilation **PASSED** (`Compiling sam-desktop v2.0.0 ... Finished dev profile in 7.75s`).
3. **Isolated Source-Mode FastAPI Startup & Health Probe:**  
   - Launched `uvicorn server.app:app` under `agent\Scripts\python.exe` with `TESTING=1`, ephemeral port `60555`, isolated temp `SAM_DATA_DIR`/`SAM_DATABASE_PATH`, `SAM_DISABLE_LLM=1`, and temp `SAM_DESKTOP_SECRET`.
   - `GET http://127.0.0.1:60555/health` returned **HTTP `200`** with `{"status": "ok", "execution_ready": true, "system_state": "IDLE", "uptime_seconds": 2.22, "version": "2.0.0", "vad_active": false, "audio_frames_received": 0}` cleanly before process termination.
4. **Frontend Build & UI Readiness Gating:**  
   - `frontend`: `tsc && vite build` passed cleanly (`4.72s` / `3.48s`, bundle `dist/assets/index-CwkHeo4-.js 404.03 kB`).

### Unverified Interactive Step (Explicit Boundary)
- Full interactive GUI window launch (`npm run tauri:dev` opening a live WebView2 desktop window with user interaction) was **`NOT_RUN`** in this automated CLI environment and remains for interactive desktop verification by the owner. Note also that under Windows log-file rotation locks in temp cleanup, terminating a short-lived `uvicorn` subprocess immediately can hold a transient handle on `sam.log` until OS handle cleanup.
