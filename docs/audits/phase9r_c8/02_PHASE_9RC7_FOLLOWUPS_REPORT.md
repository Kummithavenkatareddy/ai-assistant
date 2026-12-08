# Phase 9R-C7 Follow-Ups & Runtime Lifecycle Hardening Report (`9R-C8.1`)

**Phase:** `9R-C8` (Wave `9R-C8.1`)
**Branch:** `agents-hardening` (Base HEAD: `33e50d47c2adc95a9a0c6349118d19cc6cd5125f`)

---

## 1. Summary of Resolved Phase 9R-C7 Follow-Up Items

All six runtime lifecycle, concurrency, and provenance follow-ups deferred from Phase `9R-C7` were implemented in Wave `9R-C8.1` and verified via dedicated unit tests ([`test_phase9r_c8_followups.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/events/test_phase9r_c8_followups.py)) and the Phase `9R-C8` runtime probe (`scratch/run_probe_9rc8.py` Scenarios `51–54`):

| # | Follow-Up Defect / Risk | Canonical Fix Implemented | Key Symbols / Files |
|---|---|---|---|
| 1 | Unbounded `non_blocking` async dispatch queue in `EventBus` | Bounded queue with `MAX_PENDING_ASYNC = 256`, per-owner `_async_generation` cleanup inside `unsubscribe_all()`, overflow counter `_async_dropped_count`, and `async_pending` / `max_pending_async` stats exposed via `get_stats()` | [`events/bus.py`](file:///c:/Users/kvred/projects/ai-assistant/events/bus.py) |
| 2 | Isolated multi-runtime shutdown could reset peer runtime's memory singletons | Added `MemoryService.reset_instance()` and `target_db_path`-scoped `reset_memory_singletons(target_db_path=...)` wired through `bootstrap/lifecycle.py:shutdown()` | [`memory/__init__.py`](file:///c:/Users/kvred/projects/ai-assistant/memory/__init__.py), [`memory/service/memory_service.py`](file:///c:/Users/kvred/projects/ai-assistant/memory/service/memory_service.py), [`bootstrap/lifecycle.py`](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/lifecycle.py) |
| 3 | Global callback registration leaked across concurrent isolated runtimes | Added `ContextVar` runtime scopes alongside global fallback resolvers so isolated runtimes bind callbacks strictly within their context | `request_id_resolver_scope` ([`events/state.py`](file:///c:/Users/kvred/projects/ai-assistant/events/state.py)), `gemini_context_builder_scope` ([`providers/llm/gemini_client.py`](file:///c:/Users/kvred/projects/ai-assistant/providers/llm/gemini_client.py)), `audio_egress_scope` ([`interaction/voice/tts.py`](file:///c:/Users/kvred/projects/ai-assistant/interaction/voice/tts.py)), `active_project_resolver_scope` ([`memory/episodic_memory.py`](file:///c:/Users/kvred/projects/ai-assistant/memory/episodic_memory.py)) |
| 4 | Unpooled HTTP vision calls & leaked provider HTTP sessions on shutdown | Switched `OpenAICompatibleAdapter.vision()` to pooled `self._session.post()`, added `LocalProvider.close()` closing old adapters on refresh, tracked HTTP providers in `providers/llm/factory.py:close_provider_sessions()`, and wired `close_provider_sessions()` into `shutdown()` | [`providers/llm/adapters.py`](file:///c:/Users/kvred/projects/ai-assistant/providers/llm/adapters.py), [`providers/llm/local_provider.py`](file:///c:/Users/kvred/projects/ai-assistant/providers/llm/local_provider.py), [`providers/llm/factory.py`](file:///c:/Users/kvred/projects/ai-assistant/providers/llm/factory.py), [`bootstrap/lifecycle.py`](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/lifecycle.py) |
| 5 | Stale voice turn could commit across lock-free `ConversationSession` window | Added `_turn_epoch` and post-lock generation/epoch/state validity re-checks across lock-free `speak()`, `Layer1IntentRouter.classify()`, `PROCESSING` transition, and `_submit_to_pipeline()` boundaries | [`interaction/voice/session.py`](file:///c:/Users/kvred/projects/ai-assistant/interaction/voice/session.py) |
| 6 | WhatsApp provenance & hardcoded `contacts.db` path | `pre_resolved_identity` now unconditionally updates `self._last_resolved_identity`; removed hardcoded `_DB_PATH = os.path.join(_REPO_ROOT, "database", "contacts.db")` and routed `ContactDB` exclusively through `persistence.database.resolve_contacts_database_path()` + `persistence.migrations.ensure_contacts_schema()` | [`capabilities/whatsapp/driver.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/whatsapp/driver.py), [`capabilities/whatsapp/contacts_db.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/whatsapp/contacts_db.py) |

---

## 2. Verification Coverage (`9R-C8.1`)

- **Pytest (`test_phase9r_c8_followups.py`):** 6 dedicated tests covering:
  - `test_event_bus_bounds_non_blocking_async_queue`
  - `test_isolated_runtime_shutdown_does_not_clobber_other_runtime_memory`
  - `test_conversation_session_discards_stale_turn_across_lock_free_gap`
  - `test_provider_http_sessions_pooled_and_closed_on_shutdown`
  - `test_scoped_callbacks_prevent_cross_runtime_leakage`
  - `test_whatsapp_provenance_pipeline_strip_and_driver_override`
- **Runtime Probe (`scratch/run_probe_9rc8.py` Scenarios `51–54`):**
  - Scenario 51: EventBus bounded async queue enforced (`dropped=24`).
  - Scenario 52: Isolated Runtime A shutdown preserves Runtime B memory manager.
  - Scenario 53: ConversationSession discards invalidated turn across lock-free L1 gap.
  - Scenario 54: Provider HTTP sessions pooled and closed cleanly via factory.
