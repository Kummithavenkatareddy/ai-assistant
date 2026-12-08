# Phase 9R-C6: Test & Regression Verification Report

**Phase:** `9R-C6`  
**Test Environment:** Windows, `TESTING=1`, hermetic temporary `SAM_DATA_DIR`, live LLMs/CDP/hardware blocked  
**JUnit Artifact:** `scratch/pytest_9rc6_full.xml`  
**30-Scenario Probe Artifact:** `scratch/probe_9rc6_results.json`

---

## 1. Full Offline Backend `pytest` Sweep

Executed after all final production and test edits (`task-5845`):

```powershell
$env:TESTING='1'; .\agent\Scripts\python.exe -m pytest tests/ -m "not hardware and not live_app and not live_llm and not benchmark" --junitxml=scratch/pytest_9rc6_full.xml -q --tb=short
```

- **Passed:** `1872`
- **Failed:** `0`
- **Errors:** `0`
- **Skipped:** `0`
- **Deselected:** `2` (hardware/live marker tests)
- **Duration:** `1202.24s` (`0:20:02`)
- **Warnings:** `1` (pre-existing `laya` checkpoint temperature `RuntimeWarning` in `tests/architecture/test_conversation_task_router.py`)

## 2. Targeted Phase `9R-C6` & Follow-Up Verification Suites (Included in Full Sweep)

- `tests/runtime/test_phase9r_c6_followup_conditions.py` (all 7 tests passing):
  - `BaseTool` direct `execute()` relocation, indirect subclass enforcement, dual `execute`+`_do_execute` `TypeError` rejection, concurrent barrier single-use capability consumption & reservation
  - Isolated Runtime A/B distinct `tool_defaults_resolver` preservation under conflicting schema defaults
  - `007_memory_legacy_episodic_migration` across all 8 synthetic SQLite layouts (fresh, legacy lossless copy, identical duplicates, conflicting duplicate PK rollback, disjoint union, partial overlap, unrecognized columns, hybrid MM+LMM columns)
  - Forged provenance flags (`_resolved_identity`, `pre_resolved_identity`, `_recipient_validated`) rejected top-level, nested, and in metadata
  - Runtime-owned `BoundedAgentCallRunner` & `EventBus` isolation + late-result discard + partial shutdown
- `tests/events/test_phase9r_c6_event_architecture.py` (all 5 tests passing):
  - Canonical `EventBus` subscriber cap (`MAX_SUBSCRIBERS_PER_TOPIC`), duplicate callback prevention, `owner_id` cleanup, error isolation, monotonic sequence numbers, concurrency
  - `event_bus_scope()` `ContextVar` and isolated Runtime A vs B bus separation
  - `TelemetryCollector` bounded deques/sessions & recursive secret/payload redaction
  - Read-only `events/projections/{tasks,agents,runtime}.py` & voice barge-in isolation vs active `RUNNING` tasks
  - `WebSocketConnectionManager` zero SQLite `record_task_event()` mutations, 50ms slow-client timeout & drop counters, Session A vs B isolation, `event_id` deduplication, `INITIAL_STATE` & `CLIENT_READY` -> `INITIAL_SNAPSHOT` recovery
- `tests/architecture/test_architecture_rules.py` (all 14 tests passing):
  - Zero cycle growth (`events.*` cycle count = `0`, rule-scope max SCC = `58 <= 65`), unique `EventBus` class (`events/bus.py`), zero non-shim `core.event_bus`/`core.events`/`core.user_event_stream`/`core.agent_pool` imports, zero DB mutation in `server/ws.py`.
- `tests/providers/test_resource_manager_reproducibility_9rc1.py`: `2 passed in 11.93s` (`clean_clone` includes `events` & `bootstrap`).

## 3. Cumulative 30-Scenario Production-Path Harness (`scratch/run_probe_9rc6.py`)

- **Passed:** `30 / 30` (`failed=0`)
- **Side-Effect Instrumentation:** `PROD_DB_TOUCHES=0`, `LIVE_LLM_CALLS=0`, `EXTERNAL_APP_LAUNCHES=0`

## 4. Fresh Process Imports & Frontend Verification

- **Fresh Subprocess Imports:** `11 / 11` canonical modules imported cleanly (`events`, `events.bus`, `events.state`, `events.user_stream`, `events.telemetry`, `events.projections`, `contracts.events`, `server.app`).
- **Frontend Tests (`cd frontend; npm test -- --run`):** `9 test files passed, 55 tests passed`.
- **Frontend TypeScript + Production Build (`npm run build`):** `tsc` clean, Vite transformed `1621 modules`, built cleanly in `3.07s`.
