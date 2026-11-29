# Phase 9R-C9 — Backend Package Consolidation & Retirement Report (`05`)

**Summary:** Retired `154` compatibility shims and dormant legacy modules (`0` unexpected Class A/C entries remaining in [04_COMPATIBILITY_RETIREMENT_REGISTER.csv](04_COMPATIBILITY_RETIREMENT_REGISTER.csv)) across `6` controlled waves without losing behavioral coverage.

---

## 1. Shim Retirement Waves (Batches 1–6)

| Wave | Scope Retired | Count | Canonical Replacement Packages |
| :--- | :--- | :---: | :--- |
| Batches 1–2 | `execution/agents/*`, `core/orchestrator.py`, `core/planner/*`, `core/scheduler/*`, `core/task_graph/*`, `orchestration/planning/browser_planner.py` | 23 | `agents/`, `orchestration/{orchestrator,planning,scheduling,task_graph}/`, `capabilities/browser/task_planner.py` |
| Batches 3–4 | `core/agent_harness.py`, `core/resources/*`, `core/task_state_store.py`, `execution/tools/{builtins,request}.py`, `execution/security/path_sanitizer.py`, `core/event_bus.py`, `core/events.py`, `core/user_event_stream.py`, `core/unified_input_pipeline.py`, `core/context/*`, `core/context_assembler.py`, `core/session/*`, `core/interaction/*`, `core/pending_interaction.py`, `core/confirmation_manager.py`, `core/conversation_manager.py`, `core/task_ownership_resolver.py`, `core/workflow_state_machine.py`, `interaction/routing/types.py` | 36 | `execution/harness.py`, `execution/resources/*`, `persistence/task_state_store.py`, `contracts/action_schema.py`, `capabilities/filesystem/path_sanitizer.py`, `events/{bus,state,user_stream}.py`, `interaction/{input_pipeline,context,sessions,routing,pending,conversation}/`, `workflows/base/state_machine.py` |
| Batches 5–6 | `services/voice/*`, `pipelines/voice/*`, `providers/wakeword/detector.py`, `execution/adapters/*`, `execution/drivers/*`, `execution/verification/{browser,browser_manager,desktop,filesystem,spotify,whatsapp}.py`, `core/capability_registry.py`, `workflows/{browser,spotify,whatsapp}/workflow.py` | 92 | `interaction/voice/*`, `services/wakeword/engine.py`, `capabilities/{browser,whatsapp,terminal,spotify,desktop,filesystem,vscode,antigravity,utilities}/`, `capabilities/registry.py`, `contracts/capability.py` |

- Also simplified `execution/verification/__init__.py` (removed capability `_LAZY_EXPORTS`), `core/__init__.py` (removed `_HARNESS_EXPORTS`), `services/wake_word_service.py` (switched directly to `SamWakeWordEngine`), and `services/assistant_manager.py` (switched directly to `get_tts_service()`, retiring `services/audio/speech_worker.py`).

---

## 2. Dormant Legacy Module Retirement (`Wave 9R-C9.4`)

1. **`core/agent_pool.py` Retired:** Zero production callers (`Orchestrator` panel state delegates solely to `events/projections/agents.py`). Fixture cleanup performed across `tests/execution/test_generic_browser_automation.py`, `tests/orchestration/test_phase_c_orchestration.py`, `tests/workflows/test_orchestration_reliability.py`, and behavioral worker/concurrency/cancellation invariants migrated to `tests/orchestration/test_worker_projection.py`.
2. **`core/conversation_task_router.py` Retired:** Zero production callers. Preserved behavioral routing/arbitration/waiting-for-user/confirmation/telemetry safeguards onto canonical `MainAgent`, `UnifiedInputPipeline`, `Layer1IntentRouter`, `PendingInteractionResolver`, `TaskOwnershipResolver`, `Orchestrator`, and `TaskStateStore` across `11` migrated test files, `tests/interaction/test_canonical_input_routing.py`, and `scripts/smoke_test_waiting_for_user_phase13.py`.
3. **Zero-Caller Dormant Stubs & Root Clutter Removed:** Deleted `core/app_intelligence.py`, `core/hardware_inspector.py`, `core/interfaces/assistant_interface.py`, `core/llm_providers/ollama_client.py`, `services/greeting_engine.py`, `services/vision/vision_actions.py`, `workflows/cross_app/*`, and untracked root `debug_p019_exact_production_pcm.wav` / `debug_p020_exact_production_pcm.wav`.
