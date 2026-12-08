# Phase 9R-C6: Canonical Events, Telemetry, State Projections & Runtime Observability Implementation Report

**Phase:** `9R-C6`  
**Branch:** `agents-hardening` (Base HEAD: `33e50d47c2adc95a9a0c6349118d19cc6cd5125f`)  
**Scope Completed:** Phase `9R-C5` Follow-up Conditions, Canonical `events/` Package, Neutral `contracts/events.py`, Read-Only `events/projections/`, `core/agent_pool.py` Production Retirement, Hardened REST/WebSocket Transport, and Architecture/Packaging Governance

---

## 1. Executive Summary

Phase `9R-C6` established one canonical, acyclic operational event infrastructure under `events/`, separated neutral event contracts (`contracts/events.py`) and read-only projections (`events/projections/`) from durable SQLite persistence, eliminated `core/agent_pool.py` from all production callers, hardened WebSocket and REST state delivery (`server/ws.py`, `server/router.py`, `server/app.py`, `server/schemas.py`, `server/task_presentation.py`), and closed all Phase `9R-C5` follow-up review conditions.

## 2. Phase `9R-C5` Follow-Up Conditions Resolved

1. **Runtime-Bound `tool_defaults_resolver` (`security/approval_manager.py`, `execution/tools/registry.py`, `execution/tools/builtins.py`, `bootstrap/composition.py`):**
   - Added `ApprovalManager.set_tool_defaults_resolver()`, `build_tool_defaults_resolver(registry)`, and `wire_global_defaults` flag so isolated runtimes never overwrite process globals or cross-contaminate approval argument normalization.
2. **Lossless Migration `007_memory_legacy_episodic_migration` (`persistence/migrations/v003_memory_schema.py`):**
   - Added pre-copy duplicate `episode_id` content conflict detection (raises `SchemaMigrationError` atomically before mutation) and post-copy row-by-row column parity verification before dropping legacy `episodic_memories`.
3. **Recipient Provenance Key Rejection (`contracts/agents/execution.py`):**
   - Added `"_resolved_identity"`, `"pre_resolved_identity"`, and `"_recipient_validated"` to `_FORBIDDEN_CALLER_FLAGS`, and enforced full `_FORBIDDEN_META_FLAGS` across both `.parameters` and `.metadata` validators on `StepExecutionRequest`.
4. **Runtime-Owned `BoundedAgentCallRunner` (`bootstrap/composition.py`, `agents/{main_agent,planner_agent,execution_agent}.py`):**
   - Injected `call_runner` into agents and assigned `agent_runner` per isolated `AppRuntime`, allowing independent shutdown without affecting sibling runtimes.

## 3. Canonical `events/` & Transport Consolidation

- Created `contracts/events.py`: `EventCategory`, `EventEnvelope`, `TaskActivityProjection`, `RuntimeReadinessProjection`.
- Created `events/bus.py` (`EventBus`), `events/state.py`, `events/user_stream.py`, `events/telemetry.py` (`TelemetryCollector`, `redact_sensitive_fields`), and `events/projections/{tasks,agents,runtime}.py`.
- Replaced `core/event_bus.py`, `core/events.py`, and `core/user_event_stream.py` with zero-logic re-export shims; migrated all 40 non-shim production callers to `events.*`.
- Decoupled `events/state.py` from `core/request_context.py` via `register_request_id_resolver()` and used `logging.getLogger("sam")` inside `events/` so the package remains strictly acyclic (`0` cycle participation).
- Removed `core/agent_pool.py` from `Orchestrator.get_agents_panel_state()` (`0` production callers remain).
- Hardened `server/ws.py`: removed durable `store.record_task_event()` writes from `_on_event_bus_event()`, added 2.0s per-connection send timeouts, session scoping (`_client_bound_sessions`), bounded `event_id` deduplication (`maxlen=256`), monotonic `event_seq`, and sanitized `INITIAL_STATE`/`INITIAL_SNAPSHOT` recovery (fixing `am.get_pending_approvals()` -> `am.list_pending_approvals()`).
- Fixed `execution/tools/calling_layer.py` line 398 (`getattr(action, "observation_ref", None)`) so `ToolCallingLayer.execute(ToolCallRequest)` handles requests without direct `.observation_ref` attributes cleanly.

## 4. Governance & Packaging

- Updated `AGENTS.md`, `tests/architecture/test_architecture_rules.py` (`test_dependency_direction_phase9r_c6_boundaries` + acyclic `events.`), and `build_packaging/sam-backend.spec`.
- Updated `tests/providers/test_resource_manager_reproducibility_9rc1.py` (`clean_clone` copy list includes `events` and `bootstrap`).

## 5. Repository Diff State

- **Working tree vs `HEAD`:** `268 files changed, 5842 insertions(+), 37576 deletions(-)`
- **Pre-staged owner index (`scratch/chrome_profile/`):** `507 files changed, 52428 deletions(-)` preserved untouched (`0` tracked files under `scratch/chrome_profile/`)
- **`git diff --check`:** Only 3 pre-existing blank-line warnings outside `9R-C6` edits (`tests/hardening/test_oct13_defect_regressions.py:339`, `tests/hardening/test_pending_interaction_routing.py:287`, `tests/workflows/test_orchestration_reliability.py:217`).
