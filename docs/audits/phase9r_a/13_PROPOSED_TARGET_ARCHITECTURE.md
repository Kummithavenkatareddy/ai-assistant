# SAM — Phase 9R-A Proposed Target Architecture
## Audit Date: 2026-11-25

> [!IMPORTANT] This is a PROPOSED architecture for 9R-B and 9R-C phases. No changes are made in this audit.

---

## 1. Architecture Principles

The target architecture must:

1. **One composition root** — `main.py` owns startup; `server/app.py:lifespan()` owns service wiring
2. **One authoritative input pipeline** — `UnifiedInputPipeline` is the single entry for all user input
3. **Clear agent roles** — Main → Planner → Executor → Verifier, no competing implementations
4. **One orchestration authority** — `Orchestrator` only, no competing ExecutiveAgent or legacy TaskScheduler
5. **One deterministic scheduling authority** — `DeterministicScheduler` only
6. **Canonical task state** — `TaskStateStore` only
7. **Trusted execution** — `ToolCallingLayer` + `ApprovalManager` + `CapabilitySigner`
8. **Durable approval** — `ApprovalManager` with atomic SQLite transactions
9. **Independent verification** — `VerifierAgent` never mutates state
10. **Continuous voice** — Frontend-owned audio, backend intelligence
11. **Cohesive capability modules** — Each capability (browser, Spotify, WhatsApp) is self-contained
12. **Clear dependency direction** — contracts → core → execution → security → server → services
13. **Isolated testing** — Each layer testable in isolation
14. **Future capability extension** — New capabilities don't require core modifications

---

## 2. Proposed Directory Structure

```
ai-assistant/
├── main.py                         # Entry point: starts server + AssistantManager
├── requirements.txt
├── pytest.ini
├── .env.example
│
├── config/                         # Configuration (unchanged)
│   ├── settings.py
│   ├── settings.json
│   ├── models_config.json
│   └── apps.json
│
├── contracts/                      # Shared runtime-neutral contracts (unchanged)
│   ├── action_result.py
│   ├── action_schema.py
│   ├── schemas.py
│   ├── task_state.py
│   ├── task_graph.py
│   ├── tool.py                     # BaseTool (Template Method)
│   ├── execution_identity.py
│   ├── timeouts.py
│   ├── context.py
│   ├── vision.py
│   └── agents/                     # Agent interface contracts
│       ├── intent.py               # IntentDecisionContract
│       ├── planner.py              # IPlanner
│       ├── execution.py            # IExecutionAgent, StepExecutionReport
│       ├── verifier.py             # IVerifier
│       └── orchestration.py        # OrchestrationRequest/Response
│
├── core/                           # Core application logic (RESTRUCTURED)
│   ├── orchestration/              # Orchestration (extracted from monolithic core)
│   │   ├── orchestrator.py         # Central Orchestrator (from core/orchestrator.py)
│   │   ├── input_pipeline.py       # UnifiedInputPipeline (from core/unified_input_pipeline.py)
│   │   └── conversation_router.py  # ConversationTaskRouter
│   ├── scheduling/                 # Scheduling (from core/scheduler/)
│   │   ├── scheduler.py            # DeterministicScheduler
│   │   ├── interfaces.py
│   │   └── models.py
│   ├── task_graph/                 # Task graph (unchanged from core/task_graph/)
│   │   ├── task.py
│   │   ├── task_graph.py
│   │   ├── states.py
│   │   └── validator.py
│   ├── persistence/                # Task state persistence (from core/task_state_store.py)
│   │   └── task_state_store.py
│   ├── context/                    # Context management (from core/context/, core/session/)
│   │   ├── session_context.py
│   │   ├── request_context.py
│   │   └── task_context.py
│   ├── cancellation/               # Cancellation tokens (unchanged)
│   │   └── token.py
│   ├── resources/                  # Resource management (unchanged)
│   │   ├── resource_manager.py
│   │   ├── resource.py
│   │   └── desktop_focus.py
│   ├── routing/                    # Intent and fast routing
│   │   ├── fast_router.py
│   │   ├── intent_router.py
│   │   └── interaction/
│   ├── skills/                     # Declarative skills and policy (unchanged)
│   │   ├── registry.py
│   │   ├── policy_engine.py
│   │   └── schema.py
│   ├── events/                     # Unified event system
│   │   ├── event_bus.py            # Unified EventBus
│   │   └── emit.py                 # emit_event() as thin wrapper
│   ├── harness/                    # Execution harness (from core/agent_harness.py)
│   │   └── agent_harness.py
│   └── exceptions.py
│
├── agents/                         # Production agent implementations (from execution/agents/)
│   ├── main_agent.py               # Intent classification (PydanticAI)
│   ├── planner_agent.py            # Task graph planning (IPlanner)
│   ├── execution_agent.py          # Step execution (IExecutionAgent)
│   └── verifier_agent.py           # Outcome verification (IVerifier)
│
├── tools/                          # Tool execution infrastructure (from execution/tools/)
│   ├── calling_layer.py            # ToolCallingLayer
│   ├── registry.py                 # ToolRegistry
│   ├── builtins.py                 # Default tool registration
│   └── request.py
│
├── security/                       # Security subsystem (unchanged)
│   ├── approval_manager.py
│   ├── capability.py
│   ├── permission_manager.py
│   ├── audit_ledger.py
│   ├── filesystem_policy.py
│   ├── log_redaction.py
│   └── path_sanitizer.py           # Moved from execution/security/
│
├── capabilities/                   # Self-contained capability modules
│   ├── browser/                    # Browser automation (consolidated)
│   │   ├── adapter.py              # BaseTool adapter (from execution/adapters/browser.py)
│   │   ├── driver/                 # Chrome driver (from execution/drivers/browser/)
│   │   │   ├── controller.py
│   │   │   └── [chrome modules]
│   │   ├── intelligence/           # Decision engine, semantic resolver
│   │   │   ├── decision_engine.py
│   │   │   └── [from capabilities/browser/]
│   │   └── verification.py         # Verifier (from execution/verification/browser.py)
│   ├── spotify/                    # Spotify capability (consolidated)
│   │   ├── adapter.py              # BaseTool adapter
│   │   ├── driver/                 # Spotify driver
│   │   └── verification.py
│   ├── whatsapp/                   # WhatsApp capability (consolidated)
│   │   ├── adapter.py              # BaseTool adapter
│   │   ├── driver/                 # WhatsApp driver
│   │   └── verification.py
│   ├── desktop/                    # Desktop/terminal capability (consolidated)
│   │   ├── adapter.py
│   │   ├── driver/
│   │   └── verification.py
│   └── filesystem/                 # Filesystem capability (from execution/adapters/files.py)
│       ├── adapter.py
│       └── verification.py
│
├── providers/                      # LLM and STT providers (unchanged)
│   ├── llm/
│   └── stt/
│
├── server/                         # FastAPI server (unchanged)
│   ├── app.py
│   ├── router.py
│   ├── ws.py
│   ├── auth.py
│   ├── lifecycle.py
│   ├── audio_ingress.py
│   └── schemas.py
│
├── services/                       # Application services (refactored)
│   ├── startup/                    # Application startup coordinator
│   │   └── assistant_startup.py    # Extracted from AssistantManager.start()
│   ├── voice/                      # Voice pipeline services (consolidated)
│   │   ├── conversation_session.py
│   │   ├── wake_word_service.py
│   │   ├── speech_service.py
│   │   ├── tts_service.py
│   │   └── voice_session_manager.py
│   ├── audio/                      # Audio hardware services (unchanged)
│   │   ├── audio_input_runtime.py
│   │   └── audio_runtime.py
│   └── memory/                     # Memory subsystem (from memory/)
│       ├── memory_manager.py
│       └── episodic_memory.py
│
├── pipelines/voice/                # Voice pipeline (unchanged)
│   ├── pipeline.py
│   ├── speech_input_runtime.py
│   ├── tts_runtime.py
│   └── quality_gate.py
│
├── frontend/                       # React + TypeScript frontend (unchanged structure)
│   └── src/
│       ├── App.tsx                  # Split into focused sub-components
│       ├── components/
│       ├── services/
│       ├── hooks/
│       └── types/
│
├── src-tauri/                      # Tauri 2 Rust host (unchanged)
│
├── tests/                          # Test suite (reorganized to mirror source)
│   ├── conftest.py
│   ├── contracts/
│   ├── core/
│   ├── agents/
│   ├── tools/
│   ├── security/
│   ├── capabilities/
│   ├── server/
│   ├── services/
│   └── e2e/
│
├── docs/                           # Authoritative documentation
│   ├── ARCHITECTURE.md             # Updated (replace outdated root-level file)
│   ├── DECISIONS.md
│   ├── SECURITY_ARCHITECTURE.md
│   ├── DEVELOPMENT_GUIDE.md
│   ├── TESTING_GUIDE.md
│   └── audits/                     # Phase audit reports
│
└── scripts/                        # Development scripts
```

---

## 3. Dependency Rules Per Layer

| Layer | Allowed Dependencies | Prohibited Dependencies |
|---|---|---|
| `contracts/` | Python stdlib, Pydantic | NOTHING else in project |
| `core/` | `contracts/`, stdlib, Pydantic | `agents/`, `capabilities/`, `server/`, `services/` |
| `agents/` | `contracts/`, `core/`, `providers/` | `server/`, `services/`, `capabilities/` direct |
| `tools/` | `contracts/`, `core/`, `security/` | `agents/`, `server/`, `services/` |
| `security/` | `contracts/`, stdlib | `agents/`, `server/`, `services/`, `capabilities/` |
| `capabilities/` | `contracts/`, `core/`, `tools/`, `security/`, `providers/` | `server/`, `services/`, other capabilities |
| `providers/` | `contracts/`, stdlib, external SDKs | `core/`, `agents/`, `server/` |
| `server/` | `contracts/`, `core/`, `security/`, stdlib | `agents/`, `capabilities/` direct |
| `services/` | ALL layers (composition root) | External services directly (use providers) |

---

## 4. Key Changes from Current State

| Change | From | To | Reason |
|---|---|---|---|
| Delete legacy orchestrator | `core/executive_agent.py` | Removed | SUPERSEDED by Orchestrator |
| Delete legacy scheduler | `core/task_scheduler.py` | Removed | SUPERSEDED by DeterministicScheduler |
| Delete legacy harness | `core/harness/harness.py` | Removed | SUPERSEDED by AgentHarness |
| Move agents | `execution/agents/` | `agents/` | Better name reflects role |
| Move tools | `execution/tools/` | `tools/` | Cleaner separation |
| Consolidate browser | `capabilities/browser/`, `execution/adapters/browser.py`, `execution/drivers/browser/` | `capabilities/browser/` | Cohesive module |
| Consolidate WhatsApp | Fragmented | `capabilities/whatsapp/` | Cohesive module |
| Consolidate Spotify | Fragmented | `capabilities/spotify/` | Cohesive module |
| Split AssistantManager | `services/assistant_manager.py` (907 LOC) | Startup + voice services | Separation of concerns |
| Unify event system | `core/events.py` + `core/event_bus.py` | `core/events/event_bus.py` | Single system |
| Move path sanitizer | `execution/security/path_sanitizer.py` | `security/path_sanitizer.py` | Belongs in security |
| Restructure core/ | Flat 65-file directory | Sub-directories by concern | Navigability |
| Deprecate workflows/ | `workflows/` | Merged into `capabilities/` | Legacy duplication |
