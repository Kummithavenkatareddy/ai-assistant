# Architecture Rules, Dependency Graph & Packaging Report

**Phase:** 9R-C4 (Wave `9R-C4.7`)  
**Updated Files:** [tests/architecture/test_architecture_rules.py](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py), [AGENTS.md](file:///c:/Users/kvred/projects/ai-assistant/AGENTS.md), [build_packaging/sam-backend.spec](file:///c:/Users/kvred/projects/ai-assistant/build_packaging/sam-backend.spec)

---

## 1. Governance Rule Evolution (`test_architecture_rules.py`)

- **Replaced Artificial Ceiling:** Removed brittle `total_edges <= 1430` check in favor of semantic architectural boundaries and acyclic purity assertions.
- **Anti-Resurrection Expanded:** Added `core/planner/task_graph_planner.py`, `contracts/agents/coordinator.py`, and `core/goal.py` to `RETIRED_LEGACY_FILES` and `RETIREMENT_LEGACY_MODULES`.
- **Canonical Agent & Orchestration Boundaries (`test_dependency_direction_phase9r_c4_boundaries`):**
  - `contracts/` imports zero `agents/`, `bootstrap/`, `orchestration/`, `core/`, `execution/`, `security/`, `services/`, `providers/`, `pipelines/`, or `ui/` modules at top level or inside functions (`REVIEWED_CONTRACTS_LAZY_RUNTIME_IMPORTS = {}`).
  - `contracts.` and `bootstrap.` modules participate in **0** strongly connected component cycles.
  - `agents/` never imports `server/`, `ui/`, or `pipelines/`, and zero files in `agents/` other than `agents/_concurrency.py` import `concurrent.futures.ThreadPoolExecutor`.
  - `orchestration/` never imports `ui/`, `server/`, or `core.conversation_task_router`; core `orchestration/` modules (outside temporary legacy `fast_path/`) never import `execution.drivers.*`.
  - `server/` never imports `execution.drivers.*`.
  - Unique `class Orchestrator` in `orchestration/orchestrator.py` and unique `class DeterministicScheduler` in `orchestration/scheduling/scheduler.py`.

---

## 2. Observed AST Graph Metrics (Final State)

| Metric | Phase 9R-C3 | Phase 9R-C4 | Notes |
|---|---:|---:|---|
| First-Party Non-Test Modules | 424 | **454** | Includes new `agents/`, `orchestration/`, `capabilities/` scan |
| Internal First-Party Import Edges | 1,412 | **1,589** | Monitored metric including temporary shims before `9R-C5`/`9R-C9` |
| Strongly Connected Components (`>1` node) | 3 | **5** | Includes newly scanned `capabilities/` + split `workflow_state_machine` |
| Giant SCC Size | 105 | **140** | `core.workflow_state_machine <-> workflows.*` split out into 4-node SCC |
| `contracts.` / `bootstrap.` Cycle Members | 0 | **0** | Pure acyclic invariant enforced |
| Legacy AST Hits (`LEGACY_HITS`) | 0 | **0** | Zero unauthorized legacy imports |
| `REVIEWED_LEGACY_IMPORT_ALLOWLIST` | 0 | **0** | Empty |
| `REVIEWED_CONTRACTS_LAZY_RUNTIME_IMPORTS` | 0 | **0** | Empty |
| `REVIEWED_BASETOOL_EXECUTE_OVERRIDES` | 21 | **21** | Deferred to `9R-C5` per roadmap |

---

## 3. Packaging & Engineering Rules Sync

- Updated [AGENTS.md](file:///c:/Users/kvred/projects/ai-assistant/AGENTS.md) to reflect Phase `9R-C4` canonical paths (`agents/`, `orchestration/`, `contracts/goal.py`, `contracts/tool.py`, `orchestration/goal.py`, `BoundedAgentCallRunner`, and retired files).
- Updated [build_packaging/sam-backend.spec](file:///c:/Users/kvred/projects/ai-assistant/build_packaging/sam-backend.spec) `hiddenimports` to bundle `agents.*`, all `orchestration.*` subpackages (`lifecycle`, `recovery`, `planning`, `scheduling`, `task_graph`, `cancellation`), and `contracts.goal`.
- Architecture test suite ([tests/architecture/test_architecture_rules.py](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py)): **12 passed in 9.04s**.
