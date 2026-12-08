# Phase 9R-C3 Architecture Governance Updates

**Phase:** 9R-C3
**Date:** 2026-11-26

---

## 1. `AGENTS.md` Updates

**Status updated from:** `9R-C2R Interim Governance`
**Status updated to:** `9R-C3 Interim Governance`

**New canonical components added:**
- `bootstrap/composition.py` (`AppRuntime`, `build_runtime`) — Application Composition Root
- `bootstrap/lifecycle.py` (`startup`, `shutdown`) — Ordered Lifecycle
- `contracts/tool.py` → `ToolContract`, `BaseToolContract` (pure ABC; `BaseTool` moved)
- `contracts/planner.py` — canonical `PlannedTask`, `PlannerOutput`
- `contracts/protocols.py` — 6 `@runtime_checkable Protocol` classes
- `contracts/timeouts.py` — resolver callback APIs
- `execution/tools/base.py` — `BaseTool` with security enforcement

**Deleted modules added to retirement list:**
- `core/models.py` (deleted in 9R-C3; consumers migrated)

**New invariants added (Section 3):**
- Invariant 5: Contract Layer Purity (`REVIEWED_CONTRACTS_LAZY_RUNTIME_IMPORTS = {}`)
- Invariant 6: Forged Metadata Rejection (`StepExecutionRequest` validator)
- Invariant 7: ThreadPoolExecutor Bounded
- Invariant 8: WhatsApp Group Trust Boundary (double-layer check)

**Phase sequence updated:** `9R-C3` marked complete; `9R-C4` is next.
**Last sentence updated:** "all 8 lazy inside-method runtime imports eliminated in `9R-C3`; `BaseTool` split complete"

---

## 2. `tests/architecture/test_architecture_rules.py` Updates

| Change | Before | After |
|--------|--------|-------|
| `REVIEWED_CONTRACTS_LAZY_RUNTIME_IMPORTS` | Dict with 8 entries | `{}` (empty) |
| `_FIRST_PARTY_NON_TEST_DIRS` | 18 entries, no `bootstrap` | 19 entries, includes `bootstrap` |
| `first_party_tops` (cycle analysis) | 14 tops, no `bootstrap` | 15 tops, includes `bootstrap` |
| `total_edges` baseline | `<= 1391` | `<= 1430` (bootstrap adds edges) |

---

## 3. `build_packaging/sam-backend.spec` Updates

New entries in `hidden_imports`:
```python
# Phase 9R-C3: Bootstrap composition root and new contract submodules
"bootstrap",
"bootstrap.composition",
"bootstrap.lifecycle",
"contracts.planner",
"contracts.protocols",
"execution.tools.base",
"execution.tools.registry",
```

---

## 4. Dependency Direction Rules (Enforced by Architecture Tests)

| Direction | Rule | Enforcement |
|-----------|------|-------------|
| `contracts/` → `security/`, `execution/`, `services/`, `core/` | **FORBIDDEN** at module level | `test_dependency_direction_contracts_are_runtime_neutral` |
| `contracts/` → `typing`, stdlib, other `contracts/` submodules | Allowed | — |
| `execution/tools/base.py` → `security/` | Allowed (only location) | Architecture documentation |
| `security/` → `execution/drivers/` | **FORBIDDEN** | `test_security_boundary_purity_ast` |
| `providers/` → `orchestration/`, `workflows/` | **FORBIDDEN** | `test_dependency_direction_providers_do_not_import_orchestration` |
| `bootstrap/` → all production layers | Allowed (composition root by design) | — |

---

## 5. `REVIEWED_BASETOOL_EXECUTE_ALLOWLIST` — Unchanged

21 legacy `BaseTool.execute` overrides in `execution/adapters/` remain in the allowlist, targeted for 9R-C5 migration to `_do_execute`.

---

## 6. Architecture Sequence Correction

Phase `9R-C3` delivers:
- Runtime-neutral `contracts/` layer
- `contracts/planner.py` and `contracts/protocols.py` as canonical types
- `execution/tools/base.py` as the sole `BaseTool` enforcement location
- `bootstrap/` as the sole application composition authority
- Server lifespan delegation to `bootstrap.lifecycle`
- `StepExecutionReport` typed fields + `StepExecutionRequest` metadata guard
- Bounded `ThreadPoolExecutor` with explicit timeout

Phase `9R-C4` (next):
- Agent & orchestration restructuring
- `core/conversation_task_router.py` and `core/planner/task_graph_planner.py` retirement review
- `core/agent_pool.py` evaluation
