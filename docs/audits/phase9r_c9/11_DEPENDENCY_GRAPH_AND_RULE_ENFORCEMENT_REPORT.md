# Phase 9R-C9 — Dependency Graph & Rule Enforcement Report (`11`)

---

## 1. Identical-Configuration AST Dependency Metrics (`scratch/metrics_9rc9.json`)

| Metric | Phase `9R-C9` Final Value |
| :--- | :---: |
| Production Python Modules | **408** |
| Internal Import Edges | **1,322** |
| Strongly Connected Components (size > 1) | **6** |
| Largest Dependency SCC (`max_scc`) | **45** |
| Total Cycle Member Modules | **86** |
| Pure Layers (`contracts/`, `bootstrap/`, `events/`) in Cycles | **0** |

---

## 2. Residual Strongly Connected Components Documented

1. **`SCC(45)`** (interaction/voice/orchestration/core/agents/services coordination cluster): Runtime orchestration and voice/conversation session callbacks share lazy or bidirectional references (`agents.main_agent`, `agents.execution_agent`, `orchestration.orchestrator`, `interaction.*`, `providers.{stt,voice}.*`, `services.{assistant_manager,interrupt_router,speech_service,wake_word_service}`, `workflows.base.state_machine`).
2. **`SCC(29)`** (browser subsystem internal cluster): Encapsulated inside `capabilities/browser/*` + `capabilities/desktop/app_actions.py`.
3. **`SCC(5)`** (browser discovery/task manager internal cluster): `capabilities.browser.{discovery, generic_engine, navigation_lifecycle, observation_provider, task_manager}`.
4. **`SCC(3)`** (`interaction.voice.tts` <-> `services.audio.{audio_output,audio_runtime}`).
5. **`SCC(2)`** (`core.desktop_context_manager` <-> `core.vision_manager`).
6. **`SCC(2)`** (`memory.episodic_memory` <-> `memory.memory_manager`).

---

## 3. Enforced Architectural Guardrails (`tests/architecture/test_architecture_rules.py`)

- `test_no_legacy_root_packages_exist`: Verifies deleted pre-9R root directories (`actions/`, `brain/`, `ai/`, `assistant/`, `task_context/`, `browser/`, `whatsapp/`, `vision/`, `wakeword/`, `voice_runtime/`, `speech/`) remain absent.
- `test_no_retired_legacy_files_exist`: Verifies `RETIRED_LEGACY_FILES` (including newly deleted `core/agent_pool.py`, `core/conversation_task_router.py`, `core/app_intelligence.py`, `core/hardware_inspector.py`, `core/interfaces/assistant_interface.py`, `core/llm_providers/ollama_client.py`, `services/greeting_engine.py`, `services/vision/vision_actions.py`, `workflows/cross_app/workflow.py`) remain absent.
- `test_phase9r_c9_compatibility_shims_and_dormant_modules_retired`: Verifies every retired Class A shim package/file (plus `services/audio/speech_worker.py`) stays deleted with zero temporary `allowed_shim_owners` exemptions remaining.
- `test_dependency_cycle_scc_baseline_does_not_grow`: Enforces `0` cycles in `contracts.*`, `bootstrap.*`, `events.*` and tightens ceiling from temporary `<= 65` down to `<= 46` (observed `45`).
- `test_dependency_direction_phase9r_c4..c8_boundaries`: Enforces unique authoritative class definitions (`Orchestrator`, `DeterministicScheduler`, `AgentHarness`, `BaseTool`, `TaskStateStore`, `EventBus`, `UnifiedInputPipeline`, `SessionManager`, `ContextManager`, `ContextAssembler`, `PendingInteractionManager`, `ConfirmationManager`, `Layer1IntentRouter`, `ConversationSession`, `TTSRuntime`, `CapabilityRegistry`, and canonical tool classes) alongside terminal/desktop separation and read-only `server/ws.py`.
