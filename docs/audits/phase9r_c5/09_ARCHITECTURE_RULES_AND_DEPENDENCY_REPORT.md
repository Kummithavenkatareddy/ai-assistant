# Phase 9R-C5 Architecture Rules & Dependency Report

**Phase:** 9R-C5.7  

---

## 1. Normalized Static Dependency & SCC Telemetry

Measured directly via AST scanner in [tests/architecture/test_architecture_rules.py](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py) (`scratch/metrics_9rc5.json`):

| Metric Scope | Baseline (Start of 9R-C5) | Post 9R-C5 | Delta / Notes |
| --- | --- | --- | --- |
| Full 18-Dir Non-Test Modules (`_FIRST_PARTY_NON_TEST_DIRS` + `capabilities`) | `454` total (`22` shims, `432` non-shim) | **`467`** total (`8` strict <=35-LOC shims matching header marker, `459` non-shim) | Added `execution/harness.py`, `execution/resources/*`, `persistence/task_state_store.py`, `persistence/migrations/*` |
| Full 18-Dir Runtime Edges | `1,589` | **`1,506`** | **`-83` runtime edges** |
| Type-Checking / Dynamic Import Calls | `5` / `1` | **`5`** / **`1`** | Unchanged |
| `test_architecture_rules.py` Rule Scope (`first_party_tops`) Edges | — | **`1,411`** | Cleanly below historical complexity |
| Rule Scope SCCs (`>1` module) | Giant SCC = `105` | **`6` SCCs: `[58, 5, 4, 4, 2, 2]`** | Largest SCC **shrank `105 -> 58`** (`max_scc <= 65` guard enforced) |
| Full 18-Dir SCCs (with `capabilities`) | — | **`8` SCCs: `[75, 9, 5, 4, 4, 2, 2, 2]`** | Largest SCC = `75` |
| `security/` -> `execution.*` Edges | `2` allowlisted edges | **`0`** | `allowed_security_exec_edges = frozenset()` |
| `persistence/` Upward Edges | — | **`0`** | Enforced by AST rule |
| Grandfathered `BaseTool.execute` Overrides | `21` | **`0`** | `REVIEWED_BASETOOL_EXECUTE_ALLOWLIST = {}` |

### Why Two Small Sub-SCCs Emerged When the 105-Node Giant SCC Broke Up
Removing `security/approval_manager.py -> execution.tools.{registry,builtins}` and lazy-breaking `core/__init__.py -> execution.harness` fractured the 105-node giant component down to `58` modules, isolating two pre-existing local cycles (`execution.drivers.desktop.{native,router,uia,vision,whatsapp}` and `core.canonical_task <-> execution.{adapters.browser,tools.builtins,tools.registry}`) below size `10`. Both are explicitly documented in `expected_small` alongside the new `max_scc <= 65` ceiling check.

---

## 2. New Architecture Rule Guardrails Enforced

Added `test_dependency_direction_phase9r_c5_boundaries()` in [tests/architecture/test_architecture_rules.py](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py):
1. `persistence/` must never import `agents/`, `orchestration/`, `workflows/`, `server/`, `ui/`, `pipelines/`, `capabilities/`, or `execution/`.
2. Zero `ALTER TABLE` or `PRAGMA table_info` schema migration statements outside `persistence/migrations/` and `scripts/`.
3. Zero production imports referencing compatibility shims `core.agent_harness`, `core.resources`, or `core.task_state_store` outside shim modules and `scripts/`.
4. Unique top-level class definitions: `AgentHarness` (`execution/harness.py`), `BaseTool` (`execution/tools/base.py`), `TaskStateStore` (`persistence/task_state_store.py`).

Packaging updated in [build_packaging/sam-backend.spec](file:///c:/Users/kvred/projects/ai-assistant/build_packaging/sam-backend.spec) for `execution.harness`, `execution.resources.*`, `persistence.task_state_store`, and `persistence.migrations.*`.
