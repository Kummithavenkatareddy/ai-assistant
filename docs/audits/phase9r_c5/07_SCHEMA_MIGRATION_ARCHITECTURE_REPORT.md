# Phase 9R-C5 Schema Migration Architecture Report

**Phase:** 9R-C5.5  
**Canonical Package:** [persistence/migrations/](file:///c:/Users/kvred/projects/ai-assistant/persistence/migrations/__init__.py)

---

## 1. Unified Migration Runner & Ledger

Replaced ad-hoc `executescript(...)` + `PRAGMA table_info` + `ALTER TABLE` blocks previously duplicated across `TaskStateStore._bootstrap`, `ApprovalManager._ensure_phase9d_columns`, `ContactDB._init_db`, `MemoryManager._DB._bootstrap`, `LayeredMemoryManager._bootstrap`, and `AuthoritativeMemoryStore._bootstrap` with one canonical migration framework:

- **[persistence/migrations/runner.py](file:///c:/Users/kvred/projects/ai-assistant/persistence/migrations/runner.py):**
  - Canonical `schema_migrations(migration_id TEXT PRIMARY KEY, logical_domain TEXT, description TEXT, applied_at_utc REAL)` ledger table.
  - `run_migrations(conn, migrations, *, lock=None)` uses fast read check when `schema_migrations` already contains all target IDs, and otherwise runs atomic `BEGIN IMMEDIATE;` (or `SAVEPOINT` if already inside an active transaction) with full rollback and fail-closed `SchemaMigrationError` on any error.
  - Individual `conn.execute(...)` statements (never `executescript()`) ensure SQLite DDL/DML rollback remains 100% atomic.

---

## 2. Registered Versioned Migrations (`001`–`010`)

| File | Migration IDs | Scope |
| --- | --- | --- |
| [v001_task_approval_schema.py](file:///c:/Users/kvred/projects/ai-assistant/persistence/migrations/v001_task_approval_schema.py) | `001_task_approval_base_tables`, `002_browser_task_context_columns`, `003_canonical_task_versioning_columns`, `004_phase9d_approval_binding_columns` | All 13 task/orchestration/browser/approval/attempt/audit/plan/claim tables, column upgrades BEFORE index creation, Phase 9D indexes |
| [v002_contacts_schema.py](file:///c:/Users/kvred/projects/ai-assistant/persistence/migrations/v002_contacts_schema.py) | `005_contacts_base_table`, `006_contacts_provenance_upgrade` | WhatsApp `contacts` cache table, `phone_verified`/`source` upgrade, mandatory `source='demo'` -> `phone_verified=0` enforcement |
| [v003_memory_schema.py](file:///c:/Users/kvred/projects/ai-assistant/persistence/migrations/v003_memory_schema.py) | `007_memory_legacy_episodic_migration`, `008_memory_manager_tables`, `009_layered_memory_tables`, `010_authoritative_memory_tables` | Lossless `episodic_memories` -> `task_episode_strategies` migration, `MemoryManager`, `LayeredMemoryManager`, `AuthoritativeMemoryStore` |

AST verification in `test_dependency_direction_phase9r_c5_boundaries` enforces `0` `ALTER TABLE` or `PRAGMA table_info` occurrences outside `persistence/migrations/` and `scripts/`. Verified across synthetic legacy upgrade, rollback, and 6-thread concurrent tests in [test_phase9r_c5_migrations.py](file:///c:/Users/kvred/projects/ai-assistant/tests/database/test_phase9r_c5_migrations.py) (`5 passed`).
