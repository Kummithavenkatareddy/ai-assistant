# SAM — Phase 9R-A Current System Architecture
## Audit Date: 2026-11-25 | Branch: agents-hardening | HEAD: 33e50d47

---

## 1. Architecture Classification

SAM is a **modular monolith** with partially implemented clean architecture principles. It is NOT a microservices system. Key patterns in use:

| Pattern | Implemented? | Location | Consistency |
|---|---|---|---|
| Layered architecture | PARTIAL | contracts → core → execution → server | INCONSISTENT — `core/` violates by mixing all layers |
| Contract / interface separation | YES | `contracts/` directory | GOOD |
| Template method pattern | YES | `contracts/tool.py` (BaseTool) | CONSISTENT |
| Dependency injection | PARTIAL | Orchestrator constructor, PydanticAI RunContext | INCONSISTENT — many singletons |
| Registry pattern | YES | ToolRegistry, SkillRegistry, CapabilityRegistry, VerificationRegistry | GOOD |
| Singleton / module-level instance | YES (heavy) | `get_orchestrator()`, `get_task_state_store()`, `get_unified_pipeline()` | OVERUSED |
| DAG scheduling | YES | `core/scheduler/scheduler.py` (DeterministicScheduler) | ACTIVE |
| State machine | YES | `core/task_graph/states.py`, `core/workflow_state_machine.py` | ACTIVE + LEGACY |
| Observer/Event bus | YES | `core/event_bus.py`, `core/events.py` | ACTIVE |
| Actor-like workers | YES | `ThreadPoolExecutor` in DeterministicScheduler | ACTIVE |
| Declarative capability/policy | YES | `core/skills/` | ACTIVE |
| Agentic architecture | YES | Main → Planner → Executor → Verifier pipeline | ACTIVE |

---

## 2. Actual Architecture Layers

```mermaid
flowchart TD
    A["Tauri 2 Native Host (Rust)"] -->|Spawns backend sidecar| B
    A -->|Hosts React WebView| C

    C["React Frontend (TypeScript)"] -->|WebSocket + REST| D
    C -->|Frontend-owned audio capture| E

    D["FastAPI Server (Python)"] -->|Routes commands| F
    E["Audio Services (Frontend)"] -->|Binary audio frames via WebSocket| D

    F["UnifiedInputPipeline"] -->|Submit request| G

    G["MainAgent (PydanticAI)"] -->|IntentDecisionContract| H

    H{Intent Type}
    H -->|CHAT| I["ConversationManager / LLM Gateway"]
    H -->|ACTION| J["Orchestrator"]
    H -->|TASK_CONTROL| K["CancellationToken"]

    J["Orchestrator"] -->|plan_task_graph| L["PlannerAgent"]
    L -->|TaskGraph| M["DeterministicScheduler"]

    M -->|Dispatch step| N["ExecutionAgent + ToolCallingLayer"]
    N -->|BaseTool.execute| O["Tool Adapters"]
    O -->|Hardware| P["Drivers (Browser/Desktop/Spotify/WhatsApp)"]

    N -->|Verification request| Q["VerifierAgent"]
    Q -->|ActionResult| M

    N -->|Approval required| R["ApprovalManager"]
    R -->|PENDING| S["Frontend Approval UI"]
    S -->|Resolution via REST/WS| R
    R -->|APPROVED| M

    M -->|on_complete callback| J
    J -->|FinalTaskResult| T["TaskStateStore (SQLite WAL)"]
    J -->|emit_event| U["EventBus → WebSocket → Frontend"]
```

---

## 3. Runtime Deployment Architecture

### Runtime Components

| Component | Type | Initialization | Thread/Process | Lifetime | Multiple Instances? |
|---|---|---|---|---|---|
| **Tauri Host** | Rust process | Native OS launch | Main process | App lifetime | NO |
| **React WebView** | Chromium renderer | Tauri embedded | Tauri subprocess | App lifetime | NO |
| **Python Backend (Uvicorn)** | Python process | `server/lifecycle.py:start_server_in_thread()` | Background thread (FastAPIServerThread) | App lifetime | NO |
| **FastAPI App** | ASGI app | `server/app.py:create_app()` | Uvicorn worker | App lifetime | NO |
| **AssistantManager** | Singleton | `services/assistant_manager.py` module-level | Main thread | App lifetime | NO |
| **WakeWordSupervisor** | Service thread | `AssistantManager.start()` | Daemon thread | App lifetime | NO |
| **ConversationSession** | Singleton | `AssistantManager.start()` | Background thread | App lifetime | NO |
| **AudioInputRuntime** | Hardware owner | `AssistantManager.start()` | Background thread | App lifetime | **NO** (enforced) |
| **Voice Pipeline (LOCAL/CLOUD)** | Pipeline | `AssistantManager.start()` | Background threads | App lifetime | NO |
| **InputConsumerThread** | Worker thread | `AssistantManager.start()` | Daemon thread | App lifetime | NO |
| **Orchestrator** | Singleton | `server/app.py:lifespan()` | Calling thread | App lifetime | NO |
| **DeterministicScheduler** | Singleton | `Orchestrator.get_scheduler()` | ThreadPoolExecutor | App lifetime | NO |
| **TaskStateStore** | Singleton (SQLite) | `server/app.py:lifespan()` | Thread-safe (RLock) | App lifetime | NO |
| **ApprovalManager** | Singleton | `server/app.py:lifespan()` | Thread-safe | App lifetime | NO |
| **DesktopContextManager** | Background monitor | `AssistantManager.start()` | Daemon thread | App lifetime | NO |
| **ProactiveEngine** | Optional thread | `AssistantManager.start()` | Daemon thread | App lifetime | NO |
| **LocalModelEngine** | Optional | `AssistantManager.start()` (async) | Background thread | App lifetime | NO |
| **ChromeDriver** | On-demand | `execution/drivers/browser/` | Subprocess (Chrome) | Per-task | YES (one per task) |

---

## 4. Bootstrap Sequence

```mermaid
sequenceDiagram
    participant T as Tauri Host (Rust)
    participant P as Python Backend (main.py)
    participant AM as AssistantManager
    participant S as FastAPI Server
    participant O as Orchestrator
    participant DB as TaskStateStore
    participant APM as ApprovalManager

    T->>P: Spawn python main.py --port 8765 --token <tok>
    P->>P: load_dotenv(), _install_exception_hooks()
    P->>AM: import assistant (module-level singleton)
    P->>S: start_server_in_thread(host, port, token)
    S->>S: create_app() → FastAPI lifespan starts
    S->>DB: get_task_state_store() → _bootstrap() → SQLite WAL init
    S->>APM: get_approval_manager() → startup_crash_recovery_sweep()
    S->>O: get_orchestrator() → recover_durable_queue()
    S->>S: app.state.execution_ready = True
    P->>AM: assistant.start()
    AM->>AM: lifecycle.start()
    AM->>AM: get_desktop_context_manager().start()
    AM->>AM: resolve_effective_stt_config()
    AM->>AM: get_voice_pipeline() [LOCAL or CLOUD]
    alt LOCAL pipeline
        AM->>AM: get_tts_service() → TTSRuntime + Kokoro init
        AM->>AM: initialize_stt_provider(effective_stt)
        AM->>AM: AudioDeviceManager.get_input_device()
        AM->>AM: wake_word.start(audio_device)
        AM->>AM: create_voice_pipeline("LOCAL")
    else CLOUD pipeline
        AM->>AM: create_voice_pipeline(voice_prov)
        AM->>AM: wake_word.start(audio_device)
    end
    AM->>AM: get_audio_input_runtime().start()
    AM->>AM: get_conversation_session().start()
    AM->>AM: start InputConsumerThread
    AM->>AM: WakeWordSupervisor.start()
    AM->>AM: ProactiveEngine.start()
    P->>P: ENTERING_RUNTIME_LOOP

    Note over T,P: Frontend loads in Tauri WebView
    T->>S: WebSocket connect /ws?token=<tok>
    S->>AM: CLIENT_READY → release_initial_greeting()
```

---

## 5. Architecture Pattern Assessment

### What Is Well-Implemented

**Contract separation** (`contracts/`): The contracts layer is genuinely runtime-neutral. `BaseTool`, `ActionResult`, `CanonicalTaskState`, `IntentDecisionContract` are well-defined. ADR 1-5 decisions are enforced.

**Security boundary**: `security/approval_manager.py` is correctly independent of agent reasoning. The HMAC-SHA256 capability signing and atomic approval claiming via SQLite transactions (ADR 3) is correctly implemented.

**Tool execution boundary**: `ToolCallingLayer` correctly enforces that the LLM cannot directly invoke tools. Forbidden caller flag scanning is implemented.

**PydanticAI agent boundary**: `MainAgent` correctly uses `PydanticAI` with structured output (`IntentDecisionContract`). It enforces that intent decisions are NOT execution authorizations.

**Deterministic DAG scheduler**: `core/scheduler/scheduler.py` (DeterministicScheduler) is well-structured with cooperative cancellation, resource locking, and graph dependency resolution.

### What Has Problems

**`core/` is a god directory**: It contains 65+ files mixing:
- Active production orchestration (`orchestrator.py`, `task_state_store.py`)
- **Legacy orchestration** (`executive_agent.py` — 3,012 LOC, `task_scheduler.py` — 1,772 LOC)
- **Legacy harness** (`harness/harness.py`)
- Active V2 implementations (`scheduler/`, `coordinator/`, `planner/`, `task_graph/`)
- Workflow state machines (`workflow_state_machine.py`, `workflow_engine.py`)
- Context management (`context/`, `session/`, `context_assembler.py`)
- Many utility modules

**`services/assistant_manager.py` is a god class** (907 LOC):
- Manages wake word detection loop
- Owns audio state machine
- Handles conversation mode
- Routes commands to `UnifiedInputPipeline`
- Manages greeting delivery
- Manages proactive engine
- Subscribes to event bus
- Has legacy `process_text_pipeline()` compatibility method

**ARCHITECTURE.md is outdated**: Still references PySide6 UI which was removed (commit `b7dacaa`). Current frontend is React + Tauri.

**Competing orchestration authorities** exist:
- `core/orchestrator.py` (Orchestrator class — ACTIVE)
- `core/executive_agent.py` (ExecutiveAgent — 3,012 LOC — LEGACY but imported)
- `core/task_scheduler.py` (TaskScheduler — 1,772 LOC — LEGACY)
- `core/harness/harness.py` (SamHarness — LEGACY)
- `core/coordinator/coordinator.py` (V2 Coordinator — ACTIVE)

**`workflows/` and `capabilities/`** create fragmented capability implementations:
- Browser logic lives in: `capabilities/browser/`, `execution/adapters/browser.py`, `execution/drivers/browser/`, `workflows/browser/`
- WhatsApp logic lives in: `capabilities/whatsapp/`, `execution/adapters/whatsapp.py`, `execution/drivers/whatsapp/`, `workflows/whatsapp/`

---

## 6. Dependency Direction Violations

| Violation | Severity | Evidence |
|---|---|---|
| `core/orchestrator.py` imports `workflow_state_machine.py` (application-specific) | MEDIUM | `from core.workflow_state_machine import BaseWorkflowStateMachine, WhatsAppWorkflowStateMachine, ...` |
| `core/executive_agent.py` imports from `services/proactive_suggestion_engine` | MEDIUM | `import services.proactive_suggestion_engine as pse` |
| `services/assistant_manager.py` imports from `core/orchestrator.py` | LOW | Expected — services depend on core |
| `server/router.py` directly imports `execution/adapters/files.py` | MEDIUM | Skips the tool calling boundary for file operations |
| `core/task_scheduler.py` imports `core/fast_router.py` | LOW | Scheduler should not invoke routing |

---

## 7. The Actual Production Execution Chain

For a typical actionable task (e.g., "play Weightless on Spotify"):

```
User speaks → AudioInputRuntime (mic owner)
  → ConversationSession (VAD + STT)
  → UserInputQueue (via input_event.py)
  → AssistantManager._input_consumer_loop() (InputConsumerThread)
  → TranscriptQualityGate.evaluate()
  → UnifiedInputPipeline.submit()
  → Orchestrator.process_turn() [or MainAgent route]
  → MainAgent.classify_intent() [PydanticAI]
  → IntentDecisionContract [TASK_ACTIONABLE]
  → Orchestrator.submit_task()
  → PlannerAgent.plan()
  → TaskGraph [steps: open_spotify, search_song, play]
  → DeterministicScheduler.submit_graph()
  → Per step: ResourceManager.acquire_lock()
  → ExecutionAgent._execute_step()
  → ToolCallingLayer.call_tool()
  → ApprovalManager (if sensitive)
  → BaseTool._do_execute()
  → Driver (spotify/driver.py)
  → VerifierAgent.verify()
  → TaskStateStore.transition_canonical_task()
  → emit_event() → EventBus → WebSocket → React Frontend
```

---

## 8. Voice Architecture (Frontend-Owned Audio)

The frontend owns audio capture and playback:
- `AudioInputManager.ts` — captures microphone, streams binary PCM to backend via WebSocket
- `AudioPlaybackManager.ts` — plays TTS audio received from backend
- `audioProtocol.ts` — defines the binary protocol

Backend:
- `server/audio_ingress.py` — receives audio frames via WebSocket
- `pipelines/voice/speech_input_runtime.py` — STT processing
- `services/voice/conversation_session.py` — conversation turn management with VAD + wake word

> [!NOTE] There are TWO audio input paths: (1) Frontend-owned via WebSocket (current), (2) Backend-owned via `services/audio/audio_input_runtime.py` (legacy/alternative). Both appear to be active for different pipeline configurations.
