# SAM — Phase 9R-A Repository Tree
## Audit Date: 2026-11-25 | Branch: agents-hardening | HEAD: 33e50d47

---

## 1. Git Checkpoint

| Property | Value |
|---|---|
| Branch | `agents-hardening` |
| HEAD | `33e50d47c2adc95a9a0c6349118d19cc6cd5125f` |
| Working tree clean? | **YES** — no modified tracked files, no staged changes |
| Untracked first-party files | None of significance (scratch/chrome_profile is a browser session artifact) |

**Last 15 commits:**
```
33e50d4 feat: implement core agent framework contracts, execution pipeline, and frontend components
356c532 feat: implement phase 8 and phase 9 core orchestration and frontend components
b7dacaa Migrated UI from PySide6 to React + vite
843df04 feat: implement secure modular agent architecture with trusted approvals and sandboxing
4bd93e4 feat: add comprehensive AI assistant core architecture, execution drivers, and test suite
0a42035 browser automation hardened.
5f727d0 browser automation integrated with DOM
53e0c34 Whatsapp automation -sending message feature implemented
bd89e2a Spotify automation fixed
414725e Orchestrator hardening in reasoning a complex task
e530b4f Configuration setup for development
560ab17 Multi agents implemented.
1aa9b93 Voice pipeline fix
8e30d8a Migrated to clean layered and modular structure.
e903c6b Before restructuring the layer
```

> [!NOTE] The historical Phase 9D baseline commit `356c5321` is 2 commits behind HEAD `33e50d47`, meaning 1 additional commit (`33e50d4`) was applied after Phase 9D. The git diff is clean — no pending changes.

---

## 2. Excluded Directories (Non-First-Party)

| Directory | Purpose | Approx Size | Should be .gitignored? |
|---|---|---|---|
| `agent/` | Python 3.14 virtual environment (all installed packages) | ~2.5 GB | **YES — currently tracked by git** |
| `__pycache__/` | Python bytecode cache | ~5 MB | YES — currently .gitignored |
| `.pytest_cache/` | pytest result cache | ~1 MB | YES — currently .gitignored |
| `frontend/node_modules/` | npm packages | ~500 MB | YES — currently .gitignored |
| `src-tauri/target/` | Rust build artifacts | ~2 GB | YES — not in git |
| `dist/` | Tauri packaged application output | ~200 MB | YES — not in git |
| `scratch/chrome_profile/` | Chrome browser automation session data | ~50 MB | **Should be .gitignored — currently tracked** |
| `cache/` | Runtime application cache directory | ~10 MB | YES — data directory |
| `logs/` | Runtime application logs | Variable | YES — runtime data |
| `database/` | SQLite WAL database (memory.db) | ~12.5 MB | YES — runtime data (do not delete) |
| `models/` | Downloaded ONNX/ML model weights | ~1-5 GB | YES — large binary data |

> [!WARNING] `agent/` (Python virtual environment) is committed to git, adding ~2.5 GB to the repository. This is a critical structural problem — it makes the repository unusable by most tooling and extremely slow to clone. This should be excluded via `.gitignore` and replaced with a `requirements.txt` + environment setup script.

> [!WARNING] `scratch/chrome_profile/` is a Chrome browser automation session profile committed to git. It contains binary blobs, extension data, and potentially sensitive cookies. It should be removed from git tracking.

---

## 3. Complete First-Party Directory Tree

```
ai-assistant/                           # Repository root
├── .agents/                            # Agent configuration rules
│   └── rules/                          # AGY rules for this workspace
├── .sam_trash/                         # Soft-delete holding area (8-Nov-2026)
├── assets/                             # Static build assets
│   └── icon.ico
├── build_packaging/                    # Tauri sidecar build scripts
│   ├── build_sidecar.py
│   └── sam-backend.spec
├── capabilities/                       # Application capability modules
│   ├── __init__.py
│   ├── browser/                        # Browser automation capability
│   │   ├── __init__.py
│   │   ├── adapters/                   # Site-specific browser adapters
│   │   │   ├── __init__.py
│   │   │   ├── base.py
│   │   │   ├── registry.py
│   │   │   └── youtube.py
│   │   ├── search/                     # Website search controllers
│   │   │   ├── __init__.py
│   │   │   ├── adapters/               # Site search adapters
│   │   │   │   ├── __init__.py
│   │   │   │   ├── abhibus_adapter.py
│   │   │   │   ├── amazon_adapter.py
│   │   │   │   ├── bookmyshow_adapter.py
│   │   │   │   ├── google_adapter.py
│   │   │   │   ├── hotstar_adapter.py
│   │   │   │   ├── prime_video_adapter.py
│   │   │   │   └── youtube_adapter.py
│   │   │   ├── website_adapter.py
│   │   │   └── website_search_controller.py
│   │   ├── automation_session.py
│   │   ├── base.py
│   │   ├── capability.py
│   │   ├── context_builder.py
│   │   ├── date_normalizer.py
│   │   ├── decision_engine.py
│   │   ├── discovery.py
│   │   ├── generic/                    # Generic navigation fallbacks
│   │   │   ├── __init__.py
│   │   │   ├── generic_navigation.py
│   │   │   └── generic_search.py
│   │   ├── generic_engine.py
│   │   ├── intent.py
│   │   ├── navigation_lifecycle.py
│   │   ├── observation_provider.py
│   │   ├── recovery.py
│   │   ├── registry.py
│   │   ├── result.py
│   │   ├── semantic_resolver.py
│   │   ├── session.py
│   │   ├── state.py
│   │   ├── task_manager.py
│   │   ├── url_normalizer.py
│   │   ├── validator.py
│   │   └── website_resolver.py
│   ├── spotify/                        # Spotify capability
│   │   ├── __init__.py
│   │   └── capability.py
│   └── whatsapp/                       # WhatsApp capability
│       ├── __init__.py
│       ├── capability.py
│       ├── contact_index.py
│       └── message_formatter.py
├── config/                             # Application configuration
│   ├── apps.json
│   ├── automation.yaml
│   ├── config_schema.json
│   ├── models_config.json
│   ├── settings.json
│   └── settings.py
├── contracts/                          # Shared architecture contracts (runtime-neutral)
│   ├── __init__.py
│   ├── action_result.py
│   ├── action_schema.py
│   ├── agents/                         # Agent interface contracts
│   │   ├── __init__.py
│   │   ├── base.py
│   │   ├── coordinator.py
│   │   ├── execution.py
│   │   ├── executor.py
│   │   ├── intent.py
│   │   ├── orchestration.py
│   │   ├── planner.py
│   │   ├── planning.py
│   │   ├── verification.py
│   │   └── verifier.py
│   ├── browser.py
│   ├── context.py
│   ├── decision_routing.py
│   ├── execution_identity.py
│   ├── schemas.py
│   ├── task_graph.py
│   ├── task_state.py
│   ├── timeouts.py
│   ├── tool.py
│   └── vision.py
├── core/                               # Core application logic (LARGE — see note)
│   ├── __init__.py
│   ├── agent_harness.py                # [1,189 LOC] Execution harness
│   ├── agent_pool.py                   # Legacy agent pool
│   ├── app_intelligence.py
│   ├── app_resolver.py
│   ├── cancellation/                   # Cancellation token system
│   │   ├── __init__.py
│   │   └── token.py
│   ├── canonical_task.py
│   ├── capability_registry.py
│   ├── confirmation_manager.py
│   ├── context/                        # Context management
│   │   ├── __init__.py
│   │   ├── adapter.py
│   │   ├── manager.py
│   │   ├── policies.py
│   │   └── types.py
│   ├── context_assembler.py
│   ├── conversation_manager.py
│   ├── conversation_task_router.py
│   ├── coordinator/                    # V2 coordinator (new)
│   │   ├── __init__.py
│   │   ├── coordinator.py              # [436 LOC]
│   │   ├── interfaces.py
│   │   ├── results.py
│   │   └── router.py
│   ├── deadline_manager.py
│   ├── desktop_context_manager.py
│   ├── event_bus.py
│   ├── events.py
│   ├── exceptions.py
│   ├── execution_failure.py
│   ├── executive_agent.py              # [3,012 LOC] LEGACY GOD FILE
│   ├── fast_router.py
│   ├── goal.py
│   ├── hardware_inspector.py
│   ├── harness/                        # Legacy harness namespace
│   │   ├── __init__.py
│   │   └── harness.py                  # [284 LOC] Legacy SamHarness
│   ├── integration/                    # Integration adapters
│   │   ├── __init__.py
│   │   ├── controlled_adapters.py
│   │   ├── production_adapter.py
│   │   └── runtime.py
│   ├── intent_result.py
│   ├── intent_router.py
│   ├── interaction/                    # Interaction classification
│   │   ├── __init__.py
│   │   ├── laya_classifier.py
│   │   ├── pending_interaction_resolver.py
│   │   ├── router.py
│   │   └── types.py
│   ├── interfaces/
│   │   └── assistant_interface.py
│   ├── latency_instrumentation.py
│   ├── lifecycle_manager.py
│   ├── llm_providers/
│   │   └── ollama_client.py
│   ├── llm_router.py
│   ├── local_model_engine.py
│   ├── models.py
│   ├── multi_level_decision_router.py
│   ├── orchestrator.py                 # [2,700 LOC] Central orchestrator
│   ├── pending_interaction.py
│   ├── planner/                        # V2 planner namespace
│   │   ├── __init__.py
│   │   ├── interfaces.py
│   │   ├── planner.py
│   │   ├── schemas.py
│   │   ├── task_graph_planner.py
│   │   └── validator.py
│   ├── proactive_engine.py
│   ├── prompt_builder.py
│   ├── request_context.py
│   ├── resources/                      # Resource lock management
│   │   ├── __init__.py
│   │   ├── desktop_focus.py
│   │   ├── errors.py
│   │   ├── lock_manager.py
│   │   ├── resource.py
│   │   └── resource_manager.py
│   ├── runtime_mode.py
│   ├── scheduler/                      # V2 deterministic scheduler
│   │   ├── __init__.py
│   │   ├── interfaces.py
│   │   ├── models.py
│   │   └── scheduler.py               # [1,601 LOC] DeterministicScheduler
│   ├── session/                        # Session management
│   │   ├── __init__.py
│   │   ├── context.py
│   │   ├── contracts.py
│   │   └── manager.py
│   ├── skills/                         # Declarative skills and policy engine
│   │   ├── __init__.py
│   │   ├── policy_engine.py
│   │   ├── registry.py
│   │   └── schema.py
│   ├── slot_types.py
│   ├── system_events/                  # System event types
│   │   ├── __init__.py
│   │   ├── event.py
│   │   ├── event_types.py
│   │   └── metadata.py
│   ├── task_context.py
│   ├── task_context_index.py
│   ├── task_graph/                     # Task graph domain model
│   │   ├── __init__.py
│   │   ├── engine.py
│   │   ├── errors.py
│   │   ├── states.py
│   │   ├── task.py
│   │   ├── task_graph.py
│   │   └── validator.py
│   ├── task_lifecycle.py
│   ├── task_ownership_resolver.py
│   ├── task_scheduler.py              # [1,772 LOC] LEGACY SCHEDULER
│   ├── task_state_store.py            # [2,390 LOC] Authoritative task persistence
│   ├── unified_input_pipeline.py      # [717 LOC] Input ingestion
│   ├── user_event_stream.py
│   ├── vision_interfaces.py
│   ├── vision_manager.py
│   ├── workflow_context.py
│   ├── workflow_engine.py
│   ├── workflow_planner.py
│   └── workflow_state_machine.py
├── database/                           # SQLite database directory
│   └── memory.db                       # Canonical runtime database (12.5 MB, 25 tables)
├── docs/                               # Documentation
│   ├── PRD.md
│   ├── architecture.md
│   ├── configuration.md
│   ├── design.md
│   ├── rules.md
│   └── audits/
│       ├── phase9a/
│       │   ├── PHASE_9A_CORE_FRAMEWORK_AUDIT.md
│       │   ├── PHASE_9A_EXECUTIVE_SUMMARY.md
│       │   ├── PHASE_9A_GAP_REGISTER.md
│       │   ├── PHASE_9A_IMPLEMENTATION_ROADMAP.md
│       │   ├── PHASE_9A_PRODUCTION_CALL_PATHS.md
│       │   └── PHASE_9A_TEST_BASELINE.md
│       └── phase9r_a/                  # THIS AUDIT
│           └── [current deliverables]
│       implementation/
│           ├── phase9b/ (4 reports)
│           ├── phase9c/ (5 reports)
│           └── phase9d/ (5 reports)
├── execution/                          # Execution layer
│   ├── __init__.py
│   ├── adapters/                       # Tool adapters (BaseTool implementations)
│   │   ├── __init__.py
│   │   ├── antigravity.py
│   │   ├── browser.py
│   │   ├── desktop.py
│   │   ├── files.py
│   │   ├── safe_writer.py
│   │   ├── spotify.py
│   │   ├── terminal.py
│   │   ├── vscode.py
│   │   ├── weather.py
│   │   └── whatsapp.py
│   ├── agents/                         # Production agent implementations
│   │   ├── __init__.py
│   │   ├── execution_agent.py          # [1,016 LOC] ExecutionAgent (IExecutionAgent)
│   │   ├── main_agent.py               # [782 LOC] MainAgent (intent routing via PydanticAI)
│   │   ├── planner_agent.py            # [221 LOC] PlannerAgent (IPlanner)
│   │   └── verifier_agent.py           # [1,032 LOC] VerifierAgent (IVerifier)
│   ├── drivers/                        # Hardware/OS drivers
│   │   ├── __init__.py
│   │   ├── browser/                    # Chrome browser driver
│   │   │   ├── __init__.py
│   │   │   ├── chrome/                 # Chrome-specific controllers
│   │   │   │   ├── __init__.py
│   │   │   │   ├── chrome_controller.py
│   │   │   │   ├── chrome_navigation_controller.py
│   │   │   │   ├── chrome_process_manager.py
│   │   │   │   ├── chrome_profile_manager.py
│   │   │   │   ├── chrome_state.py
│   │   │   │   └── chrome_window_manager.py
│   │   │   ├── automation_controller.py
│   │   │   ├── automation_manager.py
│   │   │   ├── chrome_cdp_manager.py
│   │   │   ├── chrome_profile.py
│   │   │   ├── chrome_session.py
│   │   │   ├── chrome_window.py
│   │   │   ├── controller.py
│   │   │   ├── deduplication.py
│   │   │   ├── dom_analyzer.py
│   │   │   ├── dom_overlay.py
│   │   │   ├── interaction_manager.py
│   │   │   ├── navigation_manager.py
│   │   │   └── result_extractor.py
│   │   ├── desktop/                    # Windows desktop automation driver
│   │   │   ├── __init__.py
│   │   │   ├── app_actions.py
│   │   │   ├── engine.py
│   │   │   ├── keyboard.py
│   │   │   ├── mouse.py
│   │   │   ├── native.py
│   │   │   ├── queue.py
│   │   │   ├── rollback.py
│   │   │   ├── router.py
│   │   │   ├── safety.py
│   │   │   ├── terminal_actions.py
│   │   │   ├── uia.py
│   │   │   ├── validator.py
│   │   │   ├── vision.py
│   │   │   ├── whatsapp.py
│   │   │   └── window.py
│   │   ├── spotify/                    # Spotify driver
│   │   │   ├── __init__.py
│   │   │   ├── controller.py
│   │   │   ├── driver.py
│   │   │   ├── matcher.py
│   │   │   └── shortcuts.py
│   │   └── whatsapp/                   # WhatsApp driver
│   │       ├── __init__.py
│   │       ├── contact_resolver.py
│   │       ├── contacts_db.py
│   │       ├── driver.py
│   │       └── sender.py
│   ├── security/
│   │   └── path_sanitizer.py
│   ├── tools/                          # Tool execution infrastructure
│   │   ├── __init__.py
│   │   ├── builtins.py
│   │   ├── calling_layer.py            # [1,258 LOC] ToolCallingLayer
│   │   ├── registry.py
│   │   └── request.py
│   └── verification/                   # Verification implementations
│       ├── __init__.py
│       ├── base.py
│       ├── browser.py
│       ├── browser_manager.py
│       ├── desktop.py
│       ├── filesystem.py
│       ├── registry.py
│       ├── spotify.py
│       └── whatsapp.py
├── frontend/                           # React + TypeScript frontend
│   ├── index.html
│   ├── package.json
│   ├── package-lock.json
│   ├── postcss.config.js
│   └── src/
│       ├── App.tsx                     # [905 LOC] Root application component
│       ├── components/
│       │   ├── agents/
│       │   │   └── AgentsView.tsx
│       │   ├── approvals/
│       │   │   └── ApprovalCard.tsx
│       │   ├── common/
│       │   │   ├── Header.tsx
│       │   │   └── [other common components]
│       │   ├── conversation/
│       │   │   ├── MessageList.tsx
│       │   │   └── PromptInput.tsx
│       │   ├── diagnostics/
│       │   │   └── SystemDiagnostics.tsx
│       │   ├── files/
│       │   │   └── FilesView.tsx
│       │   ├── settings/
│       │   │   └── SettingsView.tsx
│       │   ├── tasks/
│       │   │   ├── TaskDetailModal.tsx
│       │   │   └── TaskList.tsx
│       │   ├── timeline/
│       │   │   └── ActivityTimeline.tsx
│       │   ├── visual/
│       │   │   ├── ParticleBackground.tsx
│       │   │   └── __tests__/
│       │   └── voice/
│       │       ├── OperationalOrb.tsx
│       │       ├── VoiceOrb.tsx
│       │       ├── VoiceStateLabel.tsx
│       │       └── [other voice components]
│       ├── hooks/
│       │   ├── useTaskActivity.ts
│       │   └── useWebSocket.ts
│       ├── services/
│       │   ├── api.ts                  # [386 LOC] REST API client
│       │   ├── tauriBridge.ts          # Tauri IPC bridge
│       │   ├── websocketService.ts     # [256 LOC] WebSocket client
│       │   └── audio/
│       │       ├── AudioInputManager.ts   # [554 LOC] Frontend audio capture
│       │       ├── AudioPlaybackManager.ts # [391 LOC] Frontend audio playback
│       │       └── audioProtocol.ts    # [197 LOC] Audio wire protocol
│       ├── state/
│       │   └── orbPresentation.ts
│       └── types/
│           ├── approvals.ts
│           └── events.ts
├── infrastructure/                     # Infrastructure utilities
├── logs/                               # Runtime log directory
│   └── logger.py                       # Logging configuration
├── memory/                             # Memory subsystem
│   ├── [multiple memory modules]
├── models/                             # ML model configuration
├── orchestration/                      # Legacy orchestration stubs
├── pipelines/                          # Voice pipeline
│   └── voice/
│       ├── pipeline.py
│       ├── quality_gate.py
│       ├── speech_input_runtime.py
│       ├── tts_runtime.py
│       └── [other voice pipeline modules]
├── providers/                          # LLM and STT providers
│   ├── llm/
│   │   ├── pydantic_ai_adapter.py      # SAM LLM gateway (PydanticAI)
│   │   └── [other LLM providers]
│   └── stt/
│       └── stt_provider.py
├── scripts/                            # Development and validation scripts
│   ├── benchmark_phase8.py
│   ├── smoke_test_*.py (12 files)
│   ├── validate_*.py (6 files)
│   └── [other scripts]
├── scratch/                            # Scratch development artifacts
│   ├── phase8/ (test artifacts)
│   ├── phase9/ (test artifacts)
│   ├── chrome_profile/ (browser session — should not be tracked)
│   └── [standalone test scripts]
├── security/                           # Security subsystem
│   ├── __init__.py
│   ├── approval_manager.py             # [1,350 LOC] ApprovalManager
│   ├── audit_ledger.py
│   ├── capability.py
│   ├── filesystem_policy.py
│   ├── log_redaction.py
│   └── permission_manager.py
├── server/                             # FastAPI REST + WebSocket server
│   ├── __init__.py
│   ├── app.py                          # FastAPI app factory
│   ├── audio_ingress.py                # Audio chunk ingress endpoint
│   ├── auth.py                         # Token authentication
│   ├── lifecycle.py                    # Uvicorn lifecycle management
│   ├── router.py                       # [879 LOC] REST router
│   ├── schemas.py                      # Pydantic schemas
│   ├── task_presentation.py
│   └── ws.py                           # [730 LOC] WebSocket manager
├── services/                           # Application services
│   ├── __init__.py
│   ├── action_executor.py              # Legacy action executor
│   ├── assistant_manager.py            # [907 LOC] AssistantManager (god class)
│   ├── audio/                          # Audio services
│   │   ├── __init__.py
│   │   ├── audio_input.py
│   │   ├── audio_input_runtime.py
│   │   ├── audio_runtime.py
│   │   ├── audio_utils.py
│   │   ├── input_event.py
│   │   └── [other audio modules]
│   ├── speech_service.py
│   ├── tts_service.py
│   ├── voice/                          # Voice session management
│   │   ├── conversation_session.py     # [779 LOC]
│   │   ├── local_conversation_runtime.py
│   │   ├── speak.py
│   │   └── [other voice services]
│   ├── wake_word_service.py
│   └── wakeword/
│       ├── engine.py
│       └── supervisor.py
├── src-tauri/                          # Tauri 2 Rust native host
│   ├── Cargo.toml
│   ├── Cargo.lock
│   └── src/
│       ├── main.rs
│       └── lib.rs
├── tests/                              # Test suite (171 test files)
│   ├── conftest.py
│   ├── architecture/ (23 tests)
│   ├── capabilities/ (1 test)
│   ├── contracts/ (7 tests)
│   ├── core/ (15 tests)
│   ├── database/ (1 test)
│   ├── e2e/ (3 tests)
│   ├── execution/ (many tests)
│   ├── hardening/ (4 tests)
│   ├── memory/ (8 tests)
│   ├── orchestration/ (6 tests)
│   ├── packaging/ (1 test)
│   ├── pipelines/ (1 test)
│   ├── planning/ (3 tests)
│   ├── providers/ (3 tests)
│   ├── routing/ (5 tests)
│   ├── runtime/ (5 tests)
│   ├── security/ (10 tests)
│   ├── server/ (6 tests)
│   ├── services/ (8 tests)
│   ├── stt/ (3 tests)
│   ├── whatsapp/ (1 test)
│   └── workflows/ (10 tests)
├── tools/                              # Developer tooling
│   ├── test_voice_hardware_smoke.py
│   ├── wakeword_testing/
│   └── wakeword_training/
├── workflows/                          # Legacy workflow state machines
│   ├── __init__.py
│   ├── base/
│   ├── browser/
│   ├── cross_app/
│   ├── spotify/
│   └── whatsapp/
├── .env                                # Local secrets (not in git for security)
├── .env.example                        # Environment variable template
├── .gitignore
├── ARCHITECTURE.md                     # OUTDATED — references PySide6
├── DECISIONS.md
├── MIGRATION_MASTER_PLAN.md
├── MIGRATION_PROGRESS.md
├── README.md
├── SECURITY_ARCHITECTURE.md
├── TESTING_REPORT.md
├── app-icon.png
├── build.py
├── main.py                             # Application entry point
├── pytest.ini
└── requirements.txt
```

---

## 4. Simplified Architecture-Oriented Directory Tree

```
ai-assistant/
├── main.py                     # Single application entry point
├── requirements.txt            # Python dependencies
├── config/                     # Configuration (settings, models, apps)
├── contracts/                  # Shared architecture contracts (runtime-neutral)
│   └── agents/                 # Agent interface contracts
├── core/                       # Core application logic
│   ├── orchestrator.py         # Central orchestrator [ACTIVE]
│   ├── executive_agent.py      # Legacy orchestrator [LEGACY - 3012 LOC]
│   ├── task_scheduler.py       # Legacy scheduler [LEGACY - 1772 LOC]
│   ├── task_state_store.py     # Authoritative task persistence
│   ├── unified_input_pipeline.py # Input ingestion boundary
│   ├── agent_harness.py        # Execution harness
│   ├── scheduler/              # V2 deterministic scheduler [ACTIVE]
│   ├── planner/                # V2 planner [ACTIVE]
│   ├── coordinator/            # V2 coordinator [ACTIVE]
│   ├── task_graph/             # Task graph domain model
│   ├── cancellation/           # Cancellation tokens
│   ├── resources/              # Resource lock management
│   ├── skills/                 # Declarative skills & policy engine
│   ├── session/                # Session management
│   └── interaction/            # Interaction classification
├── execution/                  # Execution layer
│   ├── agents/                 # Production agents (Main, Planner, Executor, Verifier)
│   ├── adapters/               # Tool adapter implementations
│   ├── drivers/                # Hardware drivers (browser, desktop, spotify, whatsapp)
│   ├── tools/                  # Tool registry and calling layer
│   ├── verification/           # Verification implementations
│   └── security/               # Path sanitizer
├── security/                   # Security subsystem
│   ├── approval_manager.py     # Human approval lifecycle
│   ├── capability.py           # ExecutionCapability (signed tokens)
│   └── permission_manager.py   # Permission evaluation
├── server/                     # FastAPI REST + WebSocket server
├── services/                   # Application services
│   ├── assistant_manager.py    # Service orchestrator [GOD CLASS - needs split]
│   ├── audio/                  # Audio services
│   └── voice/                  # Voice session management
├── providers/                  # LLM and STT providers
├── pipelines/voice/            # Voice pipeline
├── capabilities/               # Application capability modules
│   ├── browser/                # Browser automation capability
│   ├── spotify/                # Spotify capability
│   └── whatsapp/               # WhatsApp capability
├── memory/                     # Memory subsystem
├── workflows/                  # Legacy workflow state machines [LEGACY]
├── frontend/                   # React + TypeScript frontend
│   └── src/
│       ├── App.tsx             # Root component [905 LOC - needs split]
│       ├── components/         # UI components
│       ├── services/           # API, WebSocket, Audio clients
│       ├── hooks/              # React hooks
│       ├── types/              # TypeScript type definitions
│       └── state/              # State management
├── src-tauri/                  # Tauri 2 Rust native host
├── tests/                      # Test suite (171 test files)
├── docs/                       # Documentation and audit reports
├── scripts/                    # Development and smoke test scripts
└── tools/                      # Developer tooling (wakeword)
```

---

## 5. Inventory Statistics

| Metric | Count |
|---|---|
| Total git-tracked files (all) | 1,406 |
| Total git-tracked files (excl. scratch/chrome_profile) | ~600 |
| First-party Python files (tracked, excl. agent/ venv) | ~625 |
| First-party TypeScript/TSX files | ~43 |
| First-party Rust files | ~6 |
| First-party test files | ~171 |
| First-party documentation files | ~35 |
| First-party configuration files | ~20 |
| First-party scripts | ~40 |
| Virtual environment (agent/) Python files | ~10,000+ |
| Scratch/chrome_profile files | ~200+ |
