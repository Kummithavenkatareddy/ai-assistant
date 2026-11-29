# Phase 9R-C5 Implementation Report

**Phase:** 9R-C5 — Canonical Execution, Trusted Security Boundary, Persistence Ownership & Schema Migration Consolidation  
**Branch / Historical Base Commit:** `agents-hardening` (`33e50d47c2adc95a9a0c6349118d19cc6cd5125f`)  
**Date:** 2026-11-27  
**Status:** Complete & Verified (**1,859 passed, 0 failed, 0 errors, 0 skipped, 2 deselected** in full offline pytest sweep; **27/27 scenarios passed** in guarded probe with `PROD_DB_TOUCHES=0`, `LIVE_LLM_CALLS=0`; **55 passed** frontend tests + clean `tsc && vite build`)

---

## 1. Objectives & Implementation Summary

Phase `9R-C5` executed in eight controlled waves (`9R-C5.0` through `9R-C5.7`):

1. **Wave `9R-C5.0` — Repository Integrity, Browser-Profile Reconciliation & Runtime Hardening:**
   - Reconciled `scratch/chrome_profile/` tracking discrepancy (`507` tracked paths in `HEAD` at `5f727d0` and in the current Git index; `.gitignore:50` ignores untracked paths only; `529` files on disk untouched). Preserved Git history/index untouched pending explicit authorization for `git rm -r --cached -- scratch/chrome_profile/`.
   - Reproduced `1,836`-test offline baseline cleanly (`1,836 passed, 2 deselected`) in `scratch/pytest_9rc5_baseline.xml`.
   - Fixed `ContextVar` propagation inside [BoundedAgentCallRunner.run_sync](file:///c:/Users/kvred/projects/ai-assistant/agents/_concurrency.py) using `contextvars.copy_context()` (`ctx.run`), preserving `timeout_resolver_scope()` inside worker threads.
   - Fixed [bootstrap/lifecycle.py](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/lifecycle.py) `shutdown()` so tearing down an `isolated=True` `AppRuntime` no longer shuts down the global `BoundedAgentCallRunner` used by sibling active runtimes, and closes isolated SQLite connections via `close_connections_for_path()`.

2. **Wave `9R-C5.1` — Canonical Execution Infrastructure (`execution/`):**
   - Relocated execution resource locking and desktop focus ownership from `core/resources/*` into [execution/resources/](file:///c:/Users/kvred/projects/ai-assistant/execution/resources/__init__.py) (`resource.py`, `errors.py`, `lock_manager.py`, `resource_manager.py`, `desktop_focus.py`), converting `core/resources/*.py` to zero-logic class-identity compatibility shims.
   - Relocated `AgentHarness` from `core/agent_harness.py` into [execution/harness.py](file:///c:/Users/kvred/projects/ai-assistant/execution/harness.py), breaking an eager circular import in [core/__init__.py](file:///c:/Users/kvred/projects/ai-assistant/core/__init__.py) via PEP 562 `__getattr__`, updating production callers (`agents/execution_agent.py`, `execution/tools/calling_layer.py`, `orchestration/scheduling/scheduler.py`, `core/deadline_manager.py`), and converting `core/agent_harness.py` into a thin class-identity compatibility shim.

3. **Wave `9R-C5.2` — Mandatory `BaseTool.execute` Template Migration (`21 -> 0` Overrides):**
   - Migrated all `21` grandfathered `BaseTool.execute()` adapter overrides across `execution/adapters/{antigravity,browser,desktop,spotify,vscode,weather,whatsapp}.py` into `_do_execute()`.
   - Strengthened [BaseTool.__init_subclass__](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/base.py) to raise `TypeError` fail-closed if any subclass defines both `execute` and `_do_execute`.
   - Emptied `REVIEWED_BASETOOL_EXECUTE_ALLOWLIST = {}` in [test_architecture_rules.py](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py).

4. **Wave `9R-C5.3` — Trusted Security Boundary Decoupling & Verification:**
   - Removed the remaining `execution.tools.registry` and `execution.tools.builtins` imports from [ApprovalManager](file:///c:/Users/kvred/projects/ai-assistant/security/approval_manager.py) via a runtime-registered defaults callback (`register_tool_defaults_resolver` / `get_tool_defaults_resolver` + `tool_defaults_resolver` constructor injection), wired automatically by [ToolRegistry](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/registry.py).
   - Emptied `allowed_security_exec_edges = frozenset()` in `test_security_boundary_purity_ast` (`0` security->execution AST edges).
   - Aligned authoritative `_resolved_identity` precedence over `pre_resolved_identity` between [WhatsAppSendMessageTool](file:///c:/Users/kvred/projects/ai-assistant/execution/adapters/whatsapp.py) and [PermissionManager._evaluate_whatsapp_send_policy](file:///c:/Users/kvred/projects/ai-assistant/security/permission_manager.py), adding explicit conflict detection (`CONFIRMATION_REQUIRED` when identity objects disagree on `is_group` or `group_jid`).

5. **Waves `9R-C5.4` & `9R-C5.5` — Canonical Persistence Ownership & Schema Migrations:**
   - Created one canonical SQLite migration framework under [persistence/migrations/](file:///c:/Users/kvred/projects/ai-assistant/persistence/migrations/__init__.py) (`runner.py`, `v001_task_approval_schema.py`, `v002_contacts_schema.py`, `v003_memory_schema.py`) using a shared `schema_migrations` ledger and atomic `BEGIN IMMEDIATE` / `SAVEPOINT` execution.
   - Relocated `TaskStateStore` to [persistence/task_state_store.py](file:///c:/Users/kvred/projects/ai-assistant/persistence/task_state_store.py), updated all `20` primary callers, retained a zero-logic class-identity shim at `core/task_state_store.py`, and delegated `TaskStateStore`, `ApprovalManager`, `ContactDB`, `MemoryManager`, `LayeredMemoryManager`, and `AuthoritativeMemoryStore` schemas to `persistence/migrations/`.
   - Converted `ContactDB._conn()` in [contacts_db.py](file:///c:/Users/kvred/projects/ai-assistant/execution/drivers/whatsapp/contacts_db.py) to a context-managed `open_sqlite_connection` wrapper closing file handles deterministically while preserving `:memory:` lifetime.

6. **Wave `9R-C5.6` — Lossless `episodic_memories` vs `task_episode_strategies` Resolution:**
   - Kept `episodic_memories` dedicated to user-activity history (`MemoryManager` / `EpisodicMemoryManager`) and moved `LayeredMemoryManager` task-execution strategy episodes to **`task_episode_strategies`**.
   - Implemented lossless historical row migration in [v003_memory_schema.py](file:///c:/Users/kvred/projects/ai-assistant/persistence/migrations/v003_memory_schema.py) with row-count verification and fail-closed `SchemaMigrationError` on corrupted/unrecognized `episodic_memories` tables.

7. **Wave `9R-C5.7` — Governance, Architecture Rules & Packaging:**
   - Added `test_dependency_direction_phase9r_c5_boundaries` and `max_scc <= 65` guard to [test_architecture_rules.py](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py) (giant SCC shrank from `105` -> `58` modules in rule scope).
   - Updated [AGENTS.md](file:///c:/Users/kvred/projects/ai-assistant/AGENTS.md) and [build_packaging/sam-backend.spec](file:///c:/Users/kvred/projects/ai-assistant/build_packaging/sam-backend.spec) `hiddenimports`.
