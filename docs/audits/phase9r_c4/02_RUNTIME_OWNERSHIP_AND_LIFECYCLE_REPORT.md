# Runtime Ownership, Dependency Injection & Lifecycle Report

**Phase:** 9R-C4 (Wave `9R-C4.0`)  
**Key Files:** [bootstrap/composition.py](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/composition.py), [bootstrap/lifecycle.py](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/lifecycle.py), [contracts/timeouts.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/timeouts.py), [services/config_manager.py](file:///c:/Users/kvred/projects/ai-assistant/services/config_manager.py), [services/assistant_manager.py](file:///c:/Users/kvred/projects/ai-assistant/services/assistant_manager.py), [server/app.py](file:///c:/Users/kvred/projects/ai-assistant/server/app.py)

---

## 1. Composition Root & Strict Construction Order

`bootstrap/composition.py` (`260+` LOC) is the single authoritative runtime composition root:

1. **Config:** `ConfigManager(config_dir=..., register_global_timeout_resolver=not isolated)`
2. **Persistence:** `TaskStateStore` bound explicitly to `db_path` (isolated when `isolated=True`)
3. **Security:** `CapabilitySigner` -> `ApprovalManager` bound to `task_store.db_path`
4. **Tools:** `ToolRegistry` -> `ToolCallingLayer`
5. **Agents (`agents/`):** `MainAgent`, `PydanticAIPlannerAgent`, `ExecutionAgent`, `VerifierAgent`
6. **Scheduler:** `DeterministicScheduler(..., execution_agent=..., verifier_agent=..., task_store=...)`
7. **Orchestrator:** `Orchestrator(scheduler=..., task_store=..., planner_agent=..., execution_agent=..., verifier_agent=..., approval_manager=...)`
8. **Ingress:** `UnifiedInputPipeline(orchestrator=..., main_agent=..., task_store=..., approval_manager=...)`

Partial failure at any stage invokes `_cleanup_partial_build(scheduler)` and leaves global singletons untouched.

---

## 2. Isolated Multi-Runtime & Timeout Resolver Scoping

- `build_runtime(isolated=True, db_path=...)` constructs independent component graphs with zero global singleton mutation.
- [contracts/timeouts.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/timeouts.py) provides `timeout_resolver_scope()` (`ContextVar`), allowing per-runtime timeout resolution without mutating process-wide globals.

---

## 3. Startup, Shutdown & Restart Semantics

- `startup()` in [bootstrap/lifecycle.py](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/lifecycle.py) is idempotent while an active non-shutdown runtime exists; after `shutdown()`, a subsequent `startup()` discards the stopped runtime (`is_shutdown == True`) and rebuilds a fresh runtime & scheduler cleanly.
- `shutdown()` stops `DeterministicScheduler`, resets `BoundedAgentCallRunner`, marks the runtime shut down, and clears `set_runtime(None)`, `reset_orchestrator()`, and `reset_unified_pipeline()` for non-isolated runtimes.
- `server/app.py:lifespan` calls `await startup(adopt_existing=True)` so normal backend startup constructs a fresh `AppRuntime`, while in-process test fixtures that pre-seed custom `ToolRegistry`/`ApprovalManager`/`Orchestrator` before entering `TestClient(create_app())` retain consistent `process_instance_id` bindings and custom tool adapters without bypassing crash recovery against stale external processes.

---

## 4. Lazy `AssistantManager` Initialization

- [services/assistant_manager.py](file:///c:/Users/kvred/projects/ai-assistant/services/assistant_manager.py) replaced eager module-level `assistant = get_assistant_manager()` with PEP 562 `__getattr__("assistant")` and `reset_assistant_manager()`.
- Importing `services.assistant_manager` in a fresh Python subprocess creates zero audio/TTS/runtime threads or DB connections.

---

## 5. Verification Evidence

- [tests/runtime/test_phase9r_c4_runtime_ownership.py](file:///c:/Users/kvred/projects/ai-assistant/tests/runtime/test_phase9r_c4_runtime_ownership.py) (`4/4` passed): subprocess lazy import check, idempotent startup & post-shutdown rebuild, partial failure rollback, and two concurrent isolated runtimes.
- [tests/runtime/test_phase9r_c3_bootstrap.py](file:///c:/Users/kvred/projects/ai-assistant/tests/runtime/test_phase9r_c3_bootstrap.py), [tests/execution/test_phase9_recovery.py](file:///c:/Users/kvred/projects/ai-assistant/tests/execution/test_phase9_recovery.py), and [tests/security/test_trusted_approvals_subphase_b.py](file:///c:/Users/kvred/projects/ai-assistant/tests/security/test_trusted_approvals_subphase_b.py) all pass in the full `1,836`-test offline run.
