# Phase 9R-C5 Canonical Persistence Ownership & Lifecycle Report

**Phase:** 9R-C5.4  

---

## 1. Relocations & Class Identity Compatibility

- Relocated `TaskStateStore`, `get_task_state_store`, `get_canonical_database_path`, and `TERMINAL_STATES` from `core/task_state_store.py` to [persistence/task_state_store.py](file:///c:/Users/kvred/projects/ai-assistant/persistence/task_state_store.py).
- Preserved shared single-DB `BEGIN IMMEDIATE` / `self._conn()` transaction boundaries across task state, durable approvals, execution attempts, dispatch claims, and hash-chained audit logs.
- Converted `core/task_state_store.py` into a zero-logic compatibility shim preserving exact class identity (`core.task_state_store.TaskStateStore is persistence.task_state_store.TaskStateStore`).
- Updated all `20` production callers (`main.py`, `bootstrap/composition.py`, `agents/`, `orchestration/`, `execution/`, `capabilities/browser/task_manager.py`, `core/`, `memory/layered_memory_manager.py`, `server/`, `services/`).
- Updated [tests/conftest.py](file:///c:/Users/kvred/projects/ai-assistant/tests/conftest.py) teardown reset to clear both `persistence.task_state_store` and `core.task_state_store`.

---

## 2. Database Connection Lifecycle Hardening

1. **`persistence/database.py` Connection Scoped Closing:** Added [close_connections_for_path](file:///c:/Users/kvred/projects/ai-assistant/persistence/database.py) and re-exported it from [persistence/__init__.py](file:///c:/Users/kvred/projects/ai-assistant/persistence/__init__.py); called automatically by [bootstrap/lifecycle.py](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/lifecycle.py) when tearing down `isolated=True` runtimes.
2. **`ContactDB` File-Handle Leak Fix:** Replaced raw `sqlite3.Connection` return in [execution/drivers/whatsapp/contacts_db.py](file:///c:/Users/kvred/projects/ai-assistant/execution/drivers/whatsapp/contacts_db.py) (`ContactDB._conn()`), which previously relied on Python `with conn:` commit semantics without closing file handles on exit, with a `@contextmanager` backed by `get_sqlite_lock` + `open_sqlite_connection` closing file connections deterministically in `finally:` while preserving `:memory:` connection lifetime.
3. **Architecture Enforcement:** `test_dependency_direction_phase9r_c5_boundaries` enforces `persistence/` has `0` imports of `agents/`, `orchestration/`, `workflows/`, `server/`, `ui/`, `pipelines/`, `capabilities/`, or `execution/`, and asserts unique `TaskStateStore` definition in `persistence/task_state_store.py`.
