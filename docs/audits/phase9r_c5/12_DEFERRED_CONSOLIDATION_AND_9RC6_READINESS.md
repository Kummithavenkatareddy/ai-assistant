# Phase 9R-C5 Deferred Consolidation & 9R-C6 Readiness

**Phase:** 9R-C5 -> 9R-C6 Boundary  

---

## 1. Explicitly Deferred Items (Retained per Roadmap `9R-C6`–`9R-C9`)

1. **`core/agent_pool.py`:** Temporarily retained alongside `DeterministicScheduler.get_worker_statuses()` API projection in `Orchestrator.get_agents_panel_state()` until `9R-C9`.
2. **`core/conversation_task_router.py`:** Strictly isolated with `0` production callers; retained solely for legacy tests pending `9R-C9` retirement.
3. **Zero-Logic Compatibility Shims (`9R-C9` removal):**
   - `core/agent_harness.py` -> `execution/harness.py`
   - `core/resources/*.py` -> `execution/resources/*.py`
   - `core/task_state_store.py` -> `persistence/task_state_store.py`
   - Plus `9R-C4` shims (`execution/agents/*.py`, `core/orchestrator.py`, `core/scheduler/*.py`, `core/planner/*.py`, `core/task_graph/*.py`).
4. **Pending Git Index Untrack Command (Awaiting User Authorization):**
   - `git rm -r --cached -- scratch/chrome_profile/` (`507` tracked paths remain in Git index/HEAD until explicitly authorized by the user).

---

## 2. Readiness for Phase `9R-C6` (Events Consolidation)

All `9R-C5` entry gates for `9R-C6` are satisfied cleanly:
- Canonical `execution/` package owns `harness.py`, `resources/`, and all `BaseTool._do_execute` adapters (`0` overrides remaining).
- `security/` has `0` dependencies into `execution/`.
- `persistence/` owns `TaskStateStore`, DB path resolution, connection cleanup, and the sole `schema_migrations` runner across all SQLite stores.
- Shared `episodic_memories` schema conflict is permanently resolved without blocking either initialization order.
