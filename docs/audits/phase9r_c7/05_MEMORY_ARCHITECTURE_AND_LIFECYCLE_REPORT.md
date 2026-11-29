# Memory Architecture & Lifecycle Report (`9R-C7`)

## 1. Storage & Boundary Hardening (`memory/`)

1. **Removed Residual Hardcoded DB Default:** Deleted dead module-level `_REPO_ROOT` / `_DEFAULT_DB_PATH = os.path.join(..., "database", "memory.db")` from `memory/layered_memory_manager.py` (all DB resolution flows exclusively through `persistence/database.py:resolve_memory_database_path()`, which fails closed under `TESTING=1`).
2. **Eliminated `services/` Coupling from `memory/episodic_memory.py`:**
   - Removed runtime imports of `services.assistant_manager` (lines 250 & 349) using a clean dependency-inversion callback `register_active_project_resolver(fn)`, registered by `services/assistant_manager.py:AssistantManager.__init__()`.
   - Removed imports of `services.proactive_suggestion_engine` (`ask_ai_general`, `_clean_json_text`) and routed episode summarization and daily digest formatting directly through `providers.llm.gateway.generate_chat` + local `_strip_code_fences()`.
   - AST verification (`test_dependency_direction_phase9r_c7_boundaries` and inline AST check) confirms **0** imports from `services`, `orchestration`, `agents`, `execution`, `server`, `ui`, `capabilities`, or `workflows` inside `memory/`.

## 2. Explicit Lifecycle Ownership & Cleanup

- Added `reset_episodic_memory_manager()` in `memory/episodic_memory.py` and unified `memory.reset_memory_singletons()` in `memory/__init__.py` (clearing `MemoryManagerV2`, `LayeredMemoryManager`, `EpisodicMemoryManager`, `AuthoritativeMemoryStore`, and `MemoryService`).
- Wired `reset_memory_singletons()` into both `bootstrap/lifecycle.py:shutdown()` and `tests/conftest.py:_cleanup_test_singletons()`, eliminating cross-test and restart state leakage.
- `tests/memory/` (`78` baseline + `6` new C7 tests = `84` tests) passed with zero accesses to production `database/*.db`.
