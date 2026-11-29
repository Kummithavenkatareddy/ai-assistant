# Phase 9R-C1 — Runtime Dependency Cycle Baseline (`06_DEPENDENCY_CYCLE_BASELINE.md`)

**Date:** 2026-11-26  
**Method:** AST runtime import graph construction (excluding `if TYPE_CHECKING:` blocks, third-party packages, tests, and bundled `src-tauri/`) + Tarjan Strongly Connected Components (SCC) across **457** first-party non-test Python files.

---

## 1. Baseline Summary

- **Total Non-Test First-Party Modules Scanned:** **457**
- **Strongly Connected Components (size > 1):** **3**
- **Enforcement Rule:** Enforced in `test_dependency_cycle_scc_baseline_does_not_grow` inside [`tests/architecture/test_architecture_rules.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py).

---

## 2. Exact Baseline Cycle Registry

| SCC ID | Node Count | Modules Participating | Root Architectural Cause | Planned Resolution Batch |
|---|---:|---|---|---|
| **SCC-1** | **2** | `execution.drivers.spotify.controller`, `execution.drivers.spotify.shortcuts` | Mutual helper import between Spotify driver submodules | `9R-C8` (Capabilities extraction) |
| **SCC-2** | **2** | `execution.drivers.whatsapp.driver`, `execution.verification.whatsapp` | Mutual runtime import between WhatsApp driver and verifier | `9R-C8` (Driver/verifier port separation) |
| **SCC-3** | **118** | Core/Execution/Services/Security/Memory/Voice/Legacy bridge graph (`contracts.tool`, `core.orchestrator`, `core.task_scheduler`, `core.executive_agent`, `core.harness.*`, `execution.*`, `security.approval_manager`, `security.filesystem_policy`, `services.action_executor`, `services.assistant_manager`, etc.) | Legacy bridge edges (`orchestrator.py <-> task_state_store`, `confirmation_manager <-> executive_agent`, `tool_calling_layer <-> builtins/adapters`, `approval_manager <-> execution.tools.builtins` recovery) + `TYPE`-adjacent runtime cross-imports | Decompose incrementally across `9R-C2` (legacy removal), `9R-C3` (bootstrap DI), `9R-C4`, `9R-C5`, `9R-C6`, `9R-C7`, `9R-C8` |

---

## 3. Clean Non-Cyclic Subsystems Verified

- `persistence/` (`persistence.database`): **0** cycles (pure leaf utility layer).
- `security.permission_manager` & `security.terminal_policy` & `security.capability`: **0** cycles, **0** `execution.*` driver imports.
- `providers.resource_manager.*`: **0** cycles, **0** upward imports into `orchestration/` or `workflows/`.
