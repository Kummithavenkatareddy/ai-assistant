# Phase 9R-C1 — Architecture Safeguards & Canonical Authority Guardrails (`05_ARCHITECTURE_SAFEGUARDS_REPORT.md`)

**Date:** 2026-11-26  
**Enforcement Suite:** [`tests/architecture/test_architecture_rules.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py)  
**Scope Reached:** **457** non-test first-party Python files across all canonical & legacy top-level packages (`contracts`, `core`, `execution`, `security`, `persistence`, `providers`, `capabilities`, `orchestration`, `workflows`, `memory`, `pipelines`, `services`, `server`, `config`, `logs`, `scripts`, `tools`, `utils`, `infrastructure`, `build_packaging`, and `main.py`).

---

## 1. Enforced AST Architecture Rules

| Guardrail Test Function | Rule Enforced | Mode |
|---|---|---|
| `test_no_legacy_root_packages_exist` | Prevents reintroduction of removed root packages (`actions`, `brain`, `ai`, `assistant`, etc.) | Fail closed |
| `test_no_legacy_package_imports_in_production` | Rejects imports from removed legacy root packages | Fail closed |
| `test_dependency_direction_providers_do_not_import_orchestration` | Blocks `providers/` -> `orchestration` / `workflows` imports | Fail closed |
| `test_dependency_direction_contracts_are_runtime_neutral` | Blocks top-level runtime imports inside `contracts/` | Fail closed |
| `test_no_unauthorized_legacy_imports_in_production_ast` | AST visitor inspection (top-level, local/in-function, conditional, relative, and `TYPE_CHECKING`) banning ANY new import of the 16 retirement modules outside `REVIEWED_LEGACY_IMPORT_ALLOWLIST` | Fail closed |
| `test_no_models_resource_manager_references_anywhere` | Enforces 0 references to git-ignored `models.resource_manager` across non-test code and `tests/` | Fail closed |
| `test_security_boundary_purity_ast` | Blocks `execution.*`, `subprocess`, `uiautomation`, and `pyautogui` imports in `security/` outside the reviewed `approval_manager` recovery helper | Fail closed |
| `test_persistence_no_hardcoded_db_paths_in_code_ast` | Rejects non-docstring `database/{memory,contacts,sam_core}.db` literals outside `persistence/database.py` | Fail closed |
| `test_basetool_subclasses_do_not_introduce_new_execute_overrides` | Prevents new `BaseTool.execute` overrides bypassing `_do_execute` outside `REVIEWED_BASETOOL_EXECUTE_OVERRIDES` (26 existing classes) | Fail closed |
| `test_dependency_cycle_scc_baseline_does_not_grow` | Tarjan SCC check locking runtime dependency cycles to <= 3 SCCs (1 giant legacy+runtime cluster <= 118 nodes + 2 driver/verifier pairs) | Fail closed |

---

## 2. Narrow Reviewed Legacy Allowlist Inventory

Across 457 non-test first-party files, static AST scanning (`analyze_ast_9rc1`) found **80** AST import edges targeting retirement modules:
- **Active Production / Bridge Files (`15` unique `(file, module)` pairs):** Restricted strictly to deferred `9R-C2` adapter helpers (`core/agent_pool.py`, `core/confirmation_manager.py:572`, `core/conversation_manager.py:119,1198`, `core/conversation_task_router.py:1244,1500`, `core/integration/runtime.py`, `core/orchestrator.py:38,1788,1943`, `core/planner/planner.py:230`, `providers/llm/gemini_client.py:146`, `services/assistant_manager.py:9,10,716`).
- **Legacy Modules Importing Legacy Peers (`18` pairs):** Confined to retired files (`core/coordinator/*`, `core/harness/*`, `core/intent_router.py`, `core/task_scheduler.py`, `core/workflow_engine.py`, `core/workflow_planner.py`).
- **Legacy Validation / Hardware Scripts (`16` pairs):** Confined to `scripts/` (`9R-C2` / `9R-C9` retirement targets).

Any new import outside these exact reviewed pairs immediately fails CI/pytest architecture verification.
