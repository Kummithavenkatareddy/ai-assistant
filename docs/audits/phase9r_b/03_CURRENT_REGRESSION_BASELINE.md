# Phase 9R-B — Current Regression Baseline (`03_CURRENT_REGRESSION_BASELINE.md`)

**Verification Date:** 2026-11-25  
**HEAD Revision:** `33e50d47c2adc95a9a0c6349118d19cc6cd5125f` (`agents-hardening`)  
**Isolation Environment:** Fresh `%TEMP%` DB / `SAM_DATA_DIR`, `TESTING=1`, zero modifications to existing source or test files.

---

## 1. Executed Test Suites & Actual Measured Counts

| Check | Exact Scope & Command Context | Result | Duration | Notes |
|---|---|---|---:|---|
| **Combined Phase 9D Targeted Backend Suite** | Security + Architecture (excluding `test_agent_harness.py`) + Execution + Server + Runtime + Core contracts | **`494 passed`**, `0 failed`, `0 skipped`, `0 errors` | `181.94s` (`0:03:01`) | Matches historical Phase 9D baseline (`494 passed`) |
| **Frontend Vitest Unit Suite** | `frontend/`: `npm test -- --run` (9 suites) | **`55 passed`** across **`9` test files**, `0 failed` | `6.77s` | Matches historical Phase 9D baseline (`55 passed`) |
| **Frontend Production Build** | `frontend/`: `npm run build` (`tsc && vite build`) | **Passed** (`dist/assets/index-C0yq8EOI.js 401.15 kB`) | `7.17s` | Zero TypeScript or Vite bundling errors |
| **Full Backend Suite Collection** | `pytest tests/ --collect-only -q` | **`1,838` tests collected**, **`0` collection errors** | `7.92s` | Full suite is syntactically collectable without broken top-level imports |
| **Historical Barge-In & Agent Harness Subset** | `tests/architecture/test_agent_harness.py` + `tests/core/test_phase3_barge_in.py` | **`32 passed, 7 failed`** (39 total) | `44.40s` | Matches historical `7` failures verbatim (`test_agent_harness.py` passed 100%; all 7 failures are in `test_phase3_barge_in.py`) |

### Full Suite Collection Breakdown (`1,838` tests across `tests/`)
- `execution`: `342` | `architecture`: `281` | `core`: `258` | `hardening`: `192` | `security`: `170` | `workflows`: `157` | `contracts`: `71` | `services`: `59` | `memory`: `49` | `orchestration`: `37` | `whatsapp`: `37` | `planning`: `35` | `server`: `33` | `routing`: `25` | `stt`: `25` | root `tests/*.py`: `16` | `e2e`: `14` | `runtime`: `12` | `providers`: `10` | `packaging`: `8` | `pipelines`: `3` | `capabilities`: `2` | `database`: `2`.

---

## 2. Exact Root-Cause Triage of the 7 Failing `test_phase3_barge_in.py` Tests

Contrary to Phase 9R-A (`11_TEST_ARCHITECTURE_AUDIT.md`), **ZERO of the 7 failures are hardware or asynchronous audio timing issues**. Every failure is deterministic and falls into one of three categories:

| Test Case (`tests/core/test_phase3_barge_in.py`) | Observed Failure | Root Cause | Disposition Recommendation |
|---|---|---|---|
| `test_06_barge_in_silence_or_low_confidence` | `mock_speak` unexpectedly called with `"Could you please clarify what you would like me to do?"` | Test did not mock `MainAgent` / LLM gateway; offline `MainAgent.classify_sync()` fell back with `0.50` confidence (`CLARIFICATION_REQUIRED`), triggering clarification speech | **Update / Fix Test Mock:** Explicitly mock `MainAgent` or inject deterministic low-confidence `IGNORE` contract matching Phase 9C `UnifiedInputPipeline` |
| `test_10_conversation_during_active_task` | Expected `generate_chat.call_count == 1`; observed `2` | Unmocked `MainAgent.classify_sync()` invoked `generate_chat` once for intent classification before the CHAT branch invoked `generate_chat` a second time | **Update Test Expectation / Mock:** Mock `MainAgent` separately from chat generation (architecture change from Phase 9C) |
| `test_12_explicit_cancel_task_routes_to_task_cancellation` | Expected `transition_canonical_task` called once; observed `0` | Test sets `session.metadata['active_task_id']` without inserting a canonical task row in `TaskStateStore` | **Update Test Setup:** Seed canonical task via `TaskStateStore.create_canonical_task_once()` |
| `test_13_executive_agent_cancelled_on_cancel_route` | Expected `ExecutiveAgent.cancel_active_goal` called once; observed `0` | Test asserts legacy `ExecutiveAgent` cancellation hook that was intentionally retired in Phase 9C authority convergence | **Remove / Retire (`9R-C1`):** Obsolete legacy `ExecutiveAgent` contract test; delete alongside `core/executive_agent.py` removal |
| `test_16_barge_in_pending_confirmation_rejection` | `AssertionError: 'REJECTED' == 'CANCELLED'` | `sess.pending_interaction` is not registered in `PendingInteractionManager`, so rejection resolution saw `target=None` and emitted `REJECTED` vs legacy `CANCELLED` | **Update Test Setup:** Register pending interaction / approval in `PendingInteractionManager` or `ApprovalManager` matching Phase 9D semantics |
| `test_19_non_speech_noise_ignored` | Expected `mock_speak` not called; called with clarification prompt | Same unmocked offline `MainAgent` root cause as `test_06` | **Update / Fix Test Mock:** Inject `MainAgent` mock |
| `test_30_stop_command_cancels_active_task_when_speaking` | Expected `interrupt_speech` called once; observed `0` | `MainAgent` converted `TASK_CONTROL` with no active DB canonical task row into `CLARIFICATION_REQUIRED`, skipping speech-interrupt cancellation | **Update Test Setup:** Seed active canonical task in `TaskStateStore` + mock `MainAgent` |

---

## 3. Suite-Wide Consolidation Guidance for Phase 9R-C / 9R-D
- **Preserve Unchanged:** All `494` targeted Phase 9D tests (`tests/security/`, `tests/execution/`, `tests/server/`, `tests/runtime/`, canonical `tests/architecture/`) and all `55` frontend Vitest suites.
- **Update Imports + Legacy Fixtures (in Phase `9R-C` per batch):** Any test currently importing relocated modules (`core/scheduler -> orchestration/scheduler`, `execution/agents -> agents`, etc.) or calling removed shims (`core/executive_agent.py`, `core/task_scheduler.py`, `core/llm_router.py`, `resolve_confirmation`).
- **Retire with Legacy Code (`9R-C1/C2`):** Dedicated tests for deleted legacy implementations (`test_executive_agent_boundary.py`, `test_llm_router.py`, `test_coordinator_and_delegation.py` after behavior parity check in canonical `MainAgent`/`Orchestrator` tests).
- **Quarantine Live Hardware / UIA Suites:** Scripts/tests requiring desktop Spotify/Chrome/WhatsApp focus or live microphones must remain tagged `@pytest.mark.hardware` / `@pytest.mark.e2e_live` so CI & `9R-D` deterministic runs stay hermetic (`SAM_DATABASE_PATH`, `TESTING=1`).
