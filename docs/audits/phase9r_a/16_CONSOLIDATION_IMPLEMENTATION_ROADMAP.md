# SAM — Phase 9R-A Consolidation Implementation Roadmap
## Audit Date: 2026-11-25

> [!IMPORTANT] This is a PLANNING document for future phases 9R-B, 9R-C, and 9R-D. No implementation in this audit.

---

## Batch 0: Git Infrastructure Fix (IMMEDIATE — No Code Changes)

**Objective**: Fix git tracking of virtual environment and scratch data  
**Risk**: LOW — no source changes  
**Files affected**: `.gitignore`, `agent/`, `scratch/chrome_profile/`, `*.wav`

Steps:
1. Add `agent/`, `scratch/chrome_profile/`, `*.wav` to `.gitignore`
2. `git rm -r --cached agent/` to untrack virtual environment
3. `git rm -r --cached scratch/chrome_profile/` to untrack browser session
4. `git rm debug_p019_exact_production_pcm.wav debug_p020_exact_production_pcm.wav`
5. Commit: "chore: untrack virtual environment and browser session artifacts"
6. Document environment setup in README.md

**Completion gate**: Repository size drops from ~2.5 GB+ to <100 MB; `git status` clean

---

## Batch 1: Baseline Verification and Audit Validation

**Objective**: Verify current test baseline matches historical Phase 9D report  
**Risk**: ZERO — read-only  
**Files affected**: None

Steps:
1. Run `pytest tests/ -x --tb=short` → verify 494 passing tests
2. Run frontend test suite → verify 55 passing tests  
3. Run frontend build → verify success
4. Record exact test output as baseline for regression detection
5. Identify exact 7 barge-in failures and classify them

**Completion gate**: Baseline documented and matches historical Phase 9D report within acceptable variance

---

## Batch 2: Legacy Verification (Prove Reachability)

**Objective**: Determine definitively whether legacy components are on production paths  
**Risk**: ZERO — read-only analysis  
**Files affected**: None

Steps:
1. Trace `services/action_executor.py` → `ExecutiveAgent` path:
   - Add logging to `ActionExecutor.execute()` and `ExecutiveAgent.schedule()`
   - Run all tests and check log output
2. Trace `core/task_scheduler.py` → `DeterministicScheduler`:
   - Verify which scheduler handles Orchestrator-submitted tasks
3. Verify `workflows/whatsapp/langgraph_workflow.py` has zero runtime references
4. Document findings in LEGACY_REACHABILITY_REPORT.md

**Completion gate**: Each legacy component classified as PROVEN_UNREACHABLE or REACHABLE_PRODUCTION

---

## Batch 3: Contract Consolidation and Deduplication

**Objective**: Remove duplicate data models; consolidate contracts  
**Risk**: LOW — isolated changes  
**Files affected**: `core/task_scheduler.py:Task/TaskStatus/TaskPriority` (remove duplicates)

Steps:
1. Ensure all code using `core/task_scheduler.TaskStatus` is migrated to `core/task_graph/states.TaskStatus`
2. Ensure all code using `core/task_scheduler.Task` is migrated to `core/task_graph/task.Task`
3. Add import alias in task_scheduler.py pointing to canonical types (backward compatibility)
4. Add architecture test: `assert no_import("core.task_scheduler", "core.task_graph")`

**Completion gate**: Zero failing tests; all 494 baseline tests pass

---

## Batch 4: Legacy Deletion (If Batch 2 Proves Unreachable)

**Objective**: Delete confirmed legacy components  
**Risk**: MEDIUM (if any reference was missed)  
**Prerequisites**: Batch 2 must classify all targets as PROVEN_UNREACHABLE  

Steps:
1. Delete `core/harness/harness.py` and `core/harness/__init__.py`
2. Delete `workflows/whatsapp/langgraph_workflow.py`
3. Delete `debug_p019_exact_production_pcm.wav`, `debug_p020_exact_production_pcm.wav`
4. Update any test references
5. Run full test suite → must maintain baseline

**If ExecutiveAgent still reachable**: Skip DEL-001; instead isolate the path behind a feature flag

**Completion gate**: All 494 tests pass; no import errors

---

## Batch 5: Event System Unification

**Objective**: Merge `core/events.py` and `core/event_bus.py` into single system  
**Risk**: MEDIUM — many importers  
**Files affected**: `core/events.py`, `core/event_bus.py`, ~30 importers

Steps:
1. Create `core/events/event_bus.py` with merged implementation
2. Create `core/events/__init__.py` re-exporting `emit_event()`, `get_event_bus()`
3. Keep old `core/events.py` and `core/event_bus.py` as thin re-exports (backward compatibility)
4. Test: verify WebSocket event delivery still works
5. After full validation, remove old files

**Rollback strategy**: Revert — thin re-exports minimize risk  
**Completion gate**: 494 tests pass; WebSocket event tests pass

---

## Batch 6: Capability Module Consolidation

**Objective**: Consolidate fragmented browser/WhatsApp/Spotify logic into coherent capability modules  
**Risk**: HIGH — many files affected; active production paths  
**Prerequisites**: Batch 4 (legacy deletion), Batch 3 (contract consolidation)

**Phase 6A: WhatsApp consolidation** (lowest risk — smallest capability)
1. Merge `execution/adapters/whatsapp.py` into `capabilities/whatsapp/adapter.py`
2. Merge `execution/drivers/whatsapp/` into `capabilities/whatsapp/driver/`
3. Update ToolRegistry registration
4. Run: `pytest tests/ -k whatsapp` → all pass

**Phase 6B: Spotify consolidation** (medium risk)
1. Merge `execution/adapters/spotify.py` into `capabilities/spotify/adapter.py`
2. Merge `execution/drivers/spotify/` into `capabilities/spotify/driver/`
3. Run: `pytest tests/ -k spotify` → all pass

**Phase 6C: Browser consolidation** (highest risk — most complex)
1. Merge `execution/adapters/browser.py` into `capabilities/browser/adapter.py`
2. Keep `execution/drivers/browser/` for now; create `capabilities/browser/driver/` with symlink-equivalent imports
3. Run: `pytest tests/ -k browser` → all pass
4. After validation: fully move driver

**Rollback strategy**: Each phase is independently reversible  
**Completion gate**: 494 tests pass; all capability-specific tests pass

---

## Batch 7: `core/` Restructuring

**Objective**: Reorganize `core/` from flat 65-file directory to sub-directories  
**Risk**: HIGH — many importers across the codebase  
**Prerequisites**: All previous batches complete

Steps:
1. Create sub-directories: `core/orchestration/`, `core/scheduling/`, `core/persistence/`
2. Move files one at a time, keeping backward-compatible `__init__.py` re-exports
3. Update 1-2 files per commit; test after each
4. After full validation: remove old file locations and re-export stubs

**Rollback strategy**: Re-exports allow gradual migration; individual commits are reversible  
**Completion gate**: 494 tests pass; all imports resolve

---

## Batch 8: `services/AssistantManager` Decomposition

**Objective**: Split god class into focused services  
**Risk**: MEDIUM — central component  
**Files affected**: `services/assistant_manager.py` → split into 3-4 focused files

Steps:
1. Extract `VoiceLoopService` (wake word loop, audio state machine)
2. Extract `SessionLifecycleService` (conversation mode, greeting)
3. Extract `InputRoutingService` (consumer loop, pipeline submission)
4. `AssistantManager` becomes a thin coordinator of these services

**Rollback strategy**: Keep old `AssistantManager` as compatibility wrapper  
**Completion gate**: 494 tests pass; voice integration tests pass

---

## Batch 9: Legacy Orchestrator Deletion (Final)

**Objective**: Delete `core/executive_agent.py` and `core/task_scheduler.py`  
**Risk**: HIGH — large files, potential hidden references  
**Prerequisites**: ALL previous batches; Batch 2 must prove PROVEN_UNREACHABLE

Steps:
1. Add architecture enforcement test: `no_import_of("core.executive_agent")`
2. Delete `core/executive_agent.py`
3. Delete `core/task_scheduler.py`
4. Run full test suite
5. Run architecture enforcement tests

**Rollback strategy**: Git revert  
**Completion gate**: 494 tests pass; architecture tests pass; no import errors

---

## Batch 10: Documentation and Architecture Enforcement

**Objective**: Update documentation and add automated enforcement  
**Risk**: LOW  

Steps:
1. Update `ARCHITECTURE.md` to reflect current Tauri/React frontend
2. Create `docs/DEVELOPMENT_GUIDE.md`
3. Create `docs/TESTING_GUIDE.md`
4. Add `pytest-architecture` or equivalent for import boundary enforcement
5. Create `tests/architecture/test_layer_boundaries.py` with comprehensive rules
6. Move root-level `SAM_*.md` files to `docs/historical/`

**Completion gate**: Architecture enforcement tests pass as part of CI

---

## Risk Matrix

| Batch | Risk | Reversibility | Dependencies |
|---|---|---|---|
| 0: Git fix | LOW | Easy | None |
| 1: Baseline | ZERO | N/A | None |
| 2: Legacy verification | ZERO | N/A | None |
| 3: Contract deduplication | LOW | Easy | 1, 2 |
| 4: Legacy deletion | MEDIUM | Git revert | 2, 3 |
| 5: Event unification | MEDIUM | Easy (re-exports) | 1 |
| 6: Capability consolidation | HIGH | Per-phase revert | 4, 3 |
| 7: core/ restructure | HIGH | Re-exports | 4, 5 |
| 8: AssistantManager split | MEDIUM | Wrapper pattern | 7 |
| 9: Final deletion | HIGH | Git revert | 1-8 |
| 10: Documentation | LOW | Easy | All |
