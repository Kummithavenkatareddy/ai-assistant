# Phase 9R-C1 — Memory Schema Conflict Reproduction & Remediation Design (`03_MEMORY_SCHEMA_CONFLICT_AND_REMEDIATION.md`)

**Date:** 2026-11-26  
**Scope:** Reproduce and document the `MemoryManager` vs `LayeredMemoryManager` `episodic_memories` schema collision safely under isolated temporary SQLite databases without creating a second migration authority in `9R-C1`.

---

## 1. Schema Conflict Verification Matrix

Verified cleanly via [`tests/memory/test_memory_schema_conflict_9rc1.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/memory/test_memory_schema_conflict_9rc1.py) and direct `%TEMP%` SQLite probes:

| Scenario | Database Layout | Outcome | Observed Schema / Exact Error |
|---|---|---|---|
| **S1: `MemoryManager` only** | Isolated `mm_only.db` | **PASS** | `episodic_memories` columns: `id, timestamp, summary, people, applications, project, websites, topic, duration, importance, emotion, follow_up, embedding` |
| **S2: `LayeredMemoryManager` only** | Isolated `lmm_only.db` + `tasks.db` | **PASS** | `episodic_memories` columns: `episode_id, task_type, goal, summary, successful_strategy, tool_sequence, outcome, lessons_learned, timestamp` |
| **S3: Shared DB — `MemoryManager` first, then `LayeredMemoryManager`** | Shared `shared_mm_first.db` | **FAIL (Expected Reproduction)** | `LayeredMemoryManager._bootstrap()` executes `CREATE INDEX IF NOT EXISTS idx_episodic_type ON episodic_memories(task_type)` -> `sqlite3.OperationalError: no such column: task_type` |
| **S4: Shared DB — `LayeredMemoryManager` first, then `MemoryManager`** | Shared `shared_lmm_first.db` | **FAIL (Expected Reproduction)** | `MemoryManager` & `EpisodicMemoryManager` queries referencing `people`, `applications`, `apps_used`, `open_files`, `emotion`, `follow_up`, `embedding` fail -> `sqlite3.OperationalError: no such column: people` / `apps_used` |
| **S5: Legacy pre-existing `MemoryManager` DB shared with `LayeredMemoryManager`** | Pre-populated legacy `legacy_preexisting.db` | **FAIL (Expected Reproduction)** | Upgrade / bootstrap of `LayeredMemoryManager` against an existing user `memory.db` hits `sqlite3.OperationalError: no such column: task_type` (cannot co-exist without table split) |
| **S6: Separate isolated DB paths (`SAM_MEMORY_DATABASE_PATH` split)** | `mm_iso.db` + `lmm_iso.db` + `tasks_iso.db` | **PASS** | Both stores bootstrap and read/write cleanly with zero collision |
| **S7: Fresh FastAPI startup (`TestClient(app) /health`)** | Isolated `%TEMP%` `SAM_DATA_DIR` / `SAM_DATABASE_PATH` | **PASS** | Active startup & production [`UnifiedInputPipeline`](file:///c:/Users/kvred/projects/ai-assistant/core/unified_input_pipeline.py) never instantiate `LayeredMemoryManager`; fresh startup is unblocked |

---

## 2. Production Impact Assessment

- Active production ingress (`core/unified_input_pipeline.py:617`) calls `memory.memory_manager.get_memory()` only (primarily `preferences` & contacts/shortcuts).
- `LayeredMemoryManager` (`memory/layered_memory_manager.py`) currently has **zero** runtime callers in `main.py`, `server/app.py`, `server/router.py`, `core/orchestrator.py`, or `core/unified_input_pipeline.py`.
- Therefore, the collision **does not** break fresh app startup or active canonical execution in Phase `9R-C1`, provided test suites using `LayeredMemoryManager` keep isolated DB paths via `SAM_MEMORY_DATABASE_PATH` / explicit `db_path`.

---

## 3. Target Unified Migration & Table Ownership Design (`9R-C5` / `9R-C7`)

In strict compliance with single migration-authority governance:

1. **Single Migration Authority (`9R-C5`):** All schema versioning and upgrades will live under `persistence/migrations/` with an explicit `schema_migrations` version table (no distributed ad-hoc `CREATE TABLE` drift across multiple stores).
2. **Non-Destructive Table Separation (`9R-C7`):**
   - Preserve user historical data in `episodic_memories` (`MemoryManager` / `EpisodicMemoryManager` user activity episodes — or migrate losslessly via versioned ETL) OR rename/separate `LayeredMemoryManager`'s task-strategy table to **`task_episode_strategies`** (with `episode_id, task_type, goal, summary, successful_strategy, tool_sequence, outcome, lessons_learned, timestamp`).
   - Do **not** drop user `episodic_memories` rows on upgrade.
3. **Invariant:** Zero duplicate migration frameworks introduced in Phase `9R-C1`.
