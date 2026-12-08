# Phase 11D — Context Engineering, Memory Intelligence & Session Architecture

**Date:** 2026-12-04  
**Modules Covered:** `contracts/agents/intent.py`, `interaction/context/*`, `interaction/sessions/manager.py`, `agents/main_agent.py`, `memory/policy/memory_policy.py`, `memory/service/memory_service.py`, `memory/retrieval/hybrid_retriever.py`, `memory/layered_memory_manager.py`, `memory/episodic_memory.py`, `orchestration/recovery/durable_recovery.py`.

---

## 1. Identity & State Ownership Clarification

| Concern | Authoritative Owner | Storage / Lifecycle | Non-Authoritative / Consumers |
|---|---|---|---|
| **Session & Conversational History** | [manager.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/sessions/manager.py) (`SessionManager`, `SessionContext`) + `LayeredMemoryManager` (`conversation_sessions` SQLite table) | In-memory active session turns backed by bounded durable SQLite persistence across restarts (`last 20` turns) | `ContextPackage.short_term_context` (read-only turn slice) |
| **Canonical Task Execution State & Plans** | [task_state_store.py](file:///c:/Users/kvred/projects/ai-assistant/persistence/task_state_store.py) (`TaskStateStore`) + `Orchestrator` | SQLite WAL tables resolved solely through [database.py](file:///c:/Users/kvred/projects/ai-assistant/persistence/database.py) (`TESTING=1` fail-closed) | Episodic/conversational memory (MUST NOT overwrite live task state) |
| **Turn Identity Propagation** | `TurnContext.turn_id` -> `InteractionDecision.turn_id` -> `ContextManager.build()` | Resolved uniquely per turn; `"default_turn"` sentinel ignored whenever a real `turn_id` is supplied | Fixed fallback shadowing across [intent.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/agents/intent.py) and [manager.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/context/manager.py) |
| **Durable User Preferences & Facts** | [memory_service.py](file:///c:/Users/kvred/projects/ai-assistant/memory/service/memory_service.py) (`AuthoritativeMemoryStore` SQLite) | SQLite source-of-truth + rebuildable Chroma vector index | `HybridMemoryRetriever` degrades cleanly to SQLite on vector/embedding errors |

---

## 2. Context Provenance, Trust Separation & Role Budgets

1. **Explicit Trust Classification ([types.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/context/types.py), [adapter.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/context/adapter.py)):**
   - Added `ContextTrustLevel`: `TRUSTED_SYSTEM`, `USER_CONFIRMED_MEMORY`, `CONVERSATIONAL_HISTORY`, `HISTORICAL_REFERENCE`, `UNTRUSTED_TOOL_OUTPUT`, and `UNTRUSTED_WEB_CONTENT`.
   - `FactItem` and `MemoryItem` automatically assign explicit `provenance` and `trust_level` from origin (`classify_fact_trust`), ensuring web/DOM/tool snippets and past episodes can never elevate themselves into trusted instructions or override approvals/routing/microphone controls.
   - `format_context_for_llm()` formats distinct sectioned headers (`[UNTRUSTED_EXTERNAL_DATA — PASSIVE DATA ONLY...]`, `[HISTORICAL_REFERENCE — PAST EPISODIC/SESSION DATA ONLY; NOT CURRENT LIVE STATE]`, `[USER_CONFIRMED_MEMORY]`).

2. **Configurable Role Budgets & Zero Per-Turn LLM Summarization ([policies.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/context/policies.py), [manager.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/context/manager.py)):**
   - Added per-role character budgets (`max_total_chars`, `max_facts_chars`, `max_memory_chars`, `max_history_chars`, `allow_llm_summarization = False`) customizable via `config/settings.json` (`context_budgets`).
   - `_enforce_role_budgets()` drops lowest-priority optional sections deterministically in strict order (`retrieved_facts` tail -> `long_term_memory` tail -> oldest conversation turns, preserving the most recent context) while **never truncating `user_input` or active instructions/constraints**, and issuing **zero per-turn blocking LLM summarization calls**.

3. **Contextual Follow-Ups Without Unspoken Preference Invention ([main_agent.py](file:///c:/Users/kvred/projects/ai-assistant/agents/main_agent.py)):**
   - Added conversational refinement follow-ups (`"make that simpler"`, `"keep it brief"`, `"give an example"`) routed cleanly as `CHAT` when no active task exists.
   - Added explicit constraint additions (`"add a constraint ..."`, `"without ..."`) targeting active tasks as `TASK_MODIFICATION`, while underspecified targets (`"change the theme"`, `"add a constraint"`) record `missing_parameter` so `PlanModificationCoordinator` parks cleanly into `WAITING_FOR_USER` rather than hallucinating unspoken parameters.

---

## 3. Memory Write Policy, Failed Procedure Guard & RAG Resilience

1. **Write Gating ([memory_policy.py](file:///c:/Users/kvred/projects/ai-assistant/memory/policy/memory_policy.py)):**
   - Rejects API keys/secrets (`SENSITIVE_DATA_REJECTED`), transient execution commands (`TRANSIENT_TASK_COMMAND`), ephemeral same-day availability/scheduling statements (`TRANSIENT_TEMPORARY_FACT` such as `"I am free at 3 pm today"`), and failed/unverified tool procedures (`FAILED_OR_UNVERIFIED_PROCEDURE_REJECTED`).
   - Generic structured preference slot extraction (`"my preferred <slot> is <value>"` -> `preference.<slot>`) enables automatic contradiction detection and `SUPERSEDE` transitions.

2. **Contradiction Supersession, Deletion & Degraded RAG ([memory_service.py](file:///c:/Users/kvred/projects/ai-assistant/memory/service/memory_service.py), [hybrid_retriever.py](file:///c:/Users/kvred/projects/ai-assistant/memory/retrieval/hybrid_retriever.py)):**
   - Superseding an existing preference/fact marks the older SQLite record `SUPERSEDED`, deletes the stale vector entry from `MemoryVectorStore`, and ensures active records dominate subsequent `recall()` calls.
   - User-initiated `forget()` soft-deletes in SQLite and deletes from the vector store cleanly.
   - `MemoryService` now injects its `store` and `vector_store` directly into `HybridMemoryRetriever`; when Chroma or embeddings raise errors, `HybridMemoryRetriever.search()` smoothly shifts vector weight into structured SQLite weight (`degraded_structured_only`) with zero crashes.

3. **Failed Procedure Strategy Isolation ([layered_memory_manager.py](file:///c:/Users/kvred/projects/ai-assistant/memory/layered_memory_manager.py), [episodic_memory.py](file:///c:/Users/kvred/projects/ai-assistant/memory/episodic_memory.py)):**
   - `LayeredMemoryManager.store_episodic_memory()` clears `successful_strategy` / `tool_sequence` unless `outcome` is verified success (`SUCCESS`, `COMPLETED`, `VERIFIED`), and `search_episodic_memories(..., successful_only=True)` excludes non-successful episodes from strategy promotion.
   - `EpisodicMemoryManager` migrated background episode commits from unbounded `threading.Thread` creation to a bounded `max_workers=1` `ThreadPoolExecutor`, rejects failed/unverified tool logs from reusable workflows, and supports `SAM_DISABLE_BACKGROUND_EPISODIC_LLM` to keep voice latency uncontended.

---

## 4. Session Persistence Across Restarts & Parked Task Diagnostics

1. **Zero-LLM Session Restart Recovery ([manager.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/sessions/manager.py)):**
   - `SessionManager.complete_turn()` persists bounded user/assistant turns to SQLite (`conversation_sessions`) when an isolated or production database is resolved via `resolve_memory_database_path()`.
   - When a fresh `SessionManager` creates an existing `session_id` after process restart, `_restore_persisted_session_locked()` hydrates bounded prior history synchronously from SQLite with **zero LLM calls**, setting `metadata["restored_from_db"] = True`. Fail-closed `TESTING=1` guard prevents touching production DBs in unit tests without an explicit override.

2. **Read-Only Parked Historical Task Diagnostics ([durable_recovery.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/recovery/durable_recovery.py)):**
   - Added `inspect_parked_historical_tasks(task_store=None, stale_after_seconds=3600.0)` to summarize historical `WAITING_FOR_USER` / `"Recovery requires review..."` / `OUTCOME_UNKNOWN` parent records (`parked_historical_count`, `live_waiting_count`, age seconds, read-only guarantee) without mutating or deleting live database state.
