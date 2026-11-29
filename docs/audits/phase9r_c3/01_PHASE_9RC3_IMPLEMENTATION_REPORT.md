# Phase 9R-C3 Implementation Report

**Phase:** 9R-C3 — Canonical Runtime-Neutral Contracts, Dependency Inversion & Application Composition Root
**Branch:** agents-hardening
**Date:** 2026-11-26
**Status:** Complete & Verified (Full offline regression: 1,814 passed, 0 failed)

---

## 1. Scope

Phase 9R-C3 implemented seven work packages (WP1–WP7) targeting:

1. Contract layer purity — eliminate all runtime imports from `contracts/`
2. `BaseTool` split — move enforcement logic from `contracts/tool.py` to `execution/tools/base.py`
3. `StepExecutionReport` hardening — typed fields replacing metadata smuggling
4. `StepExecutionRequest` metadata guard — reject caller-forged verification keys
5. Singleton injection APIs — testable composition seams on all canonical singletons
6. Application composition root — `bootstrap/` package as sole wiring authority
7. Security boundary hardening — WhatsApp group_jid trust boundary enforcement

---

## 2. Work Package Outcomes

### WP1 — `core/models.py` Deletion

**Objective:** Eliminate `core/models.py` by migrating all consumers to `contracts.action_result` and `contracts.schemas`.

**Changes:**
- Migrated 21 `from core.models import ...` consumers across `capabilities/browser/`, `execution/drivers/`, `execution/adapters/`.
- Deleted `core/models.py` (file confirmed absent via `Test-Path`).
- `contracts/schemas.py`: Added `should_retry(self, result: Any) -> bool` method to `RetryPolicy`.

**Verification:** `git grep "core\.models"` returns only 1 comment hit in `contracts/action_result.py` docstring.

### WP2 — Eliminate All 8 Lazy Runtime Imports from `contracts/`

**Objective:** Remove all `TYPE_CHECKING` → `core.*` imports and lazy inside-method imports from `contracts/`.

**Changes (8 imports eliminated):**

| File | Removed Import | Replacement |
|------|---------------|-------------|
| `contracts/agents/planning.py` | `core.planner.schemas.PlannerOutput` (lazy in method) | `contracts.planner.PlannerOutput` |
| `contracts/agents/planning.py` | `core.planner.schemas.PlannedTask` (lazy in method) | `contracts.planner.PlannedTask` |
| `contracts/timeouts.py` | `services.config_manager.ConfigManager` (lazy) | Resolver callback pattern |
| `contracts/tool.py` | `security.approval_manager.SecurityViolationError` | Moved to `execution/tools/base.py` |
| `contracts/tool.py` | `security.capability.MissingExecutionCapabilityError` | Moved to `execution/tools/base.py` |
| `contracts/tool.py` | `security.capability.get_capability_signer` | Moved to `execution/tools/base.py` |
| `contracts/tool.py` | `security.approval_manager.canonicalize_arguments` | Moved to `execution/tools/base.py` |
| `contracts/tool.py` | `security.approval_manager.compute_payload_sha256` | Moved to `execution/tools/base.py` |

**New files:**
- `contracts/planner.py` — canonical `PlannedTask`, `PlannerOutput` dataclasses; `core/planner/schemas.py` becomes a thin re-export.
- `contracts/protocols.py` — 6 `@runtime_checkable Protocol` classes replacing all `TYPE_CHECKING` → `core.*` imports in `contracts/agents/*.py` and `contracts/action_schema.py`.

**Updated:**
- `contracts/agents/coordinator.py`, `executor.py`, `planner.py`, `verifier.py` — all `TYPE_CHECKING` blocks removed; protocol types used.
- `contracts/action_schema.py` — `CancellationTokenProtocol` replaces `CancellationToken`.
- `contracts/timeouts.py` — resolver callback (`set_user_response_timeout_resolver`, `get_user_response_timeout_resolver`).
- `services/config_manager.py` — registers resolver in `__init__` via `weakref`.
- `contracts/__init__.py` — updated exports.

**Architecture rules:** `REVIEWED_CONTRACTS_LAZY_RUNTIME_IMPORTS = {}` (zeroed in `test_architecture_rules.py`).

### WP3 — `BaseTool` Split

**Objective:** `contracts/tool.py` becomes a pure ABC; security enforcement moves to `execution/tools/base.py`.

**Changes:**
- **Rewrote `contracts/tool.py`**: `ToolContract` (pure ABC, no security imports) + `BaseToolContract = ToolContract` alias.
- **Created `execution/tools/base.py`**: `BaseTool(ToolContract)` with full security enforcement (`__init_subclass__`, `execute()` template, capability/confirmation/reservation/consumption logic importing from `security.*`).
- **Migrated 13 production import sites** (`execution/adapters/*`, `execution/agents/execution_agent.py`, `execution/tools/calling_layer.py`, `execution/tools/registry.py`) from `contracts.tool` → `execution.tools.base`.
- **Migrated 22 test import sites** across `tests/architecture/`, `tests/contracts/`, `tests/execution/`, `tests/hardening/test_phase9r_c2r_hardening.py`, `tests/planning/`, `tests/security/`.
- **Lazy factory export (`execution/tools/__init__.py`)**: Converted eager `execution.tools.builtins` import into PEP 562 `__getattr__` lazy resolution for `create_default_tool_registry` and `build_default_registry`, preventing circular initialization when adapters import `execution.tools.base`.

**Verified:** `issubclass(BaseTool, ToolContract)` = True; `contracts/tool.py` has zero `security.*` or `execution.*` imports.

### WP4 — `StepExecutionReport` Hardening

**Objective:** Replace metadata smuggling with typed fields; guard `StepExecutionRequest.metadata`.

**Changes to `contracts/agents/execution.py`:**
- Added `reject_untrusted_verification_metadata` validator on `StepExecutionRequest.metadata` rejecting keys: `{bypass_approval, confirmed, _confirmed, approved, is_confirmed, tool_verified, tool_reported_verified}`.
- Added typed fields to `StepExecutionReport`: `tool_reported_verified: bool = False`, `tool_summary: Optional[str] = None`.
- `to_action_result()` uses typed fields; `from_action_result()` strips metadata smuggling keys and sets typed fields.

**Changes to `execution/agents/execution_agent.py`:**
- Bounded `ThreadPoolExecutor` with explicit `future.result(timeout=timeout_s)` and `cancel_futures=True` on `TimeoutError`.
- Updated success path to set typed fields instead of `success_meta["tool_verified"]`.

### WP5 — Singleton Injection APIs

**Objective:** Add `set_*` APIs to all canonical singletons for testable composition.

**Changes:**
- `core/orchestrator.py`: Added `set_orchestrator()`.
- `core/unified_input_pipeline.py`: Added `set_unified_pipeline()`, `reset_unified_pipeline()`.
- `execution/tools/registry.py`: Added `set_tool_registry()`.
- `execution/tools/calling_layer.py`: Added `set_tool_calling_layer()`.
- `execution/agents/planner_agent.py`: Added `get_planner_agent()`, `set_planner_agent()`, `reset_planner_agent()`.

### WP6 — Application Composition Root (`bootstrap/`)

**Objective:** Create a single authoritative wiring module.

**New files:**
- `bootstrap/__init__.py` — public API re-export.
- `bootstrap/composition.py` — `AppRuntime` dataclass + `build_runtime()` (strict dependency order: Config → Persistence → Security → Tools → Orchestrator → Pipeline) + `get_runtime()`, `set_runtime()`, `reset_runtime()`.
- `bootstrap/lifecycle.py` — `startup()` (async, fail-closed security sweep) + `shutdown()` (non-blocking scheduler teardown).

**Updated:** `server/app.py` lifespan now delegates to `bootstrap.lifecycle.startup()` / `shutdown()`.

### WP7 — Security Boundary Hardening

**Objective:** Harden WhatsApp group_jid trust boundary.

**Changes:**
- `security/permission_manager.py`: Added `has_group_jid = bool(str(params.get("group_jid") or "").strip())` check; triggers `CONFIRMATION_REQUIRED` when caller supplies `group_jid`.
- `execution/adapters/whatsapp.py` `evaluate_dynamic_risk()`: Checks `resolved_obj.group_jid` and `resolved_obj.is_group` from canonically resolved identity, not only raw caller params.

---

## 3. Files Created / Modified Summary

| Category | Action | Count |
|----------|--------|-------|
| New production files | bootstrap/__init__.py, bootstrap/composition.py, bootstrap/lifecycle.py, contracts/planner.py, contracts/protocols.py, execution/tools/base.py | 6 |
| Deleted production files | core/models.py | 1 |
| Rewritten files | contracts/tool.py, core/planner/schemas.py | 2 |
| Updated production files | 40+ across contracts/, execution/, services/, security/, server/, core/ | 40+ |
| Updated test files | 21 BaseTool imports, architecture rules | 22+ |
| New test files | `tests/contracts/test_phase9r_c3_contract_neutrality.py`, `tests/security/test_phase9r_c3_whatsapp_group_jid.py`, `tests/runtime/test_phase9r_c3_bootstrap.py` | 3 |
| New deliverable reports | docs/audits/phase9r_c3/ 01-10 | 10 |

---

## 4. Test Results (Post-Final Edit)

- **Full offline backend pytest (`--junitxml=scratch/pytest_9rc3_full.xml`):** **1,814 passed, 0 failed, 0 errors, 0 skipped, 2 deselected** (`1158.33s`)
- **Architecture rules (`tests/architecture/test_architecture_rules.py`):** **11 passed**
- **New contract neutrality tests (`tests/contracts/test_phase9r_c3_contract_neutrality.py`):** **16 passed**
- **New group_jid security tests (`tests/security/test_phase9r_c3_whatsapp_group_jid.py`):** **5 passed**
- **New bootstrap tests (`tests/runtime/test_phase9r_c3_bootstrap.py`):** **6 passed**
- **Frontend (`vitest` + `tsc && vite build`):** **55 passed (9 files), build exit 0**
- **Guarded probe (`scratch/run_probe_9rc3.py`):** **9/9 scenarios passed (`SQLITE_CONNECT_COUNT=7`, `PROD_DB_TOUCHES=0`, `LIVE_LLM_CALLS=0`)**

---

## 5. Architecture Governance Updates

- `REVIEWED_CONTRACTS_LAZY_RUNTIME_IMPORTS = {}` (zeroed).
- `_FIRST_PARTY_NON_TEST_DIRS` and `first_party_tops` include `bootstrap`.
- Edge baseline updated to `<= 1430` (measured `1,412` edges across `424` non-test modules; was `1,390` across `419` in 9R-C2R).
- `AGENTS.md` updated to Phase 9R-C3 governance status.
- `build_packaging/sam-backend.spec` hiddenimports updated with 7 new entries.
