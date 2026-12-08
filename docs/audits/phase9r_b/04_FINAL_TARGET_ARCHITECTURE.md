# Phase 9R-B — Final Target Architecture (`04_FINAL_TARGET_ARCHITECTURE.md`)

**Date:** 2026-11-25  
**Architectural Style:** Modular Monolith (Clean Architecture + Ports & Adapters + Event-Driven Interaction + PydanticAI Agents + Deterministic DAG Orchestration + SQLite WAL Durability).  
**Root Layout Decision:** Python packages remain flat at repository root (no `backend/` wrapper), matching existing packaging (`build_packaging/build_sidecar.py`), FastAPI launcher (`main.py`), Tauri resolver (`src-tauri/src/backend.rs`), and test imports.

---

## 1. Target Repository Layout (13 Runtime Packages + Surface/Dev Directories)

```text
ai-assistant/
├── main.py                       # Thin process & CLI entrypoint (delegates wiring to bootstrap/)
├── bootstrap/                    # Composition root: FastAPI/headless wiring, AssistantLifecycle, hardware inspector
├── config/                       # Settings, runtime_mode, feature config_manager, apps.json, models_config.json
├── contracts/                    # Pure Pydantic models, enums, interfaces, exceptions (0 runtime imports)
├── events/                       # Authoritative EventBus, telemetry StateStore, UserEventStream, SystemEvent types
├── persistence/                  # Unified DB path resolution (database.py), TaskStateStore, migrations, workspace reader
├── memory/                       # Semantic/episodic/preference memory, sqlite_store, hybrid/vector retrieval, ContextAssembler, PromptBuilder
├── providers/                    # LLM Gateway & model providers, ModelResourceManager, STT/TTS/Vision/Wakeword engines
├── security/                     # ApprovalManager, CapabilitySigner, PermissionManager (pure ports), AuditLedger, PathSanitizer, FilesystemPolicy, log redaction
├── capabilities/                 # Domain plugins: browser/, whatsapp/, terminal/, spotify/, desktop/, filesystem/, vscode/, weather/, antigravity/, skills/, registry.py
├── execution/                    # ToolCallingLayer, ToolRegistry, BaseTool (fail-closed wrapper), AgentHarness, vision grounding
├── orchestration/                # UnifiedInputPipeline, Orchestrator, RecoveryCoordinator, DeterministicScheduler, task_graph/, planner/, resources/, cancellation/, fast_path/
├── agents/                       # PydanticAI agent implementations: MainAgent, PlannerAgent, ExecutionAgent, VerifierAgent
├── interaction/                  # ConversationManager, ConversationTaskRouter, PendingInteractionManager, proactive/session engines, voice/ (audio, pipelines, wakeword, interrupt)
├── server/                       # FastAPI app, REST router, WebSocket manager, auth, audio ingress, schemas, task_presentation
├── frontend/                     # React + TypeScript + Vite SPA (hooks decomposed from App.tsx)
├── src-tauri/                    # Tauri 2 Rust desktop shell + PythonBackendManager sidecar spawner
├── build_packaging/              # PyInstaller spec & sidecar bundler
├── assets/                       # Static media icons/sounds/wakeword assets
├── scripts/ & tools/             # Non-runtime maintenance scripts, smoke tools, wakeword training/eval
├── docs/                         # Active architecture & implementation docs + docs/historical/
├── tests/                        # Unit, architecture (AST guardrails), security, execution, integration_harness/, e2e
└── scratch/                      # Gitignored ephemeral experiments (chrome_profile untracked cleanly)
```

---

## 2. Dependency Direction Diagram (`importer -> imported_module`)

> **Edge Semantics:** Every arrow `A --> B` means **module `A` imports module `B`**. Dependency flow MUST remain strictly acyclic and inward toward `contracts/` and `config/`.

```mermaid
flowchart TD
    %% Semantics: A --> B means importer A imports imported_module B
    main["main.py"] --> bootstrap["bootstrap/"]
    bootstrap --> server["server/"]
    bootstrap --> orchestration["orchestration/"]
    bootstrap --> interaction["interaction/"]
    bootstrap --> persistence["persistence/"]
    bootstrap --> providers["providers/"]

    server --> orchestration
    server --> interaction
    server --> persistence
    server --> security["security/"]
    server --> events["events/"]
    server --> contracts["contracts/"]

    interaction --> orchestration
    interaction --> memory["memory/"]
    interaction --> providers
    interaction --> events
    interaction --> contracts

    orchestration --> agents["agents/"]
    orchestration --> execution["execution/"]
    orchestration --> persistence
    orchestration --> security
    orchestration --> events
    orchestration --> config["config/"]
    orchestration --> contracts

    agents --> providers
    agents --> execution
    agents --> memory
    agents --> events
    agents --> contracts

    execution --> security
    execution --> capabilities["capabilities/"]
    execution --> events
    execution --> contracts

    capabilities --> providers
    capabilities --> execution
    capabilities --> security
    capabilities --> contracts

    security --> persistence
    security --> events
    security --> config
    security --> contracts

    memory --> persistence
    memory --> providers
    memory --> contracts

    persistence --> config
    persistence --> contracts

    providers --> config
    providers --> events
    providers --> contracts
```

### Mandatory Layer Invariants
1. **`contracts/` is 100% runtime-neutral:** Zero top-level or runtime imports from `bootstrap`, `server`, `interaction`, `orchestration`, `agents`, `execution`, `capabilities`, `security`, `persistence`, `memory`, `providers`, `events`.  
   - *Key change:* Split `contracts/tool.py` so pure `BaseToolContract` lives in `contracts/tool.py`, while `BaseTool.execute()`'s fail-closed `ExecutionCapability` + `ApprovalManager` enforcement moves to `execution/tools/base.py:BaseTool`.
2. **`security/` NEVER imports live drivers (`execution/drivers`, `capabilities/*/driver`):**  
   - *Key change:* Decouple `security/permission_manager.py:197-202` (`WhatsAppAutomation().resolve_recipient`) and `:238` (`terminal_actions.evaluate_risk`). Risk evaluation consumes pre-resolved metadata or pure domain risk policies (`security/policies/` or injected `RecipientRiskPort`), eliminating live desktop UIA focus inside security checks.
3. **Single Unified Persistence Authority (`persistence/database.py`):**  
   - Resolves `SAM_DATABASE_PATH`, `SAM_MEMORY_DATABASE_PATH`, `SAM_CONTACTS_DATABASE_PATH`, and `SAM_DATA_DIR` deterministically once across `TaskStateStore`, `ApprovalManager`, `AuthoritativeMemoryStore`, `MemoryManager`, and `ContactDB`.
   - Consolidates duplicated schema migration helpers (`_ensure_phase9d_columns`).
4. **Domain Capabilities Isolation:**  
   - `capabilities/terminal/` owns `terminal.execute` adapter and driver (`TerminalExecuteTool`, `terminal_actions`), separated cleanly from `capabilities/desktop/`.  
   - `capabilities/whatsapp/` unifies adapter, desktop bridge, UIA driver, contact DB/index, resolver, and verifier.  
   - Desktop vision drivers (`capabilities/desktop/driver/vision.py`) return candidate lists via `ActionResult.data` instead of mutating `ConversationManager` directly.
5. **Models & Resource Arbiter Versioning (`providers/resource_manager/`):**  
   - Relocate the 7 active `models/resource_manager/*.py` modules out of `.gitignore`-hidden `models/` into tracked `providers/resource_manager/`.

---

## 3. Critical Subsystem Target Designs

### 3.1 Continuous Voice Capture & Hardware Ownership
- **Server / Tauri GUI mode (`CLIENT_INGRESS`, default):** Browser / WebView `AudioInputManager.ts` owns the physical microphone via `AudioWorklet`, streaming 16kHz PCM frames over WebSocket to `server/audio_ingress.py` -> `interaction/voice/audio/audio_input_runtime.py`. Local PyAudio capture stays locked off (`audio_lock.py`).
- **Headless CLI `--no-server` mode (`STANDALONE_HARDWARE`):** Local mic capture permitted only inside explicit `STANDALONE_HARDWARE` mode.
- **TTS Diagnostics:** `TTSRuntime._capture_p019_pcm()` writes WAV dumps ONLY when `SAM_DEBUG_AUDIO_DUMP=1`, preserving clean root directories and real wakeword `.wav` test assets under `tools/`.

### 3.2 Event Bus Consolidation
- `events/bus.py` (`EventBus` / `get_event_bus()`): Sole Pub/Sub hub for server WS fan-out (`ws_manager` subscribes `*`), task snapshots, and cross-component notifications.
- `events/state.py` (from `core/events.py`): Holds runtime telemetry state/metrics (`StateStore`, `emit_event`, `emit_chain_event`) and publishes events onto `events/bus.py`.
- `events/user_stream.py` (from `core/user_event_stream.py`) & `events/system/` (from `core/system_events/`): Typed event schemas and enums.

### 3.3 Approval, Confirmation & Execution Runtime Lifecycle

```text
ToolCallingLayer.execute(DANGEROUS, orchestrated, no approval)
  ├── ApprovalManager.create_pending_approval(...) -> PENDING (expires_at_utc, canonical_arg_digest, session/task/step/plan binding)
  ├── ExecutionOutcome.WAITING_FOR_CONFIRMATION -> DeterministicScheduler parks step & sets Task WAITING_FOR_USER
  └── EventBus -> WebSocket APPROVAL_REQUIRED -> React ApprovalCard (HTTP / WS / Conversational APPROVE_PENDING)
         └─> Orchestrator.resolve_approval()
               └─> ApprovalManager.record_human_decision(APPROVED)
                     └─> DeterministicScheduler.confirm_task() -> re-dispatch attempt
                           └─> TaskStateStore.claim_approval_for_attempt() (BEGIN IMMEDIATE, APPROVED -> EXECUTING)
                                 └─> CapabilitySigner.issue() -> BaseTool.execute(capability)
                                       └─> finalize_execution_and_approval() -> VerifierAgent (READ_ONLY) -> COMPLETED / FAILED / OUTCOME_UNKNOWN
```

### 3.4 Frontend React & Tauri Architecture
- `frontend/src/App.tsx` (currently `905` lines) splits into thin `<App />` layout composer (`<300` lines) + dedicated state/protocol hooks:
  - `hooks/useSamSocket.ts` (WS lifecycle, `INITIAL_STATE` hydration, reconnect/backoff, message dispatch)
  - `hooks/useApprovalController.ts` (pending approvals state, REST/WS resolution, optimistic lock & expiry cleanup)
  - `hooks/useAudioSession.ts` (`AudioInputManager` + `AudioPlaybackManager` + `orbPresentation` bridge)
  - `hooks/useWorkspaceAttachments.ts` (`scopeFiles`, native Tauri file dialog, `getFileMetadata`)
- `src-tauri/src/backend.rs` remains the native sidecar process manager binding `sam-backend.exe` (or Python `main.py` in dev) on an ephemeral/preferred loopback port with generated `SAM_AUTH_TOKEN`.
