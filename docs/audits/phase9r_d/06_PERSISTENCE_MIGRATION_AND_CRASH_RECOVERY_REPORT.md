# Phase 9R-D — Persistence, Schema Migrations & Crash Recovery Report (`06`)

---

## 1. Hermetic Database Isolation (`persistence/database.py`)

- Under `TESTING=1`, omitting isolated DB configuration (`SAM_DATABASE_PATH`, `SAM_MEMORY_DATABASE_PATH`, `SAM_CONTACTS_DATABASE_PATH`, or `SAM_DATA_DIR`) **fails closed** with `UnsafeDatabasePathError` (`ACC-17`, observed during direct FastAPI lifespan check and in `ACC-17`).
- Production `database/*.db` and `.env` experienced **0 byte / hash changes** across all Phase `9R-D` runs (`POST_RUN_PROD_DB_ENV_MUTATIONS=0`).

---

## 2. Consolidated Schema Migrations (`persistence/migrations/`)

Verified **`10` unique `MigrationSpec` IDs** across `v001`–`v003` (`scratch/rd_reconcile.json`):

| Module | Registry Exports | Unique Migration IDs |
| :--- | :--- | :--- |
| `v001_task_approval_schema.py` | `TASK_APPROVAL_MIGRATIONS` (`4`) | `001_task_approval_base_tables`, `002_browser_task_context_columns`, `003_canonical_task_versioning_columns`, `004_phase9d_approval_binding_columns` |
| `v002_contacts_schema.py` | `CONTACTS_MIGRATIONS` (`2`) | `005_contacts_base_table`, `006_contacts_provenance_upgrade` |
| `v003_memory_schema.py` | `MEMORY_MANAGER_MIGRATIONS` (`2`), `LAYERED_MEMORY_MIGRATIONS` (`2`), `AUTHORITATIVE_MEMORY_MIGRATIONS` (`1`) | `007_memory_legacy_episodic_migration` (shared conflict-resolution spec), `008_memory_manager_tables`, `009_layered_memory_tables`, `010_authoritative_memory_tables` |

- Idempotent re-application verified (`ACC-10`, `tests/memory/test_memory_schema_conflict_9rc1.py`).
- Legacy conflicting `episodic_memories` rollback on duplicate-PK failure and schema preservation confirmed under `test_memory_schema_conflict_9rc1.py`.

---

## 3. Crash Recovery & Audit Ledger Integrity

- `tests/execution/test_phase8_process_recovery.py` (`4/4` passed): terminating spawned child Python subprocesses at `PREPARING`, `CAPABILITY_ISSUED`, and `INVOKING` leaves valid SQLite audit ledgers and deterministically marks incomplete attempts `FAILED` or `OUTCOME_UNKNOWN` on restart sweep (`approval_manager.startup_crash_recovery_sweep()`).
