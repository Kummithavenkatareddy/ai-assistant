# 01 — SAM Project Overview (Implementation-Verified)

**Analysis Mode:** Read-only static source audit (no application code modified; no runtime workflows executed)  
**Repository:** `ai-assistant`  
**Git Branch / HEAD:** `automation/browser` @ `fc3ad19` (*feat: implement core AI assistant architecture, browser capabilities, and frontend interface*)  
**Analysis Date:** 2026-12-19  
**Report Audience:** Academic Software Engineering Project Report  

---

## 1. Executive Architecture Summary

SAM (*A Modular Agentic Framework for OS-Level Task Automation*) is implemented as a **headless Python FastAPI backend** paired with a **Tauri 2 + React 19 + TypeScript desktop application** targeting **Windows**. The backend coordinates task automation through a single canonical execution pipeline anchored by a composition root (`bootstrap/composition.py`), a four-agent architecture (`MainAgent`, `PydanticAIPlannerAgent`, `PydanticAIExecutionAgent`, `VerifierAgent`) built on `pydantic-ai-slim==2.66.0`, a central `Orchestrator` delegating to six specialized lifecycle coordinators, a `DeterministicScheduler`, an execution harness (`AgentHarness`), a capability-gated `ToolCallingLayer`, and isolated domain capability packages under `capabilities/`.

Canonical verified step-execution path:

```text
Tauri 2 React UI (REST + WS /ws) / Voice (ConversationSession)
  -> UnifiedInputPipeline.submit()
  -> MainAgent.classify()
  -> Orchestrator.submit_task() / _plan_and_schedule()
  -> Planner -> PydanticAIPlannerAgent.plan_sync() -> PlanValidator.validate()
  -> TaskStateStore (SQLite WAL) + bind_graph_step_identities()
  -> DeterministicScheduler.submit_graph() -> _execute_task_worker()
  -> PydanticAIExecutionAgent.execute_step()
  -> AgentHarness.execute_assigned_step()
  -> ToolCallingLayer.execute_call() / execute_action()
       [PermissionManager + ApprovalManager + CapabilitySigner + ResourceManager + SafetyController]
  -> BaseTool.execute() -> _do_execute()
  -> VerifierAgent.verify() -> VerificationRegistry -> BaseVerifier.verify()
  -> OutcomeEvaluationService.finalize_parent()
  -> EventBus ("*") -> WebSocketConnectionManager -> React UI
```

> **Note:** Claims in background project context were checked against source code. Several details match closely, while several notable differences and incomplete integrations exist (summarized in Section 6 and detailed in `09_UML_VALIDATION_REPORT.md`).

---

## 2. Verified Technology Stack

| Layer | Technology / Library | Evidence | Implementation Status |
|---|---|---|---|
| **Backend Runtime** | Python (claims `3.10+`, **actually requires Python 3.14** due to missing `Optional`/`List` imports in `config/settings.py` and `python314.dll` check in `src-tauri/src/backend.rs`) | `config/settings.py:550,561,752,793,823,831`; `src-tauri/src/backend.rs:67-76` | **ACTIVE (3.14-locked)** |
| **HTTP & WebSocket API** | `fastapi>=0.138.0,<1`, `uvicorn>=0.49.0,<1`, `pydantic>=2.6.0` | `requirements.txt:5-10`; `server/app.py:48-107` | **ACTIVE** |
| **Agent Framework** | `pydantic-ai-slim==2.66.0` with custom `SamGatewayModel` adapter | `requirements.txt:8`; `providers/llm/pydantic_ai_adapter.py:297-498` | **ACTIVE** |
| **Desktop Shell** | Tauri 2 (Rust, `edition = "2021"`, NSIS Windows bundle) | `src-tauri/Cargo.toml`; `src-tauri/tauri.conf.json` | **ACTIVE** |
| **Frontend UI** | React `^19.0.0`, TypeScript `^5.7.3`, Vite `^6.1.0`, Tailwind CSS `^3.4.17`, `three`, `thinking-orbs`, `lucide-react` | `frontend/package.json`; `frontend/src/App.tsx` | **ACTIVE** |
| **Relational Persistence** | SQLite 3 via Python stdlib `sqlite3` (WAL mode, custom migration ledger) | `persistence/database.py:300-336`; `persistence/migrations/runner.py` | **ACTIVE** |
| **Vector Store** | `chromadb>=1.5.9` (`PersistentClient`, cosine HNSW, collection `persistent_memories`) | `requirements.txt:30`; `memory/retrieval/vector_store.py:32,86-92` | **ACTIVE** |
| **Embeddings** | Local deterministic hash/feature projection (`sam-dense-v1`, 384-dim, **not a neural model**); legacy `EpisodicMemoryManager` separately calls cloud gateway embeddings | `memory/embeddings/embedding_provider.py:44-162`; `memory/episodic_memory.py:709-777` | **ACTIVE (Hybrid/Dual)** |
| **Local Qwen LLM** | `Qwen3-4B-Instruct-2507` (in-process OpenVINO INT4) and/or external OpenAI-compatible HTTP endpoint (`Qwen3-VL-4B-Instruct` at `:8101/v1`) | `interaction/voice/local_conversation_runtime.py`; `providers/llm/local_provider.py`; `.env.example` | **ACTIVE** (profile-gated) |
| **Gemini LLM & Vision** | `google-genai>=0.1.0` (`gemini-3.1-flash-lite`, `gemini-2.5-flash`, `gemini-embedding-001`) | `providers/llm/gemini_provider.py`; `requirements.txt:13-14` | **ACTIVE** |
| **OpenRouter LLM & Vision** | REST client (`openrouter/free` + free vision catalog discovery) | `providers/llm/openrouter_provider.py` | **ACTIVE (Primary cloud chat)** |
| **OpenAI LLM** | `OpenAIProvider` (`providers/llm/openai_provider.py`) | `providers/llm/gateway.py:199-200,208-209,217-218,253` | **PARTIAL (Disabled by default; requires `SAM_ALLOW_PAID_FALLBACK=true` + `OPENAI_API_KEY`)** |
| **xAI / Grok & Ollama** | `XAIProvider` (`providers/llm/xai_provider.py`), `OllamaProvider` (`providers/llm/ollama_provider.py`) | `providers/llm/factory.py:59-67`; `providers/llm/gateway.py` | **PARTIAL** (`xai` in cloud queues if key set; `ollama` only via explicit request) |
| **Voice / STT / TTS / Wake** | `faster-whisper`, OpenVINO Whisper, `openwakeword`, `silero-vad`, Kokoro ONNX TTS, Sarvam AI, Gemini Live | `providers/stt/`, `providers/wakeword/`, `providers/voice/`, `interaction/voice/` | **ACTIVE** |
| **GUI & Browser Automation** | `playwright>=1.42.0`, Chrome CDP, `pywin32`, `comtypes` (UIA), `PyAutoGUI`, `PyGetWindow`, `mss`, Win32 `SendInput` & `PrintWindow` | `requirements.txt:42-51`; `capabilities/browser/`, `capabilities/desktop/`, `execution/native_input.py` | **ACTIVE** |
| **Packaging** | PyInstaller onedir (`build_packaging/sam-backend.spec`) copied to `src-tauri/binaries/sam-backend/` | `build_packaging/build_sidecar.py`; `src-tauri/tauri.conf.json` | **ACTIVE (Windows NSIS)** |
| **Testing** | `pytest` (`235` `test_*.py` files across `29` buckets) + `vitest` (`13` `*.test.*` files) | `pytest.ini`; `frontend/vitest.config.ts` | **ACTIVE** |

> **Correction vs. Background Context:** No ORM (SQLAlchemy, Prisma, Tortoise, etc.) is used — all SQLite access uses raw parameterized `sqlite3` SQL. No JWT/OAuth/user-account authentication exists — auth is a loopback check plus optional shared `SAM_AUTH_TOKEN`. OpenAI is **not** an active default provider (gated behind `SAM_ALLOW_PAID_FALLBACK=false`).

---

## 3. Application Entry Points

| Entry Point | File | Purpose | Status |
|---|---|---|---|
| **Backend CLI / Sidecar** | `main.py:52-192` | Installs exception hooks, logs DB/data paths, handles `--setup-local-conversation-model` / `--conversation-model-smoke-test`, starts FastAPI server thread (`127.0.0.1:8765` unless `--no-server`), starts `assistant.start()`, runs shutdown sequence Steps 1–8 | **ACTIVE** |
| **FastAPI App Factory** | `server/app.py:48-111` | `create_app() -> FastAPI` (lifespan delegates to `bootstrap.lifecycle.startup/shutdown`; includes `router` and `WS /ws`) | **ACTIVE** |
| **Background Server Launcher** | `server/lifecycle.py:18-91` | `start_server_in_thread()` runs Uvicorn in daemon thread `FastAPIServerThread` | **ACTIVE** |
| **Frontend Web Entry** | `frontend/src/main.tsx` | Mounts React 19 `<App />` | **ACTIVE** |
| **Tauri Desktop Entry** | `src-tauri/src/main.rs` → `src-tauri/src/lib.rs` | Spawns Python sidecar (`PythonBackendManager`), exposes 4 IPC commands, opens 1280×840 WebView | **ACTIVE** |
| **Sidecar Build Script** | `build_packaging/build_sidecar.py` | Runs PyInstaller on `sam-backend.spec` and stages `src-tauri/binaries/sam-backend/` | **ACTIVE** |

---

## 4. Repository Module Classification

| Directory / Module | Responsibility | Classification | Key Evidence / Notes |
|---|---|---|---|
| `bootstrap/` | Composition root (`AppRuntime`, `build_runtime`), concrete capability/verifier wiring, idempotent `startup`/`shutdown` | **ACTIVE** | `bootstrap/composition.py`, `capabilities.py`, `lifecycle.py` |
| `contracts/` | Runtime-neutral contracts, ABCs (`IPlanner`, `IExecutionAgent`, `IVerifier`), Pydantic v2 agent messages, `ToolContract`, `TaskStateEnum`, `SafetyState` | **ACTIVE** | Zero module-level imports of `security/`/`execution/` per `AGENTS.md` (`contracts/task_graph.py` family is **PARTIAL**) |
| `agents/` | Canonical 4 agents (`MainAgent`, `PydanticAIPlannerAgent`, `PydanticAIExecutionAgent`/`ExecutionAgent`, `VerifierAgent`) + `BoundedAgentCallRunner` | **ACTIVE** | Note runtime bug in `VerifierAgent._evaluate_with_llm` (see `09_UML_VALIDATION_REPORT.md`) |
| `orchestration/` | `Orchestrator`, 6 lifecycle coordinators, `DurableQueueRecoveryService`, `Planner`, `PlanValidator`, `DeterministicScheduler`, `Task`/`TaskGraph`, `RuleEngine` | **ACTIVE** | `orchestration/goal.py`, `TaskGraphEngine`, `TaskResultAggregator`, `DeterministicTaskGraphBuilder` class are **PARTIAL/LEGACY** |
| `execution/` | `AgentHarness`, `ToolCallingLayer`, `BaseTool`, `ToolRegistry`, `VerificationRegistry`, `BaseVerifier`, `ResourceManager`, `ResourceLock`, `DesktopFocusManager`, `TaggedNativeInputDispatcher` | **ACTIVE** | `AgentHarness.run_loop` is **PARTIAL/ALTERNATE**; canonical path uses `execute_assigned_step` |
| `interaction/` | `UnifiedInputPipeline`, `SessionManager`, `ContextManager`, `ContextAssembler`, `Layer1IntentRouter`, `LayaIntentClassifier`, `PendingInteractionResolver`, `TaskOwnershipResolver`, `PendingInteractionManager`, `ConfirmationManager`, `ConversationManager`, `interaction/voice/*` | **ACTIVE** | `LayaIntentClassifier` live voice flag is `false` in `config/settings.json` |
| `events/` | `EventBus`, `RuntimeState`, `TelemetryCollector`, `user_stream`, read-only projections (`agents`, `runtime`, `tasks`) | **ACTIVE** | `events/bus.py`, `state.py`, `telemetry.py`, `projections/*.py` |
| `persistence/` | Hermetic DB path resolution, connection lifecycle, migration runner & ledger, 3 migration domains (`v001`, `v002`, `v003`), `TaskStateStore` | **ACTIVE** | `task_state_store.py` (3,385L) has no automated retention/pruning |
| `security/` | `ApprovalManager`, `SecurityAuditLedger`, `CapabilitySigner`, `PermissionManager`, `terminal_policy`, `ScopedFileSystemPolicy`, `WindowsInputArbiter`, `SafetyController`, `log_redaction` | **ACTIVE** | `WindowsInputArbiter` disabled by default (`SAM_ENABLE_INPUT_ARBITRATION=0`) |
| `memory/` | Three parallel SQLite memory subsystems (`MemoryManagerV2` + `EpisodicMemoryManager`, `LayeredMemoryManager`, `AuthoritativeMemoryStore` + `MemoryService`) + Chroma `MemoryVectorStore` + `DefaultEmbeddingProvider` | **ACTIVE** | Overlapping preference & contact concepts across subsystems |
| `providers/` | `llm/` gateway + adapters (`SamGatewayModel`), `resource_manager/`, `stt/`, `vision/`, `voice/`, `wakeword/` | **ACTIVE** | `OpenAIProvider` paid-gated off; `FakeSarvamClient` & `FakeGeminiLiveSession` sit in prod files |
| `models/resource_manager/` | Duplicate source mirror of `providers/resource_manager/` | **LEGACY** | All 7 `.py` files match identically after rewriting `models.resource_manager` → `providers.resource_manager` |
| `server/` | FastAPI app, 33 REST endpoints, `WS /ws`, `WebSocketConnectionManager`, `AudioIngressGateway`, `server/auth.py` | **ACTIVE** | 5 `/api/perception/*` endpoints unused by frontend |
| `services/` | `AssistantManager` (voice/session shell), `ConfigManager`, `audio/` (`AudioInputRuntime`, `AudioRuntime`, `audio_protocol`), `vision/`, `wakeword/` | **ACTIVE** | `AssistantManager` has a duplicate shadowed `stop()` method |
| `perception/` | 7-layer privacy-gated local continuous visual perception (`PerceptionService`, `FrameRing`, `ChangeGate`, `ObservationPrivacyPolicy`, `MssCaptureBackend`) | **ACTIVE (Disabled by default)** | Wired into `AppRuntime`, `SafetyController`, `DesktopContextManager`, `VisionManager`, `server/router.py`; defaults to `enabled=False`, `allow_cloud_vision=False` |
| `capabilities/antigravity` | Diagnostics tool (`AntigravityStatusTool`) | **ACTIVE** | Registered in `bootstrap/capabilities.py` |
| `capabilities/browser` | Chrome/CDP/Playwright automation (12 tools, `BrowserVerifier`, `BrowserTaskManager`, `DOMAnalyzer`, search adapters) | **ACTIVE** | `workflow.py` (`prod=0, tests=1`) is **LEGACY/TEST-ONLY**; `playwright_aria_adapter` off by default |
| `capabilities/desktop` | Desktop app/window/media automation (3 tools, `DesktopVerifier`, `DesktopAutomationRouter`, `AutomationEngine`, UIA/Vision/Native) | **ACTIVE** | Internal `desktop/whatsapp.py` overlaps `capabilities/whatsapp/` |
| `capabilities/filesystem` | Scoped safe file ops (6 tools, `FilesystemVerifier`, `SafeFileWriter`, `PathSanitizer`) | **ACTIVE** | Registered in `bootstrap/capabilities.py` |
| `capabilities/reference` | Phase 13 WP7 isolated reference capability (2 tools, `ReferenceVerifier`) | **TEST-ONLY** | Not registered in `bootstrap/capabilities.py` |
| `capabilities/spotify` | Spotify Web API & desktop automation (4 tools, `SpotifyVerifier`, `SpotifyController`) | **ACTIVE** | `workflow.py` (`prod=0, tests=1`) is **LEGACY/TEST-ONLY** |
| `capabilities/terminal` | Subprocess shell execution (1 tool, `TerminalVerifier`, `terminal_policy` risk check) | **ACTIVE** | Registered in `bootstrap/capabilities.py` |
| `capabilities/utilities` | Weather query utility (1 tool, `ReadOnlyPayloadVerifier`) | **ACTIVE** | `AGENTS.md` erroneously cites `capabilities/utilities/tools.py` (does not exist) |
| `capabilities/vscode` | VS Code workspace/status (2 tools, `DesktopVerifier`/`ReadOnlyPayloadVerifier`) | **ACTIVE** | Registered in `bootstrap/capabilities.py` |
| `capabilities/whatsapp` | WhatsApp Desktop automation (3 tools, `WhatsAppVerifier`, `WhatsAppAutomation`, `WhatsAppContactResolver`, `ContactDB`) | **ACTIVE** | `sender.py` (`prod=0, tests=0`) is **LEGACY**; `workflow.py` (`prod=0, tests=1`) is **TEST-ONLY** |
| `workflows/base/` | `compiler.py` (`WorkflowCompiler`) & `state_machine.py` (`BaseWorkflowStateMachine`) | **LEGACY / PARTIAL** | `compiler.py` unused (references retired `SamHarness`); `state_machine.py` kept as type annotation |
| `core/` (remaining 14 files) | Shared helpers (`cancellation/token.py`, `request_context.py`, `app_resolver.py`, `desktop_context_manager.py`, `task_context.py`, `vision_manager.py`, `deadline_manager.py`, `proactive_engine.py`, `prompt_builder.py`, `task_context_index.py`) + 4 legacy/partial modules | **MIXED** | `canonical_task.py`, `runtime_mode.py`, `local_model_engine.py` are **PARTIAL/LEGACY**; `lifecycle_manager.py` is **LEGACY** |
| `frontend/` | React 19 + TS + Vite desktop UI (`App.tsx`, 14 components + 1 type-only file, 2 hooks, 5 services + audio stack) | **ACTIVE** | Several stale labels & `SettingsView` enum mismatch |
| `src-tauri/` | Rust Tauri 2 shell & Python sidecar manager | **ACTIVE** | `resource_dir: None` passed to `PythonBackendManager::new`; `python314.dll` hardcoded |
| `build_packaging/` | PyInstaller onedir sidecar builder & spec (211 valid `hidden_imports`) | **ACTIVE** | Bundles entire `config/` dir including `settings.json` |
| `tests/` | `235` `test_*.py` files across `29` buckets (`execution`: 41, `services`: 28, `architecture`: 21, `core`: 18, `security`: 17, `memory`: 12, `orchestration`: 11, etc.) + `13` Vitest files | **TEST-ONLY** | Impact-based test selection via `scripts/select_tests.py` |

---

## 5. Confirmed Implemented Capabilities

1. **Multi-step DAG Task Orchestration:** Natural-language commands are triaged (`MainAgent`), planned into DAGs (`PydanticAIPlannerAgent` + `PlanValidator`), persisted with step identity binding (`TaskStateStore`), scheduled with dependency & resource gating (`DeterministicScheduler`), executed through `AgentHarness` + `ToolCallingLayer`, and verified (`VerifierAgent`).
2. **Human-in-the-Loop Approvals & Crash Recovery:** Durable process-bound approvals (`trusted_approvals`), two-sided DB attempt binding (`execution_attempts`), ephemeral HMAC single-use execution capabilities (`CapabilitySigner`), hash-chained audit log (`approval_audit_log`), and startup crash-recovery sweep revoking prior-process approvals and flagging `INVOKING` attempts as `OUTCOME_UNKNOWN`.
3. **Plan Versioning, Modification & Fencing:** Atomic plan supersession (`task_plans` partial unique index `WHERE is_active = 1`), `task_modification_requests`, cooperative fencing of in-flight steps, and step reconciliation via `PlanModificationCoordinator`.
4. **Bidirectional Real-Time Desktop & Voice Interface:** REST API (33 endpoints) + WebSocket (`/ws`) with binary `SAM1` (16 kHz PCM16 mic ingress) and `SAM2` (TTS audio egress) protocols, barge-in cancellation, and real-time EventBus projection push.
5. **Hybrid Local + Cloud AI Inference:** Role-based routing via `providers/llm/gateway.py` with cooldowns, secret/privacy egress blocking, OpenRouter/Gemini cloud chat & vision, optional local Qwen3 endpoint or in-process OpenVINO INT4 runtime, and gated paid fallback for OpenAI.
6. **Three-Layer Safety Controls (Partially Opt-In):** `SafetyController` emergency stop latch with trusted HMAC reset, `TaggedNativeInputDispatcher` tagging Win32 `SendInput` with `SAM_SYNTHETIC_INPUT_TAG`, and optional `WindowsInputArbiter` low-level keyboard/mouse hook (disabled by default).

---

## 6. High-Level Gaps & Doc-vs-Code Discrepancies

1. **No user authentication/RBAC:** Only loopback restriction + optional shared token `SAM_AUTH_TOKEN` (plain `!=` comparison; unset token allows all loopback requests).
2. **Dual/Triple Overlapping Abstractions:** Three memory systems in `memory.db`, two incompatible `IPlanner` ABCs, two `TaskStatus` enums plus `TaskStateEnum`, duplicate `FailureClassification`, and un-deleted `models/resource_manager/` mirror.
3. **Python 3.14 Lock-in:** `README.md` claims Python 3.10+, but `config/settings.py` lacks `Optional`/`List` imports (PEP 649 dependent) and `src-tauri/src/backend.rs` checks `python314.dll`.
4. **Stale Docs & UI Text:** `AGENTS.md` Section 1 describes deleted compatibility shims as present (contradicting Section 2); `docs/design.md:1140` cites retired `ActionExecutor`; `AgentsView.tsx:152-160` displays retired `Coordinator -> AgentPool Workers`; `SystemDiagnostics.tsx:169-225` shows hardcoded component health strings.
5. **Unimplemented / Disabled-by-Default Features:** Continuous perception and input arbitration default to `False`; frontend has no client for `/api/perception/*`, no task-modification UI, no task-cancellation WS call, and no session CRUD endpoints.
6. **Confirmed Static Bugs:** See `09_UML_VALIDATION_REPORT.md` (notably `VerifierAgent._evaluate_with_llm` API mismatch, `SettingsView` voice/LLM enum mismatch, `AssistantManager.stop` duplicate definition, `PlanProposalContract.to_task_graph_contract` missing enum member, and `CancelTaskRequest` missing `session_id`).
