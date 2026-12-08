# Phase 9R-C0 — Persistence Isolation Validation (`03_PERSISTENCE_ISOLATION_VALIDATION.md`)

**Date:** 2026-11-25  
**Canonical Resolver:** [`persistence/database.py`](file:///c:/Users/kvred/projects/ai-assistant/persistence/database.py)

---

## 1. Path Resolution Precedence & Ownership

| Logical Store | Owner Module(s) | Exact Precedence Rule | Distinct File Identity Preserved? |
|---|---|---|---|
| **Task & Approval DB** | `TaskStateStore` ([core/task_state_store.py](file:///c:/Users/kvred/projects/ai-assistant/core/task_state_store.py)), `ApprovalManager` ([security/approval_manager.py](file:///c:/Users/kvred/projects/ai-assistant/security/approval_manager.py)) | `explicit db_path` -> `SAM_DATABASE_PATH` -> `<SAM_DATA_DIR>/database/memory.db` -> fail-closed (`UnsafeDatabasePathError`) if `TESTING=1` -> `<repo>/database/memory.db` | Shared intentionally (`canonical_tasks`, `trusted_approvals`, `execution_attempts` require atomic SQLite `BEGIN IMMEDIATE` transactions & FKs). |
| **Memory DB** | `MemoryManager` ([memory/memory_manager.py](file:///c:/Users/kvred/projects/ai-assistant/memory/memory_manager.py)), `AuthoritativeMemoryStore` ([memory/storage/sqlite_store.py](file:///c:/Users/kvred/projects/ai-assistant/memory/storage/sqlite_store.py)), `LayeredMemoryManager` ([memory/layered_memory_manager.py](file:///c:/Users/kvred/projects/ai-assistant/memory/layered_memory_manager.py)) | `explicit db_path` -> `SAM_MEMORY_DATABASE_PATH` -> `SAM_DATABASE_PATH` -> `<SAM_DATA_DIR>/database/memory.db` -> fail-closed if `TESTING=1` -> `<repo>/database/memory.db` | Yes — supports independent `SAM_MEMORY_DATABASE_PATH`. |
| **Contacts DB** | `ContactDB` ([execution/drivers/whatsapp/contacts_db.py](file:///c:/Users/kvred/projects/ai-assistant/execution/drivers/whatsapp/contacts_db.py)) | `explicit db_path` -> `SAM_CONTACTS_DATABASE_PATH` -> `<SAM_DATA_DIR>/database/contacts.db` -> `<dirname(SAM_DATABASE_PATH)>/contacts.db` -> fail-closed if `TESTING=1` -> `<repo>/database/contacts.db` | **Yes** — never collapsed into `memory.db` / `task` DB. |
| **Vector Index** | `MemoryVectorStore` ([memory/retrieval/vector_store.py](file:///c:/Users/kvred/projects/ai-assistant/memory/retrieval/vector_store.py)) | `explicit_dir` -> `db_path` (`dir` or `<dirname>/chroma`) -> `SAM_VECTOR_DIR` -> `<SAM_DATA_DIR>/database/chroma` -> `<dirname(SAM_MEMORY_DATABASE_PATH or SAM_DATABASE_PATH)>/chroma` -> fail-closed if `TESTING=1` -> `<repo>/database/chroma` | Separate Chroma persistence directory under isolated root. |

---

## 2. Fail-Closed Test Isolation & `:memory:` Semantics

- `is_testing_mode()` detects `TESTING=1` or active `PYTEST_CURRENT_TEST`.
- Under test mode:
  1. Unconfigured fallback (missing `explicit_path` and missing all storage env overrides) immediately raises `UnsafeDatabasePathError`.
  2. Explicit or env-configured paths resolving under `<repo_root>/database/` (case-normalized Windows `os.path.commonpath`) ALSO raise `UnsafeDatabasePathError`.
- `open_sqlite_connection()` preserves shared connection lifetime per `owner_key` when `db_path == ":memory:"` (`check_same_thread=False`, no `os.makedirs("")`), preventing bootstrapped schemas from disappearing between queries.
- [`tests/conftest.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/conftest.py) supplies a session-scoped temp `SAM_DATA_DIR` fallback only when no storage env var is present, keeping bare `pytest` invocations isolated while allowing tests that `delenv(...)` storage vars to trigger and verify `UnsafeDatabasePathError`.

---

## 3. Observed Connection-Guard Evidence (`sqlite3.connect` Instrumentation)

1. **`tests/database/test_persistence_isolation_9rc0.py`** (`5/5` passed):
   - Monkeypatched `sqlite3.connect` across dynamic `importlib.reload()` of `memory.memory_manager`, `memory.storage.sqlite_store`, and `execution.drivers.whatsapp.contacts_db`: recorded non-empty SQLite connections with **0 attempts** touching `<repo>/database/`.
   - Fresh FastAPI `TestClient(create_app())` lifespan startup, `TaskStateStore` recovery (`RUNNING -> OUTCOME_UNKNOWN`), and two-sided `ApprovalManager.claim_approval_for_attempt` (`APPROVED -> CLAIMED`) completed with **0** production DB touches.
2. **Dynamic 15-Scenario Probe (`task-785`, exit code `0`):**
   - Instrumented `sqlite3.connect` globally without any manual `memory_manager._DB_PATH` monkeypatches:
   - Logged `[Memory] DB ready: C:\...\Temp\sam_9rb_dynprobe_*\probe.db` (previously touched `c:\...\database\memory.db`).
   - Summary output: **`SQLITE_CONNECT_COUNT=616 PROD_TOUCHES=0`**.

---

## 4. Residual Isolation Limitations (Deferred to `9R-C5`)

- `MemoryManager` (`id, timestamp, ...`) and `LayeredMemoryManager` (`episode_id, task_type, ...`) define different schemas under the same table name `episodic_memories`. Reconciling schemas and unifying SQLite migrations is explicitly deferred to Phase `9R-C5` (§12).
- `test_server_fresh_startup.py` spawns a child interpreter with `TESTING` inherited/unset explicitly setting `SAM_DATA_DIR`, `SAM_DATABASE_PATH`, and `SAM_LOG_DIR`; all tests pass cleanly.
