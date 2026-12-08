# SAM — Phase 9R-A Dependency Analysis
## Audit Date: 2026-11-25

---

## 1. Import Architecture Overview

SAM's intended dependency direction:
```
contracts → core → execution → security → server → services
```

The actual dependency direction has several violations.

---

## 2. Architectural Boundary Violations

### HIGH PRIORITY Violations

| Violation | Source | Target | Type | Severity |
|---|---|---|---|---|
| Orchestrator imports app-specific workflow types | `core/orchestrator.py:40-47` | `core/workflow_state_machine.py` (WhatsAppWorkflowStateMachine, SpotifyWorkflowStateMachine) | Core imports application-specific | HIGH |
| ExecutiveAgent imports services layer | `core/executive_agent.py:49` | `services/proactive_suggestion_engine` | Core imports service | HIGH |
| Server router bypasses tool calling layer | `server/router.py:31` | `execution/adapters/files.py:FileReadTool` | Server directly imports execution adapter | HIGH |
| AssistantManager is a composition root but lives in services | `services/assistant_manager.py` | `core/`, `server/`, `providers/`, `pipelines/` | Composition responsibility misplaced | MEDIUM |

### MEDIUM PRIORITY Violations

| Violation | Source | Target | Severity |
|---|---|---|
| Legacy TaskScheduler imports routing | `core/task_scheduler.py` | `core/fast_router.py` | MEDIUM — scheduler should not route |
| workflow_state_machine in core | `core/workflow_state_machine.py` | Application-specific (WhatsApp, Spotify, Browser) | MEDIUM — should be in workflows/ |
| core/harness imports task_scheduler (legacy) | `core/harness/harness.py` | `core/task_scheduler.py` | MEDIUM — both legacy |

---

## 3. Circular Import Analysis

The following potential circular imports were identified through static analysis:

| Potential Cycle | Evidence | Severity |
|---|---|---|
| `core/orchestrator.py` → `core/task_state_store.py` → `contracts/task_state.py` → `contracts/` | TaskStateStore imports from contracts; Orchestrator imports TaskStateStore | LOW (clean chain) |
| `core/events.py` ↔ `core/event_bus.py` | Both import from each other potentially | REVIEW_REQUIRED |
| `services/assistant_manager.py` → `core/orchestrator.py` → `core/scheduler/scheduler.py` → `execution/agents/execution_agent.py` | Long chain but unidirectional | OK |

---

## 4. High Fan-In Modules (Most Imported)

| Module | Approximate Importers | Risk |
|---|---|---|
| `contracts/task_state.py` | 15+ | ACCEPTABLE — contracts should be widely imported |
| `contracts/action_result.py` | 12+ | ACCEPTABLE |
| `core/task_state_store.py` | 10+ | HIGH — god module, too many direct importers |
| `core/events.py` | 10+ | MEDIUM — global state concern |
| `core/event_bus.py` | 8+ | MEDIUM |
| `logs/logger.py` | All modules | ACCEPTABLE — logging is universal |
| `contracts/tool.py` (BaseTool) | 8+ adapters | ACCEPTABLE |

---

## 5. High Fan-Out Modules (Most Imports)

| Module | Approximate Imports | Risk |
|---|---|---|
| `services/assistant_manager.py` | 20+ | HIGH — god class |
| `core/orchestrator.py` | 15+ | HIGH — large file |
| `core/executive_agent.py` | 15+ | HIGH — legacy god file |
| `server/router.py` | 12+ | MEDIUM — many dependencies |
| `core/scheduler/scheduler.py` | 10+ | ACCEPTABLE |

---

## 6. External Dependency Audit

### Python Dependencies (`requirements.txt`)

| Package | Version | Purpose | Usage | Status |
|---|---|---|---|---|
| `pydantic-ai-slim` | ==2.66.0 | PydanticAI agent framework | MainAgent, PlannerAgent, ExecutionAgent, VerifierAgent | ACTIVE — pinned version |
| `fastapi` | ≥0.138.0,<1 | REST + WebSocket server | `server/` | ACTIVE |
| `uvicorn` | ≥0.49.0,<1 | ASGI server | `server/lifecycle.py` | ACTIVE |
| `pydantic` | ≥2.6.0 | Data validation | Contracts, server schemas | ACTIVE |
| `pydantic-settings` | ≥2.2.0 | Settings management | `config/settings.py` | ACTIVE |
| `google-genai` | ≥0.1.0 | Google AI SDK | `providers/llm/` | ACTIVE |
| `google-generativeai` | ≥0.8.0 | Legacy Google AI SDK | May be REDUNDANT with google-genai | REVIEW_REQUIRED |
| `torch` | ≥2.2.0 | PyTorch ML | Local models, Silero VAD | ACTIVE (LOCAL mode only) |
| `torchaudio` | ≥2.2.0 | Audio ML | VAD | ACTIVE (LOCAL mode only) |
| `transformers` | ≥4.40.0 | HuggingFace models | Local model engine | ACTIVE (LOCAL mode only) |
| `onnxruntime` | ≥1.17.0 | ONNX model inference | Kokoro TTS, OpenVINO STT | ACTIVE |
| `faster-whisper` | ≥1.0.0 | STT | LOCAL pipeline | ACTIVE |
| `openwakeword` | ≥0.6.0 | Wake word detection | LOCAL pipeline | ACTIVE |
| `silero-vad` | ≥5.1.0 | Voice activity detection | LOCAL pipeline | ACTIVE |
| `chromadb` | ≥1.5.9 | Vector database | Memory subsystem | ACTIVE |
| `playwright` | ≥1.42.0 | Browser automation | Chrome CDP driver | ACTIVE |
| `pywin32` | ≥306 | Windows APIs | Desktop automation | ACTIVE |
| `PyAutoGUI` | ≥0.9.54 | GUI automation | Desktop driver | ACTIVE |
| `SpeechRecognition` | ≥3.10.0 | Cloud STT | CLOUD pipeline | ACTIVE |
| `pyttsx3` | ≥2.90 | Legacy TTS | May be OBSOLETE (Kokoro is primary) | REVIEW_REQUIRED |
| `PyAudioWPatch` | ≥0.2.12 | Audio I/O | Backend audio capture | ACTIVE |
| `audioop-lts` | ≥0.2.0 | Audio processing | Audio pipeline | ACTIVE |
| `loguru` | ≥0.7.2 | Logging | All modules | ACTIVE |
| `RapidFuzz` | ≥3.6.0 | Fuzzy string matching | Contact resolver, song matcher | ACTIVE |
| `chromadb` | ≥1.5.9 | Vector database | Memory | ACTIVE |
| `scikit-learn` | ≥1.4.0 | ML utilities | Embeddings | ACTIVE |
| `watchdog` | ≥4.0.0 | File watching | Unknown usage | REVIEW_REQUIRED |
| `pytest` | ≥8.0.0 | Testing | Tests only | TEST_ONLY |
| `pytest-asyncio` | ≥1.4.0,<2 | Async testing | Tests only | TEST_ONLY |
| `accelerate` | ≥0.28.0 | Model optimization | Local models | OPTIONAL_PRODUCTION |

> [!WARNING] `google-generativeai` and `google-genai` may be redundant. The newer `google-genai` package may supersede the legacy `google-generativeai`. Verify actual imports.

> [!NOTE] `pyttsx3` is a legacy offline TTS engine. With Kokoro ONNX as primary TTS, this may be obsolete. Verify import usage.

### Rust/Tauri Dependencies (`src-tauri/Cargo.toml`)

| Crate | Version | Purpose | Status |
|---|---|---|---|
| `tauri` | 2 | Tauri desktop host | ACTIVE |
| `tauri-plugin-dialog` | 2 | Native file dialogs | ACTIVE |
| `tauri-plugin-notification` | 2 | System notifications | ACTIVE |
| `tauri-plugin-process` | 2 | Process management | ACTIVE |
| `serde` | 1.0 | Serialization | ACTIVE |
| `tokio` | 1 | Async runtime | ACTIVE |
| `reqwest` | 0.12 | HTTP client | ACTIVE — backend health checks |
| `uuid` | 1 | UUID generation | ACTIVE |

### Frontend Dependencies (from package.json structure)

| Package | Purpose | Status |
|---|---|---|
| `react` | UI framework | ACTIVE |
| `typescript` | Type safety | ACTIVE |
| `vite` | Build tool | ACTIVE |
| `tailwindcss` | CSS framework | ACTIVE |
| `lucide-react` | Icon library | ACTIVE |
| `@tauri-apps/api` | Tauri IPC | ACTIVE |

---

## 7. Import Dependency Edges (Subsystem Level)

```mermaid
flowchart TD
    FE["Frontend (React/TS)"] -->|WebSocket/REST| SRV["Server (FastAPI)"]
    SRV -->|Events| FE
    
    SRV --> UIP["UnifiedInputPipeline"]
    SRV --> APM["ApprovalManager"]
    SRV --> ORCH["Orchestrator"]
    
    UIP --> ORCH
    ORCH --> MA["MainAgent"]
    ORCH --> PLAN["PlannerAgent"]
    ORCH --> SCHED["DeterministicScheduler"]
    ORCH --> DB["TaskStateStore"]
    
    MA --> PROV["Providers (LLM)"]
    PLAN --> PROV
    
    SCHED --> EXEC["ExecutionAgent"]
    SCHED --> RES["ResourceManager"]
    SCHED --> VERIF["VerifierAgent"]
    
    EXEC --> TCL["ToolCallingLayer"]
    TCL --> PERM["PermissionManager"]
    TCL --> ADAPTERS["Tool Adapters"]
    
    ADAPTERS --> DRIVERS["Drivers (browser/desktop/spotify/wa)"]
    ADAPTERS --> CAPS["Capabilities (browser/spotify/wa)"]
    
    APM --> DB
    APM --> CAP["CapabilitySigner"]
    
    PROV --> DB_PROV["External LLM APIs"]
    DRIVERS --> CHROME["Chrome (CDP)"]
    DRIVERS --> WIN["Windows APIs"]
    DRIVERS --> SPOTIFY_APP["Spotify Application"]
    DRIVERS --> WA_APP["WhatsApp Application"]
    
    style ORCH fill:#ff9999
    style DB fill:#ffcc99
    style APM fill:#ffcc99
```

---

## 8. Legacy Dependency Chains (Risk Indicators)

The following import chains indicate potential legacy code is still on live paths:

```
services/action_executor.py
  → core/executive_agent.py (ExecutiveAgent)  ← LEGACY (3,012 LOC)
    → core/goal.py (Goal, GoalStatus)          ← LEGACY
    → core/event_bus.py
    → core/vision_interfaces.py (GoalPlannerPlugin)
    
core/harness/harness.py
  → core/task_scheduler.py (get_task_scheduler)  ← LEGACY (1,772 LOC)
    → core/fast_router.py
    → contracts/task_state.py

core/workflow_state_machine.py  ← Application-specific in core/
  → (WhatsApp, Spotify, Browser workflow state machines)
  ← imported by core/orchestrator.py  ← Creates architectural violation
```

---

## 9. Dynamic Import Analysis

SAM uses lazy dynamic imports extensively via `get_X()` singleton factories. This is intentional for startup performance but makes static analysis incomplete.

| Pattern | Usage | Risk |
|---|---|---|
| `from X import get_X; get_X()` | 50+ locations | LOW — consistent pattern |
| String-based tool registration | `execution/tools/builtins.py` | LOW — static registry |
| `hasattr(pse, "ask_ai_general")` | `core/executive_agent.py:50` | MEDIUM — runtime duck-typing |
| `type().__name__ in ("MagicMock", "Mock")` | `core/executive_agent.py:51` | HIGH — test detection in production code |

> [!CAUTION] `core/executive_agent.py` line ~50 checks `type(pse.ask_ai_general).__name__ in ("MagicMock", "Mock")`. This is test infrastructure leaking into production code — a significant antipattern.
