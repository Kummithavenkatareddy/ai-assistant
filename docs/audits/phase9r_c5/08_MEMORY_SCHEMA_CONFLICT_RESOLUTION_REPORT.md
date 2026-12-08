# Phase 9R-C5 Memory Schema Conflict Resolution Report

**Phase:** 9R-C5.6  

---

## 1. Root Conflict & Canonical Table Ownership

Prior to Phase `9R-C5`, two memory subsystems claimed incompatible SQLite table definitions named `episodic_memories` inside the shared memory database:
- [memory/memory_manager.py](file:///c:/Users/kvred/projects/ai-assistant/memory/memory_manager.py) & [memory/episodic_memory.py](file:///c:/Users/kvred/projects/ai-assistant/memory/episodic_memory.py): user activity history (`id, timestamp, summary, people, applications, project, websites, topic, duration, importance, emotion, follow_up, embedding`).
- [memory/layered_memory_manager.py](file:///c:/Users/kvred/projects/ai-assistant/memory/layered_memory_manager.py): task-execution strategies & lessons (`episode_id, task_type, goal, summary, successful_strategy, tool_sequence, outcome, lessons_learned, timestamp`).

**Resolution:**
1. **`episodic_memories`** remains owned exclusively by `MemoryManager` / `EpisodicMemoryManager` for user activity episodes.
2. **`task_episode_strategies`** (with index `idx_task_episode_strat_type` on `(task_type)`) is now owned exclusively by `LayeredMemoryManager` for task strategy episodes (`store_episodic_memory` & `search_episodic_memories` SQL updated cleanly with public API/dataclass names unchanged).
3. [memory/memory_layers.py](file:///c:/Users/kvred/projects/ai-assistant/memory/memory_layers.py) (`EPISODIC_SPEC.storage`) updated to `"SQLite task_episode_strategies table"`.
4. Note: Existing `v003_memory_schema.py` migration `008_memory_manager_tables` fixed historical `shortcuts` schema parity by preserving `updated_at TEXT NOT NULL`.

---

## 2. Lossless Migration & Fail-Closed Protection (`007_memory_legacy_episodic_migration`)

In [persistence/migrations/v003_memory_schema.py](file:///c:/Users/kvred/projects/ai-assistant/persistence/migrations/v003_memory_schema.py), both `ensure_memory_manager_schema` and `ensure_layered_memory_schema` execute migration `007_memory_legacy_episodic_migration` first:
- **Absent `episodic_memories`:** No-op; canonical tables created cleanly.
- **Canonical user-activity `episodic_memories` (`id, timestamp, summary, people`):** Preserved intact; `LayeredMemoryManager` creates `task_episode_strategies` alongside it.
- **Legacy `LayeredMemoryManager` `episodic_memories` (`episode_id, task_type, goal, summary, successful_strategy`):** Atomically creates `task_episode_strategies`, copies all rows with `INSERT OR IGNORE`, verifies transferred row count matches source row count (`SchemaMigrationError` if mismatch), drops `idx_episodic_type` & legacy LMM table `episodic_memories`, allowing clean user `episodic_memories` creation.
- **Hybrid or unrecognized `episodic_memories` columns:** Raises `SchemaMigrationError` fail-closed inside the atomic migration transaction, rolling back without dropping or mutating existing rows.

Verified across all 9 matrix scenarios in [test_phase9r_c5_memory_migration.py](file:///c:/Users/kvred/projects/ai-assistant/tests/memory/test_phase9r_c5_memory_migration.py) (`6 passed`), updated [test_memory_schema_conflict_9rc1.py](file:///c:/Users/kvred/projects/ai-assistant/tests/memory/test_memory_schema_conflict_9rc1.py), and probe scenarios `S22`–`S27`.
