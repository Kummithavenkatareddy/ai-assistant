# Phase 9R-C3 Bootstrap Composition Root Report

**Phase:** 9R-C3
**Date:** 2026-11-26
**Work Package:** WP6

---

## 1. Motivation

Prior to 9R-C3, `server/app.py:lifespan` contained inline startup logic duplicating singleton acquisition in ad-hoc order. No single module owned the responsibility of wiring all canonical singletons. Test harnesses patched globals inconsistently.

---

## 2. Bootstrap Package Structure

```
bootstrap/
├── __init__.py          — public API: AppRuntime, build_runtime, get_runtime, set_runtime, reset_runtime
├── composition.py       — AppRuntime + build_runtime() + singleton registry
└── lifecycle.py         — startup() (async) + shutdown()
```

---

## 3. `bootstrap/composition.py` Design

### `AppRuntime`

Dataclass container for all canonical application-level singletons:

| Field | Type | Source |
|-------|------|--------|
| `config` | `ConfigManager` | `get_config_manager()` |
| `task_store` | `TaskStateStore` | `get_task_state_store()` |
| `capability_signer` | `CapabilitySigner` | `get_capability_signer()` |
| `approval_manager` | `ApprovalManager` | `get_approval_manager()` |
| `orchestrator` | `Orchestrator` | `get_orchestrator()` |
| `tool_registry` | `ToolRegistry` | `create_default_tool_registry()` |
| `tool_calling_layer` | `ToolCallingLayer` | `ToolCallingLayer(registry=tool_registry)` |
| `pipeline` | `UnifiedInputPipeline` | `get_unified_pipeline()` |

### `build_runtime()` Dependency Order

```
1. Config        → registers timeout resolver (side effect)
2. TaskStateStore → creates/migrates schema
3. CapabilitySigner + ApprovalManager
4. ToolRegistry (builtins) + ToolCallingLayer
5. Orchestrator
6. UnifiedInputPipeline
```

After each object is built, its `set_*` singleton setter binds it globally so lazy `get_*` callers throughout the codebase return the same instance.

### Singleton Registry APIs Added (Phase 9R-C3)

| Module | Added API |
|--------|-----------|
| `core/orchestrator.py` | `set_orchestrator()` |
| `core/unified_input_pipeline.py` | `set_unified_pipeline()`, `reset_unified_pipeline()` |
| `execution/tools/registry.py` | `set_tool_registry()` |
| `execution/tools/calling_layer.py` | `set_tool_calling_layer()` |
| `execution/agents/planner_agent.py` | `get_planner_agent()`, `set_planner_agent()`, `reset_planner_agent()` |

---

## 4. `bootstrap/lifecycle.py` Design

### `startup(config_dir="config")` — async

```
build_runtime(config_dir)          # construct + wire all singletons
approval_manager.startup_crash_recovery_sweep()   # fail-closed
await asyncio.to_thread(orchestrator.recover_durable_queue)
return runtime
```

**Fail-closed guarantee:** If `startup_crash_recovery_sweep()` raises, `RuntimeError("Trusted recovery failed")` is propagated and startup is aborted.

### `shutdown(runtime=None)`

```
orchestrator.get_scheduler().shutdown(wait=False)
```

Logs warnings for non-critical shutdown errors; never re-raises to allow clean process exit.

---

## 5. `server/app.py` Update

### Before
```python
@asynccontextmanager
async def lifespan(app):
    from core.task_state_store import get_task_state_store
    get_task_state_store()
    from security.approval_manager import get_approval_manager
    am = get_approval_manager()
    sweep_stats = am.startup_crash_recovery_sweep()
    ...
    from core.orchestrator import get_orchestrator
    orchestrator = get_orchestrator()
    await asyncio.to_thread(orchestrator.recover_durable_queue)
    app.state.execution_ready = True
    yield
    orchestrator.get_scheduler().shutdown(wait=False)
```

### After
```python
@asynccontextmanager
async def lifespan(app):
    from bootstrap.lifecycle import startup, shutdown as bootstrap_shutdown
    runtime = await startup()
    app.state.execution_ready = True
    app.state.runtime = runtime
    yield
    bootstrap_shutdown(runtime)
```

Startup logic is now in a single canonical location. `app.state.runtime` holds the `AppRuntime` for health check endpoints.

---

## 6. Test Compatibility

- **`TestClient(create_app())`** standalone lifespan tests: `bootstrap.lifecycle.startup()` works under `TESTING=1` because all singletons use `TESTING=1`-compatible getters.
- **Lazy `get_orchestrator()` / `get_task_state_store()` callers**: `build_runtime()` calls the same getters and binds the results, so lazy callers that run outside `startup()` still get singleton instances.
- **Monkeypatch tests**: `monkeypatch.setattr(managers, "assistant", ...)` continues to work — `services/assistant_manager.py` module-level `assistant = get_assistant_manager()` (line 972) is not moved.
- **`set_runtime(None)` / `reset_runtime()`**: Available for test teardown.
