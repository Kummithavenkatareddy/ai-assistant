# 05 — Database & Memory Schema Inventory

No ORM is used anywhere in SAM. All relational storage uses **SQLite 3 via Python stdlib `sqlite3`** with custom schema migrations (`persistence/migrations/runner.py`), paired with **ChromaDB** (`chromadb>=1.5.9`, `PersistentClient`) for semantic vector indexing.

---

## 1. Path Resolution, Isolation & Connection Lifecycle (`persistence/database.py`)

- **Fail-closed test protection:** `is_testing_mode()` (L40-45) checks `TESTING=1` or non-empty `PYTEST_CURRENT_TEST`. `assert_safe_database_path()` (L80-88) raises `UnsafeDatabasePathError` if a test attempts to open any file under `<repo_root>/database/`.
- **Resolvers:**
  - `resolve_task_database_path()` (L91-117): `explicit` → `SAM_DATABASE_PATH` → `<SAM_DATA_DIR>/database/memory.db` → fail closed under testing, else `<repo_root>/database/memory.db`.
  - `resolve_memory_database_path()` (L120-150): `explicit` → `SAM_MEMORY_DATABASE_PATH` → `SAM_DATABASE_PATH` → `<SAM_DATA_DIR>/database/memory.db` → fail closed else default.
  - `resolve_contacts_database_path()` (L153-187): `explicit` → `SAM_CONTACTS_DATABASE_PATH` → `<SAM_DATA_DIR>/database/contacts.db` → sibling `contacts.db` beside `SAM_DATABASE_PATH` → fail closed else default.
  - `resolve_vector_store_directory()` (L190-232): `explicit` → `db_path` → `SAM_VECTOR_DIR` → `<SAM_DATA_DIR>/database/chroma` → sibling `chroma/` → fail closed else `<repo_root>/database/chroma`.
- **Connection settings (`open_sqlite_connection`, L300-336):** `sqlite3.Row`, `PRAGMA busy_timeout=30000`, `PRAGMA journal_mode=WAL` (when `wal_mode=True` and not `:memory:`), optional `PRAGMA foreign_keys = ON`. Shared in-memory connections cached per `owner_key` in `_MEM_CONNS` (note: `ContactDB._conn` caches `self._mem_conn` locally, bypassing `reset_in_memory_connections()`).
- **Hardcoded path check:** Zero runtime hardcoded `"database/memory.db"` calls in `memory/` or `persistence/` (unused constant `_DEFAULT_DB_PATH` remains at `persistence/task_state_store.py:34`).

---

## 2. Migration Ledger (`persistence/migrations/runner.py`)

- Ledger table: `schema_migrations(migration_id TEXT PRIMARY KEY, logical_domain TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', applied_at_utc REAL NOT NULL)` (L27-34).
- Transactional execution: uses `SAVEPOINT` if already in a transaction, else `BEGIN IMMEDIATE;`. Wraps failures in `SchemaMigrationError`.
- **Note:** Numeric prefix `"005_"` overlaps across domains (`005_phase9e_plan_versioning_and_modifications` in `v001` vs `005_contacts_base_table` in `v002`); full `migration_id` strings remain unique.

---

## 3. SQLite Schema Inventory — `memory.db` & `contacts.db`

### 3.1 Domain `task_approval` (`persistence/migrations/v001_task_approval_schema.py`, 14 tables)

Migrations: `001_task_approval_base_tables`, `002_browser_task_context_columns`, `003_canonical_task_versioning_columns`, `004_phase9d_approval_binding_columns`, `005_phase9e_plan_versioning_and_modifications`.

| Table | Primary Key | Foreign Keys / Unique Constraints | Purpose & Notable Indexes | Status |
|---|---|---|---|---|
| `tasks` (L13-21) | `task_id TEXT` | — | Legacy/lightweight task row (`workflow_id`, `action`, `status`, timestamps). Index: `idx_tasks_status`. | `ACTIVE` |
| `canonical_tasks` (L24-56 + L346-358) | `task_id TEXT` | — | Authoritative persistent task state (34 cols incl. `session_id`, `parent_task_id`, `status`, `current_state`, `variables`, `constraints`, `checkpoints`, `verified_artifacts`, `recovery_state`, `retry_count`, `context_version`, `task_version`, `active_plan_id`, `active_plan_version`, `modification_pending`, `pending_modification_id`). Indexes: `status`, `session_id`, `conversation_id`. | `ACTIVE` |
| `task_executions` (L59-67) | `execution_id TEXT` | `FK(task_id) REFERENCES tasks(task_id) ON DELETE CASCADE` | Execution ownership (`FOREGROUND`/etc.) & timing. Index: `idx_te_task_owner`. | `ACTIVE` |
| `task_events` (L70-77) | `event_id INTEGER AUTOINCREMENT` | — | Append-only task event log (`execution_id`, `event_type`, `timestamp`, `payload`). Index: `idx_te_task_event`. | `ACTIVE` |
| `pending_workflows` (L80-86) | `workflow_id TEXT` | — | Waiting workflow slot records. Only table with a `DELETE FROM` in `TaskStateStore` (`clear_pending_workflow`, L374). | `ACTIVE` |
| `browser_task_contexts` (L89-121) | `task_id TEXT` | — | 32-column browser state/URL/tab/verification/fingerprint context. Index: `idx_btc_status`. | `ACTIVE` |
| `browser_task_checkpoints` (L124-135) | `checkpoint_id INTEGER AUTOINCREMENT` | — | Browser milestone checkpoints. Index: `idx_btc_checkpoints_task`. | `ACTIVE` |
| `browser_task_events` (L138-147) | `event_id INTEGER AUTOINCREMENT` | — | Browser action/verification trace. Index: `idx_bte_task`. | `ACTIVE` |
| `trusted_approvals` (L150-187) | `approval_id TEXT` | `CHECK` on `risk_level`, `approval_method`, `status` (8 states) | Process-bound HITL approvals with `parent_task_id`, `step_id`, `plan_id`, `plan_version`, `canonical_resource_id`, `canonical_arg_digest`, `process_instance_id`, lease/attempt claim & expiry timestamps. Indexes: `status`, `task`, `process`, `parent`, `session`. | `ACTIVE` |
| `execution_attempts` (L190-211) | `attempt_id TEXT` | `approval_id TEXT UNIQUE`, `FK(approval_id) REFERENCES trusted_approvals(approval_id) ON DELETE RESTRICT` | Execution attempt & capability token hash tracking (`PREPARING`, `CAPABILITY_ISSUED`, `INVOKING`, `SUCCEEDED`, `FAILED`, `OUTCOME_UNKNOWN`) + reconciliation status. Indexes: `task`, `status`, `process`. | `ACTIVE` |
| `approval_audit_log` (L214-226) | `entry_id INTEGER AUTOINCREMENT` | `sequence_number INTEGER UNIQUE` | Hash-chained audit log (`prev_hash`, `entry_hash`, `event_type`, `task_id`, `attempt_id`, `approval_id`, `process_instance_id`, `details_json`). | `ACTIVE` |
| `task_plans` (L229-237 + L360-379) | `plan_id TEXT` | **Partial unique index:** `idx_tp_one_active_per_task ON task_plans(task_id) WHERE is_active = 1` | Versioned DAG plans with `superseded_by_plan_id`, `modification_request_id`, `fenced_at`, `activated_at`, `is_active`, `reconciled_summary_json`. | `ACTIVE` |
| `task_dispatch_claims` (L240-252) | `claim_id TEXT` | — | Worker lease claims (`worker_id`, `attempt_id`, `lease_expiry`, `generation`, `status`). | `ACTIVE` |
| `task_modification_requests` (L383-394) | `modification_request_id TEXT` | — | Mid-execution modification requests (`expected_plan_id`, `expected_plan_version`, `status`, `request_json`, `result_json`). | `ACTIVE` |

**Note on `server/router.py:920`:** `/api/files/permissions` queries `trusted_audit_ledger`, which is **not** created in `v001_task_approval_schema.py` (the migration creates `approval_audit_log`); the router swallows the resulting DB error silently!

### 3.2 Domain `contacts` (`persistence/migrations/v002_contacts_schema.py`, separate `contacts.db`, 1 table)

Migrations: `005_contacts_base_table`, `006_contacts_provenance_upgrade` (demotes `source='demo'` rows to `phone_verified=0`).

| Table | Primary Key | Constraints | Purpose | Status |
|---|---|---|---|---|
| `contacts` (L15-22) | `id INTEGER AUTOINCREMENT` | `phone TEXT NOT NULL UNIQUE` | WhatsApp contact cache (`name`, `phone`, `aliases`, `phone_verified`, `source`). | `ACTIVE` |

> **Schema Collision Risk:** A *different* `contacts` table exists in `memory.db` (`v003_memory_schema.py:36-43`: `id, name, relation, notes, created_at, updated_at`). Safe only because `ContactDB` uses sibling `contacts.db`.

### 3.3 Domain `memory` (`persistence/migrations/v003_memory_schema.py`, 17 tables)

Migrations: `007_memory_legacy_episodic_migration` (lossless collision resolver copying legacy strategy rows into `task_episode_strategies`), `008_memory_manager_tables`, `009_layered_memory_tables`, `010_authoritative_memory_tables`.

| Subsystem | Table | PK / Constraints | Status |
|---|---|---|---|
| **MemoryManagerV2** (`foreign_keys=False`) | `contacts` (L36-43) | `id` (`idx_contacts_name`) | `ACTIVE/LEGACY` (overlaps `contacts.db`) |
| **MemoryManagerV2** | `preferences` (L46-51) | `id`, `key UNIQUE` | `ACTIVE/LEGACY` (overlaps `user_preferences` & `persistent_memories`) |
| **MemoryManagerV2** | `shortcuts` (L54-61) | `id`, `name UNIQUE` | `ACTIVE/LEGACY` |
| **MemoryManagerV2** | `history` (L64-71) | `id` (`idx_history_ts`) | `ACTIVE/LEGACY` |
| **MemoryManagerV2** | `projects` (L74-81) | `id`, `name UNIQUE` | `ACTIVE/LEGACY` |
| **MemoryManagerV2** | `project_tasks` (L84-92) | `id`, `FK(project_id) → projects(id) ON DELETE CASCADE` (**unenforced** — `foreign_keys=False`) | `ACTIVE/LEGACY` |
| **MemoryManagerV2** | `session_summaries` (L95-101) | `id` | `ACTIVE/LEGACY` |
| **MemoryManagerV2** | `working_memories` (L104-113) | `id` (`project_name`, `importance`, `frequency`, `is_pinned`) | `ACTIVE/LEGACY` |
| **MemoryManagerV2** | `vision_history` (L116-124) | `id` | `ACTIVE/LEGACY` |
| **MemoryManagerV2** | `episodic_memories` (L127-141) | `id` (stores JSON `embedding` array in SQLite!) | `ACTIVE/LEGACY` |
| **MemoryManagerV2** | `daily_summaries` (L144-149) | `id`, `date UNIQUE` | `ACTIVE/LEGACY` |
| **LayeredMemoryManager** | `conversation_sessions` (L161-168) | `session_id TEXT PK` (pruned to last 20 turns on write) | `ACTIVE` |
| **LayeredMemoryManager** | `task_episode_strategies` (L17-28) | `episode_id TEXT PK` (blocks promoting failed/unverified runs) | `ACTIVE` |
| **LayeredMemoryManager** | `semantic_knowledge` (L174-183) | `record_id TEXT PK` | `ACTIVE` |
| **LayeredMemoryManager** | `user_preferences` (L187-195) | `preference_id TEXT PK`, `key UNIQUE` | `ACTIVE` |
| **AuthoritativeMemoryStore** | `persistent_memories` (L202-223) | `memory_id TEXT PK` (20 cols incl. `user_id`, `status`, `version`, `sensitivity`, `superseded_by`) | `ACTIVE` (canonical R3) |
| **AuthoritativeMemoryStore** | `memory_tombstones` (L230-234) | `memory_id TEXT PK` (`deleted_at`, `reason`) | `ACTIVE` (canonical R3) |

### 3.4 Unmigrated Table Outside `persistence/migrations/`

- **`task_context_embeddings`** created ad-hoc by `core/task_context_index.py:60-70` directly on `get_memory()._db`: `(task_id TEXT PK, goal_id, session_id, embedding, task_state, objective, next_expected_input, updated_at, expires_at)`. Not tracked in `schema_migrations`; silently falls back to an in-memory dict on error.

---

## 4. Three Overlapping Memory Subsystems

1. **`AuthoritativeMemoryStore` + `MemoryService` (Canonical R3):** Writes atomically to `persistent_memories` / `memory_tombstones`, blocks untrusted sources (`TOOL`, `TOOL_OUTPUT`, `WEB`, `WEB_CONTENT`, `DOCUMENT`, `UNTRUSTED`, `UNTRUSTED_WEB`, `ASSISTANT`), validates via `MemoryPolicy`, reads back to verify, then best-effort syncs ChromaDB. Supports safe disambiguated forgetting (`forget_safe`) and batch index rebuild (`rebuild_index`, batch size `500`).
2. **`LayeredMemoryManager` (5-Layer Working/Strategy Memory):** `conversation_sessions` (20-turn cap), read-only `TaskWorkingMemory` projection from `TaskStateStore`, `task_episode_strategies`, `semantic_knowledge`, `user_preferences`. Prompt budget enforced via `MemoryContextBundle.to_prompt_context(max_total_chars=4000)`.
3. **`MemoryManagerV2` + `EpisodicMemoryManager` (Legacy/Active):** Ranks `working_memories` (`0.3*recency + 0.25*importance/10 + 0.35*relevance + 0.1*log1p(freq)/5 + 10*pinned`). `EpisodicMemoryManager` runs summarization/embedding on a bounded 1-worker executor (`episodic_bg`), blocks cloud egress on private episodes, and stores JSON embeddings separately in `episodic_memories.embedding`.

> **Cross-subsystem overlap:** User preferences exist in **three** tables (`preferences`, `user_preferences`, `persistent_memories`); contacts exist in **two** DBs (`memory.db:contacts` and `contacts.db:contacts`).

---

## 5. ChromaDB Vector Store & Embedding Configuration

- **Client:** `chromadb.PersistentClient(path=persist_dir, settings=Settings(anonymized_telemetry=False))` (`memory/retrieval/vector_store.py:86-89`).
- **Collection:** `"persistent_memories"` (L32), metric `metadata={"hnsw:space": "cosine"}` (L92, L256); similarity `1.0 - float(dist)` (L327).
- **Stored metadata:** `memory_id`, `embedding_version`, `model_name`, `dimension`, `updated_at`, plus scalar caller metadata.
- **Consistency check:** `validate_consistency(sqlite_active_ids)` (L337-419) detects missing, orphan, dimension-mismatch, and version-mismatch vectors.
- **Embedding Provider (`DefaultEmbeddingProvider`, `memory/embeddings/embedding_provider.py:75-162`):**
  - **NOT a neural embedding model** — deterministic offline hash/feature projection (`model_name="sam-dense-v1"`, `dimension=384`, `version="1.0.0"`, `provider_name="local_dense"`) using 7 hardcoded `CONCEPT_CLUSTERS` + MD5 token hashing + SHA-256 char trigrams, L2-normalized.
  - Note minor metadata mismatch: `memory/models.py:42-45` default `EmbeddingMetadata` says `"local-dense-v1"` / `"gateway"`.
- **Hybrid Retrieval (`memory/retrieval/hybrid_retriever.py`):**
  - Weights: `semantic=0.50`, `structured=0.30`, `importance=0.10`, `confidence=0.10`, `recency_max_bonus=0.05` (half-life `30.0d`), `superseded_penalty=0.80`, `archived_penalty=0.30`.
  - Graceful degradation: on vector failure, sets `eff_sem_w=0.0`, `eff_struct_w=0.80`.
  - **Multi-user filtering caveat:** `vector_store.search_similarity()` (L133-137) is called **without** `user_id` or `candidate_ids`; filtering runs post-query in Python over `top_k * 4` results, so other users' / restricted vectors could crowd out results.

---

## 6. Transaction Boundaries & Retention / Cleanup

- **Atomic `BEGIN IMMEDIATE` boundaries:** `TaskStateStore.admit_modification_and_fence_tx` (L2531), `activate_replacement_plan_tx` (L2785), `record_modification_outcome_tx` (L2969), `claim_dispatch` (L3097); `ApprovalManager.create_pending_approval` (L261), `claim_approval_for_attempt` (L601), `startup_crash_recovery_sweep` (L902); `AuthoritativeMemoryStore.replace_superseded_atomic` (L259); migration runner.
- **Retention gaps:**
  - `TaskStateStore` has **no automated pruning/retention/TTL cleanup** for `tasks`, `canonical_tasks`, `task_events`, `browser_task_*`, `execution_attempts`, `task_dispatch_claims`, or `task_modification_requests` (only `pending_workflows` has `DELETE FROM`).
  - `conversation_sessions` mentions "archived after 24h idle" in comments/specs, but no archival job exists (only in-place turn truncation to 20 turns on write).
  - `CapabilitySigner._consumed_capability_ids` grows unboundedly in memory over long process lifetimes.
