# Phase 9R-C3 Contract Layer Audit Report

**Phase:** 9R-C3
**Date:** 2026-11-26
**Auditor:** Principal Software Architect (automated via AST analysis)

---

## 1. Objective

Verify that `contracts/` is fully runtime-neutral after Phase 9R-C3 changes:

1. Zero top-level `security/`, `execution/`, `services/`, `core/`, `providers/` imports.
2. Zero unreviewed lazy runtime imports (inside methods, inside class bodies).
3. All 8 previously reviewed lazy imports eliminated.
4. Protocol types structurally match their concrete counterparts.

---

## 2. Pre-9R-C3 Baseline (from Phase 9R-C2R)

| File | Lazy Import | Symbol | Phase |
|------|-------------|--------|-------|
| `contracts/agents/planning.py` | `core.planner.schemas` | `PlannerOutput` | 9R-C3 |
| `contracts/agents/planning.py` | `core.planner.schemas` | `PlannedTask` | 9R-C3 |
| `contracts/timeouts.py` | `services.config_manager` | `ConfigManager` | 9R-C3 |
| `contracts/tool.py` | `security.approval_manager` | `SecurityViolationError` | 9R-C3 |
| `contracts/tool.py` | `security.capability` | `MissingExecutionCapabilityError` | 9R-C3 |
| `contracts/tool.py` | `security.capability` | `get_capability_signer` | 9R-C3 |
| `contracts/tool.py` | `security.approval_manager` | `canonicalize_arguments` | 9R-C3 |
| `contracts/tool.py` | `security.approval_manager` | `compute_payload_sha256` | 9R-C3 |

**Total lazy imports:** 8

---

## 3. Post-9R-C3 State

### 3.1 Top-Level Import Scan

No `contracts/` module has a top-level import from `security`, `execution`, `services`, `core`, or `providers`.

**Verification command:**
```
grep -r "^from security\|^from execution\|^from services\|^from core\|^from providers" contracts/
```
**Result:** No matches.

### 3.2 Lazy Import Elimination

| Former Location | Method | Resolution |
|----------------|--------|------------|
| `contracts/agents/planning.py` | `PlanProposalContract.to_planner_output` | Moved to `contracts/planner.py`; direct import at module level |
| `contracts/timeouts.py` | `get_default_user_response_timeout` | Replaced with `_USER_RESPONSE_TIMEOUT_RESOLVER` callback; `services/config_manager.py` registers via `weakref` |
| `contracts/tool.py` | `BaseTool.execute` | `BaseTool` and all 5 security imports moved to `execution/tools/base.py` |

**`REVIEWED_CONTRACTS_LAZY_RUNTIME_IMPORTS`:** `{}` (empty after 9R-C3)

### 3.3 TYPE_CHECKING Blocks Eliminated

| File | Former TYPE_CHECKING Imports | Replacement |
|------|------------------------------|-------------|
| `contracts/agents/coordinator.py` | `TurnContext`, `SystemEvent`, `CancellationToken` | `contracts.protocols` protocol types |
| `contracts/agents/executor.py` | `TaskProtocol`, `TaskContextProtocol`, `CancellationToken` | `contracts.protocols` protocol types |
| `contracts/agents/planner.py` | `TaskGraphProtocol`, `TaskProtocol`, `TurnContext`, `CancellationToken` | `contracts.protocols` protocol types |
| `contracts/agents/verifier.py` | `TaskProtocol`, `TaskContextProtocol`, `CancellationToken` | `contracts.protocols` protocol types |
| `contracts/action_schema.py` | `CancellationToken` | `CancellationTokenProtocol` |

---

## 4. New Contract Modules

### `contracts/planner.py`

```python
# Runtime-neutral canonical PlannedTask and PlannerOutput dataclasses.
# core/planner/schemas.py re-exports for backward compatibility (class identity preserved).
```

Fields match the previous `core/planner/schemas.py` exactly. `PlannedTask is core.planner.schemas.PlannedTask` = True (class identity test passes).

### `contracts/protocols.py`

| Protocol | Methods / Attributes | Concrete Counterpart |
|----------|---------------------|---------------------|
| `CancellationTokenProtocol` | `is_cancelled: bool`, `cancel(reason)` | `core.cancellation.token.CancellationToken` |
| `TurnContextProtocol` | `session_id: str`, `turn_id: str` | `core.session.context.TurnContext` |
| `TaskContextProtocol` | `task_id`, `session_id`, `turn_id` | task context objects |
| `TaskProtocol` | `task_id`, `goal`, `tool_name`, `tool_args` | task nodes |
| `TaskGraphProtocol` | `graph_id: str` | task graph objects |
| `SystemEventProtocol` | `event_type: Any` | `core.system_events.event.SystemEvent` |

All protocols are `@runtime_checkable`. `isinstance(CancellationToken(), CancellationTokenProtocol)` = True (verified by test).

### `contracts/tool.py` (rewritten)

```python
# Pure ToolContract ABC — zero security imports.
# ToolContract.execute() is @abstractmethod with protocol-typed signature.
# BaseToolContract = ToolContract  (alias for backward compat)
```

---

## 5. Architecture Rules Verification

| Rule | Status |
|------|--------|
| `REVIEWED_CONTRACTS_LAZY_RUNTIME_IMPORTS = {}` | ✅ Zeroed in `test_architecture_rules.py` |
| contracts top-level runtime-neutral check | ✅ passes (no top-level forbidden imports) |
| `contracts/tool.py` has zero security/execution imports (AST verified by test) | ✅ passes |
| `execution/tools/base.BaseTool` subclass of `ToolContract` | ✅ passes |

---

## 6. Conclusion

All 8 reviewed lazy runtime imports have been eliminated from `contracts/`. The contract layer is now fully runtime-neutral. `test_dependency_direction_contracts_are_runtime_neutral` passes with `REVIEWED_CONTRACTS_LAZY_RUNTIME_IMPORTS = {}`.
