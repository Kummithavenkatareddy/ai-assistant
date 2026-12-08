# Phase 9E — Verification Matrix (`WP0–WP13`)

**Phase:** `SAM — Phase 9E: Safe Live Plan Modification, Durable Supersession, Semantic Continuation & Offline Planning`  
**Verification Mode:** Offline Guarded Execution (`TESTING=1`, `-m "not hardware and not live_app and not live_llm and not benchmark"`)  
**Post-Final-Edit JUnit Verdict (`scratch/pytest_9e_final.xml`):** `1925 passed, 0 failed, 0 errors, 0 skipped` (`2 deselected` hardware/live markers; `time=2260.415s`; `46/46` dedicated Phase `9E` tests passed)

---

| Work Package | Scope / Requirement | Authoritative Files Modified / Added | Primary Verification Coverage | Post-Edit Status |
| :--- | :--- | :--- | :--- | :--- |
| `WP0–WP1` | Canonical Modification Contracts, Dispositions & Event Types | `contracts/agents/orchestration.py`, `contracts/task_state.py`, `contracts/events.py`, `core/system_events/event_types.py` | Architecture contract purity + Phase 9E unit suites | `PASS` |
| `WP2` | Durable Plan Versioning, Unique Active Constraint & Fencing TX | `persistence/migrations/v001_task_approval_schema.py`, `persistence/task_state_store.py` | `scripts/run_acceptance_9e.py` (`005_phase9e_plan_versioning_and_modifications`), `test_phase9e_live_modification.py`, `test_phase9e_offline_and_recovery.py` | `PASS` |
| `WP3` | Plan Replacement Generation & Validation Rules | `agents/planner_agent.py`, `orchestration/planning/planner.py`, `orchestration/planning/validator.py`, `orchestration/planning/graph_builder.py` | `test_phase9e_offline_and_recovery.py` (`test_wp9_*`) | `PASS` |
| `WP4` | Live Plan Supersession Coordinator, Settlement & Cancellation Race Guard | `orchestration/lifecycle/modification_coordinator.py`, `orchestration/lifecycle/cancellation_coordinator.py`, `orchestration/orchestrator.py` | `test_phase9e_live_modification.py` (`S01–S30`) | `PASS` |
| `WP5` | Scheduler & ToolCallingLayer Stale-Plan Fencing | `orchestration/scheduling/scheduler.py`, `execution/tools/calling_layer.py` | `test_phase9e_live_modification.py` (`S03`, `S04`, `S05`, `S27`) | `PASS` |
| `WP6` | Approval Invalidation, Step 2.5 Fencing & Caller Security Boundaries | `security/approval_manager.py`, `contracts/agents/orchestration.py`, `orchestration/planning/validator.py` | `test_phase9e_security_and_terminal.py` (`6` forbidden-key security tests), `S07`, `S08`, `S26` | `PASS` |
| `WP7` | Multi-Step Completed-Effect Reconciliation & Reference Bus Workflow | `orchestration/lifecycle/modification_coordinator.py`, `orchestration/planning/graph_builder.py` | `test_phase9e_live_modification.py` (Bengaluru->Hyderabad->Chennai reference workflow) | `PASS` |
| `WP8` | Semantic Continuation, Ambiguity Clarification & Contextual Modification Routing | `agents/main_agent.py`, `interaction/input_pipeline.py`, `interaction/routing/layer1_router.py`, `interaction/routing/task_ownership.py` | `test_phase9e_continuation_and_modification_routing.py` (`4` WP8 tests) + `test_waiting_for_user_hardening.py` (`12` tests) | `PASS` |
| `WP9` | Deterministic Offline Planning & Provider Outage Handling (`401/403/429/503/timeout/malformed JSON`) | `agents/planner_agent.py`, `orchestration/planning/planner.py`, `orchestration/planning/validator.py`, `orchestration/planning/graph_builder.py` | `test_phase9e_offline_and_recovery.py` (`9` WP9 tests) | `PASS` |
| `WP10` | Durable Crash Recovery Across Interrupted Plan Modifications | `orchestration/recovery/durable_recovery.py`, `persistence/task_state_store.py` | `test_phase9e_offline_and_recovery.py` (includes real subprocess kill & restart against shared isolated SQLite DB) | `PASS` |
| `WP11` | Read-Only Task Projections, `POST /api/tasks/{task_id}/modify` & WS `MODIFY_TASK` | `events/projections/tasks.py`, `server/schemas.py`, `server/router.py`, `server/ws.py` | `test_phase9e_security_and_terminal.py` (REST & WS integration tests) | `PASS` |
| `WP12` | Frontend Types, Orb State, API Client & Task Modals/Lists | `frontend/src/types/tasks.ts`, `frontend/src/state/orbPresentation.ts`, `frontend/src/state/orbPresentation.test.ts`, `frontend/src/services/api.ts`, `frontend/src/components/tasks/TaskList.tsx`, `frontend/src/components/tasks/TaskDetailModal.tsx` | `npm test -- --run` (`11` test files, `62` tests) + `npm run build` (`tsc && vite build`, `1621` modules) | `PASS` |
| `WP13` | `terminal.execute` Verification Parity & Interrupt Preservation (`9R-D` Follow-Up) | `capabilities/terminal/tools.py` | `test_phase9e_security_and_terminal.py` (`4` `test_wp13_*` tests) + `scripts/run_acceptance_9e.py` (`terminal_execute_has_verification=true`) | `PASS` |

---

## Aggregate Gate Checks (Post-Final-Edit)

| Check | Command | Latest Observed Result |
| :--- | :--- | :--- |
| Full Guarded Offline Backend Pytest | `$env:TESTING='1'; .\agent\Scripts\python.exe -m pytest tests/ -m "not hardware and not live_app and not live_llm and not benchmark" --junitxml=scratch/pytest_9e_final.xml --durations=30 -q --tb=short` | `1925 passed, 2 deselected, 25 warnings in 2261.04s (0:37:41)`, `exit 0` |
| Phase 9E Dedicated Tests (Subset inside Full Run) | `4` Phase 9E test files (`live_modification`, `offline_and_recovery`, `continuation_and_modification_routing`, `security_and_terminal`) | `46 / 46 passed`, `0 failed`, `0 skipped` |
| Waiting-for-User Hardening + WP8 Targeted Run | `$env:TESTING='1'; .\agent\Scripts\python.exe -m pytest tests/architecture/test_waiting_for_user_hardening.py tests/interaction/test_phase9e_continuation_and_modification_routing.py -v --tb=short` | `16 passed, 4 warnings in 113.55s`, `exit 0` |
| Acceptance & Isolation Probe | `$env:TESTING='1'; .\agent\Scripts\python.exe scripts/run_acceptance_9e.py` | `ACCEPT_RC=0`, `scanned_python_files=324`, `isolation_preserved=true`, `terminal_execute_has_verification=true` |
| Frontend Unit Tests & Build | `cd frontend; npm test -- --run; npm run build` | `Test Files 11 passed (11)`, `Tests 62 passed (62)`; `vite build` `1621 modules`, `exit 0` |
| Working Tree Checksum & Diff Hygiene | `git diff --check` / `git diff --stat` | `DIFF_CHECK_RC=0`; `32 files changed, 2790 insertions(+), 167 deletions(-)` (pre-existing `.gitignore` preserved) |
