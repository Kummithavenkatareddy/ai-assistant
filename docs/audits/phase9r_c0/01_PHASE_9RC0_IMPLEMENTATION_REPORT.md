# Phase 9R-C0 — Implementation Report (`01_PHASE_9RC0_IMPLEMENTATION_REPORT.md`)

**Date:** 2026-11-25  
**Branch:** `agents-hardening`  
**Base HEAD:** `33e50d47c2adc95a9a0c6349118d19cc6cd5125f`  
**Pre-existing Staged Changes:** `26` files already staged under `docs/audits/phase9r_a/` (untouched), plus untracked `docs/audits/phase9r_b/` deliverables.

---

## 1. Work Packages Completed

| WP | Scope | Implemented Change |
|---|---|---|
| **WP0** | Baseline & Local Preservation | Captured git state (`1,406` tracked files, `3,535` objects / `27.39 MiB`), hashed all 7 modules in `models/resource_manager/` (`1,385` physical LOC), and stored a private checkpoint outside generated model caches. |
| **WP1** | Repository Hygiene | Updated `.gitignore` with narrow rules (`scratch/chrome_profile/`, `docs/audits/**/scratch/`, `docs/audits/**/scratch_*`, `database/*.db-wal`, `database/*.db-shm`, `database/*.db-journal`). Left `git rm -r --cached -- scratch/chrome_profile/` pending explicit Git-index authorization. |
| **WP2** | Hermetic Persistence Resolution | Created [`persistence/database.py`](file:///c:/Users/kvred/projects/ai-assistant/persistence/database.py) & [`persistence/__init__.py`](file:///c:/Users/kvred/projects/ai-assistant/persistence/__init__.py) and wired `TaskStateStore`, `ApprovalManager`, `MemoryManager`, `AuthoritativeMemoryStore`, `LayeredMemoryManager`, `MemoryVectorStore`, `ContactDB`, and `tests/conftest.py` with fail-closed `TESTING=1` guards. |
| **WP3** | Pure Permission Policy | Extracted pure command classification to [`security/terminal_policy.py`](file:///c:/Users/kvred/projects/ai-assistant/security/terminal_policy.py); re-exported from `execution/drivers/desktop/terminal_actions.py`; removed live `WhatsAppAutomation` UIA lookups and `terminal_actions` driver dependency from [`security/permission_manager.py`](file:///c:/Users/kvred/projects/ai-assistant/security/permission_manager.py), adding missing/untrusted/forged identity checks. |
| **WP4** | Diagnostic Audio Control | Gated debug WAV captures in [`pipelines/voice/tts_runtime.py`](file:///c:/Users/kvred/projects/ai-assistant/pipelines/voice/tts_runtime.py) (`p019`) and [`services/audio/audio_output.py`](file:///c:/Users/kvred/projects/ai-assistant/services/audio/audio_output.py) (`p020`) behind `SAM_DEBUG_AUDIO_DUMP=1` using isolated `SAM_DEBUG_AUDIO_DIR` / `SAM_DATA_DIR/diagnostics/audio` and pure stdlib `wave`. |
| **WP5** | Interim Governance | Created root [`AGENTS.md`](file:///c:/Users/kvred/projects/ai-assistant/AGENTS.md) reflecting actual canonical runtime paths (`9R-C0`), banned legacy callers, architectural boundaries, and revised consolidation sequence (`9R-C0 -> 9R-D`). |
| **WP6** | Regression & Security Validation | Added 13 new deterministic tests across [`tests/database/test_persistence_isolation_9rc0.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/database/test_persistence_isolation_9rc0.py), [`tests/security/test_permission_boundary_9rc0.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/security/test_permission_boundary_9rc0.py), and [`tests/services/test_tts_debug_audio_control.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/services/test_tts_debug_audio_control.py), and executed full WP6 validation. |

---

## 2. Exact Modified & Added Code Files (`9R-C0`)

### Added Production & Governance Files
- [`persistence/__init__.py`](file:///c:/Users/kvred/projects/ai-assistant/persistence/__init__.py)
- [`persistence/database.py`](file:///c:/Users/kvred/projects/ai-assistant/persistence/database.py)
- [`security/terminal_policy.py`](file:///c:/Users/kvred/projects/ai-assistant/security/terminal_policy.py)
- [`AGENTS.md`](file:///c:/Users/kvred/projects/ai-assistant/AGENTS.md)

### Modified Existing Files
- [`.gitignore`](file:///c:/Users/kvred/projects/ai-assistant/.gitignore) — narrow ignore rules for `scratch/chrome_profile/`, SQLite WAL/SHM/journal files, and ephemeral audit scratch artifacts
- [`core/task_state_store.py`](file:///c:/Users/kvred/projects/ai-assistant/core/task_state_store.py) — delegates path resolution & `:memory:` lifetime to `persistence/database.py`
- [`security/approval_manager.py`](file:///c:/Users/kvred/projects/ai-assistant/security/approval_manager.py) — enforces `resolve_task_database_path` & `assert_safe_database_path`
- [`memory/memory_manager.py`](file:///c:/Users/kvred/projects/ai-assistant/memory/memory_manager.py) — removes static `database/memory.db` hardcode; honors `SAM_MEMORY_DATABASE_PATH` / `SAM_DATABASE_PATH` / `SAM_DATA_DIR`, adds `reset_memory()`, shared `:memory:` connection
- [`memory/storage/sqlite_store.py`](file:///c:/Users/kvred/projects/ai-assistant/memory/storage/sqlite_store.py) — resolves via `resolve_memory_database_path`, adds `reset_instance()` & `:memory:` connection handling
- [`memory/layered_memory_manager.py`](file:///c:/Users/kvred/projects/ai-assistant/memory/layered_memory_manager.py) — resolves via `resolve_memory_database_path`, adds `reset_instance()`
- [`memory/retrieval/vector_store.py`](file:///c:/Users/kvred/projects/ai-assistant/memory/retrieval/vector_store.py) — resolves Chroma directory via `resolve_vector_store_directory` (prevents `database/chroma` fallback under `TESTING=1`)
- [`execution/drivers/whatsapp/contacts_db.py`](file:///c:/Users/kvred/projects/ai-assistant/execution/drivers/whatsapp/contacts_db.py) — removes import-time `_DB_PATH` default arg; resolves dynamically via `resolve_contacts_database_path`, adds `reset_db()`
- [`execution/drivers/desktop/terminal_actions.py`](file:///c:/Users/kvred/projects/ai-assistant/execution/drivers/desktop/terminal_actions.py) — delegates pure policy constants & `evaluate_risk` to `security/terminal_policy.py`
- [`security/permission_manager.py`](file:///c:/Users/kvred/projects/ai-assistant/security/permission_manager.py) — removes `WhatsAppAutomation` UIA lookups and `terminal_actions` driver import; validates metadata purely and rejects missing/forged/untrusted identities
- [`pipelines/voice/tts_runtime.py`](file:///c:/Users/kvred/projects/ai-assistant/pipelines/voice/tts_runtime.py) — gates `debug_p019` PCM WAV capture behind `SAM_DEBUG_AUDIO_DUMP=1` into isolated dir via stdlib `wave`
- [`services/audio/audio_output.py`](file:///c:/Users/kvred/projects/ai-assistant/services/audio/audio_output.py) — gates `debug_p020` PCM WAV capture behind `SAM_DEBUG_AUDIO_DUMP=1` into isolated dir
- [`tests/conftest.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/conftest.py) — provisions isolated temp `SAM_DATA_DIR` fallback when unset so pytest runs never fall back to repo `database/`, while allowing explicit fail-closed tests

### Added Test Suites (`9R-C0`)
- [`tests/database/test_persistence_isolation_9rc0.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/database/test_persistence_isolation_9rc0.py)
- [`tests/security/test_permission_boundary_9rc0.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/security/test_permission_boundary_9rc0.py)
- [`tests/services/test_tts_debug_audio_control.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/services/test_tts_debug_audio_control.py)

---

## 3. Before-and-After Behavior & Remaining Limitations

- **Before:** `MemoryManager` & `AuthoritativeMemoryStore` ignored `SAM_DATABASE_PATH`, writing to repo `database/memory.db`; `PermissionManager` launched/focused WhatsApp Desktop UIA during risk evaluation; `TTSRuntime` & `AudioOutput` dropped `debug_p019_*.wav` / `debug_p020_*.wav` at repo root unconditionally.
- **After:** Zero production DB connections under isolated tests (`PROD_TOUCHES=0` verified across 616 live probe connects); zero WhatsApp driver instantiation or subprocess launches during risk evaluation; zero WAV artifacts written by default.
- **Residual Limitations (explicitly scoped to later batches):**
  - `git rm -r --cached -- scratch/chrome_profile/` awaits explicit Git-index authorization.
  - `MemoryManager` and `LayeredMemoryManager` share the table name `episodic_memories` with conflicting columns (`timestamp` vs `task_type`) if initialized sequentially on a brand-new empty SQLite file; schema unification is deferred to Phase `9R-C5`.
  - Pre-existing 3 legacy `tests/hardening/` cases outside the 494 baseline (`test_whatsapp_recipient_resolver.py` calling `tool.execute({"confirmed": False})` / `ActionExecutor`, and `test_whatsapp_confirmation_resumption.py` using legacy `ConfirmationManager.mark_confirmed` without `trusted_approvals`) + 7 historical `test_phase3_barge_in.py` cases remain scheduled for `9R-C1`/`9R-C2`.
