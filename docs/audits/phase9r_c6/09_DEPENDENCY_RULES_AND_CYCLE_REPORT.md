# Phase 9R-C6: Dependency Rules, Packaging & Cycle Analysis Report

**Phase:** `9R-C6`  
**Governance & Rules:** `AGENTS.md`, `tests/architecture/test_architecture_rules.py`, `build_packaging/sam-backend.spec`

---

## 1. Architecture Guardrails Added (`tests/architecture/test_architecture_rules.py`)

- Added `"events"` to `_FIRST_PARTY_NON_TEST_DIRS`, `CANONICAL_PROD_DIRS`, and `first_party_tops`.
- Added `"events."` alongside `"contracts."` and `"bootstrap."` inside `forbidden_cycle_prefixes` in `test_dependency_cycle_scc_baseline_does_not_grow()`, guaranteeing that the canonical events package remains **strictly acyclic**.
- Added `test_dependency_direction_phase9r_c6_boundaries()` enforcing:
  1. `events/` imports zero `orchestration/`, `agents/`, `execution/`, `security/`, `persistence/`, `server/`, `ui/`, `capabilities/`, `workflows/`, `pipelines/`, `services/`, `core/`, `bootstrap/`, or `core.agent_pool` modules.
  2. Unique authoritative `EventBus` class definition (`events/bus.py` only).
  3. Zero non-shim production imports to `core.event_bus`, `core.events`, `core.user_event_stream`, or `core.agent_pool`.
  4. `server/ws.py` performs zero `.record_task_event()` or `.persist_lifecycle_event()` mutations.

## 2. Updated AST Import & SCC Metrics (`scratch/metrics_9rc6.json`)

| Scope | Modules | Directed Internal Edges | SCC Count | Cycle Modules | Largest SCC | `events.*` in Cycles |
|---|---:|---:|---:|---:|---:|---:|
| **Full Scope** (all first-party non-test dirs + `main`) | 475 | 1620 | 5 | 132 | 122 | 0 |
| **Rule Scope** (`_FIRST_PARTY_NON_TEST_DIRS` core/runtime dirs) | 374 | 1204 | 6 | 75 | 58 | 0 |

Rule-scope largest SCC remains **58** (well within the `9R-C5` ceiling of `<= 65`), and every `events/` and `contracts/events.py` module has **0 cycle participation**.

## 3. Packaging (`build_packaging/sam-backend.spec`)

Added hidden imports for frozen PyInstaller sidecar bundling:
- `events`, `events.bus`, `events.state`, `events.user_stream`, `events.telemetry`, `events.projections`, `events.projections.tasks`, `events.projections.agents`, `events.projections.runtime`
- `contracts.events`, `contracts.action_result`, `contracts.schemas`
- Legacy shim modules (`core.events`, `core.user_event_stream`, `core.event_bus`) retained until `9R-C9` shim removal.
