# SAM Phase 9R-C2R — Architecture Governance & Deferred Inventory Report

**Scope:** Work Package `WP7` (`AGENTS.md`, `test_architecture_rules.py`, AST & Dependency Ceilings)

---

## 1. Governance Updates Executed

### 1.1 Root `AGENTS.md`
Updated [AGENTS.md](file:///c:/Users/kvred/projects/ai-assistant/AGENTS.md) to reflect exact **Phase `9R-C2R`** interim repository paths and governance rules:
- Documented canonical execution flow (`UnifiedInputPipeline -> MainAgent -> Orchestrator -> PlannerAgent -> TaskStateStore -> DeterministicScheduler -> PydanticAIExecutionAgent -> AgentHarness.execute_assigned_step -> ToolCallingLayer -> BaseTool.execute -> _do_execute -> VerifierAgent`).
- Recorded session-scoped `PipelineRoutingRecord` telemetry in `core/unified_input_pipeline.py` decoupled from `core/conversation_task_router.py`.
- Clarified active deferrals: `core/agent_pool.py` (for `Orchestrator.get_agents_panel_state()`), `core/conversation_task_router.py` / `core/planner/task_graph_planner.py` (`9R-C4` review), `21` legacy `BaseTool.execute` overrides (`9R-C5`), and `8` lazy inside-method runtime imports in `contracts/` (`9R-C3`).
- Documented `tests/conftest.py` offline isolation invariants under `TESTING=1`.

### 1.2 `tests/architecture/test_architecture_rules.py`
Updated [test_architecture_rules.py](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py) with explicit reviewed deferral allowlists and stale-entry enforcement:

1. **`REVIEWED_BASETOOL_EXECUTE_ALLOWLIST` (`21` overrides targeted for `9R-C5`):** Enforces that no new `BaseTool.execute` overrides appear outside the reviewed 21 legacy adapter overrides, and fails if stale entries remain unremoved after future cleanup.
2. **`REVIEWED_CONTRACTS_LAZY_RUNTIME_IMPORTS` (`8` lazy inside-method imports targeted for `9R-C3`):** Enforces `0` top-level runtime imports inside `contracts/` while explicitly tracking the 8 deferred lazy method-body imports until `BaseTool` split in `9R-C3`.
3. **Anti-Resurrection & Dependency Ceilings (Measured Post-`9R-C2R` Edits):**

| Structural Guard | `9R-C2` Ceiling | `9R-C2R` Measured | Status |
|---|---:|---:|---|
| Non-test Python modules (`_iter_first_party_non_test_py`) | 419 | **419** | ✅ Pass |
| First-party internal import edges | ≤ 1,391 | **1,390** | ✅ Pass (-1 edge) |
| Retired legacy AST hits (`LEGACY_HITS`) | 0 | **0** | ✅ Pass |
| Retired files on disk (`RETIRED_LEGACY_FILES`) | 0 | **0** | ✅ Pass |
| `BaseTool.execute` overrides | ≤ 25 | **21** | ✅ Pass |
| `contracts/` top-level runtime imports | 0 | **0** | ✅ Pass |
| `contracts/` lazy runtime imports (allowlisted for `9R-C3`) | 8 | **8** | ✅ Pass |
| Strongly Connected Components (SCCs) | ≤ 3 (max ≤ 105) | **≤ 3 (max ≤ 105)** | ✅ Pass |

---

## 2. Explicit Handoff & Deferred Inventory for `9R-C3`+

| Phase | Deferred Item | Location |
|---|---|---|
| `9R-C3` | Split `BaseTool` / remove `8` lazy inside-method runtime imports in `contracts/` | `contracts/tool.py`, `contracts/` |
| `9R-C4` | Review retirement/consolidation of `core/conversation_task_router.py` & `core/planner/task_graph_planner.py`; `core/agent_pool.py` boundary | `core/` |
| `9R-C5` | Migrate remaining `21` legacy `BaseTool.execute` overrides to `_do_execute`; harden security & persistence boundaries | `execution/adapters/`, `contracts/tool.py` |
| `9R-C3`–`9R-C8` | Decompose remaining `SCC(105)` cluster & `SCC(2)` driver pairs (`spotify`, `whatsapp`) per approved boundary plan | `core/`, `execution/`, `services/` |
