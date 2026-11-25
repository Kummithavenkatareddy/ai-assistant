# SAM — Phase 9A: Comprehensive Core Framework Architecture Audit

**Audit Date:** 2026-11-25  
**Auditor Role:** Principal Software Architect, Senior AI Systems Engineer, Distributed Systems Engineer, Security Reviewer  
**Repository Baseline:** Branch `agents-hardening`, Commit `356c5321192bb27d82ffa37c46baff514750006b` (`feat: implement phase 8 and phase 9 core orchestration and frontend components`)  
**Workspace Constraint:** Strictly read-only / verification-only audit; zero production source, test, manifest, Git index, or production DB mutations.

---

## Maturity Scale Definitions (M0–M5)
- **M0 (Absent):** Concept only or empty scaffolding.
- **M1 (Prototype):** Exists in code, unintegrated or bypassed in production.
- **M2 (Partial):** Wired on primary path with material bypasses, missing invariants, or broken edge cases.
- **M3 (Functional):** Production path wired end-to-end; isolated tests pass with minor operational debt.
- **M4 (Hardened):** Converged, fault-tolerant, verified under concurrency & crash-recovery testing.
- **M5 (Production Release):** Full soak validation, packaged installers, security sign-off.

---

## 1. Repository Integrity & Git Baseline

**[SOURCE VERIFIED]** Captured verbatim before any isolated tests ran:
- **Branch:** `agents-hardening`
- **HEAD Commit:** `356c5321192bb27d82ffa37c46baff514750006b` (`Wed Nov 25 19:30:45 2026 +0530`)
- **Staged / Unstaged / Untracked / Whitespace Check:** All clean (`0` modified, `0` staged, `0` untracked).
- **Phase 9 Status:** Phase 9 development has **already started and been committed** in `356c532` (extending Phase 8 orchestration with `UnifiedInputPipeline -> MainAgent -> Orchestrator.submit_task -> DeterministicScheduler -> ExecutionAgent -> AgentHarness -> ToolCallingLayer -> VerifierAgent -> Orchestrator._finalize_parent`, `thinking-orbs@0.3.2` Orb UX, and `server/app.py` recovery startup).
- **Environment Tooling:** Python `3.14.3` (`agent\Scripts\python.exe`), Node `v24.14.0`, npm `11.9.0`; workstation `8` logical CPUs, `33,957,662,720` bytes RAM (~31.6 GiB).
- **Production SQLite Inspection (`database/memory.db`, opened `?mode=ro`):** 27 tables verified (`canonical_tasks`: 302 rows [`COMPLETED`: 54, `FAILED`: 128, `CANCELLED`: 10, `WAITING_FOR_USER`: 110], `tasks`: 451, `task_events`: 833, `task_plans`: 1, `task_dispatch_claims`: 31, `trusted_approvals`: 50, `execution_attempts`: 1, `approval_audit_log`: 139, `browser_task_contexts`: 856, `conversation_sessions`: 0).

---

## 2. Historical Architecture & Phase 8 10-Point Verification

Against historical reports (`SAM_ORCHESTRATION_PHASE_8_INTEGRATION_AUDIT.md`, `SAM_ORCHESTRATION_PHASE_8_DELIVERY_REPORT.md`, `SAM_ORCHESTRATION_PHASE_9_ENTRY_AUDIT.md`, `SAM_ORCHESTRATION_PHASE_9_ORB_DELIVERY_REPORT.md`, `ARCHITECTURE.md`, `DECISIONS.md`, `SECURITY_ARCHITECTURE.md`, `SAM_FRONTEND_OWNED_AUDIO_ARCHITECTURE_DELIVERY_REPORT.md`):

| # | Phase 8 Audit Finding | Current Status (`356c532`) | Direct Source & Test Verification |
| :-: | :--- | :--- | :--- |
| 1 | Two competing production execution routes | **PARTIALLY RESOLVED** | REST `/api/commands`, WS `SUBMIT_COMMAND`, Voice, and `V2ProductionAdapter(is_shadow=False)` now converge via `UnifiedInputPipeline` (`L204-240`) -> `Orchestrator.submit_task` (`[TEST VERIFIED]` `test_phase9_routing.py`). **However**, legacy `TaskScheduler` / `ExecutiveAgent` routes persist in `server/router.py:254,651`, `server/ws.py:416`, `core/orchestrator.py:740,787`, `UnifiedInputPipeline` Branches 2/3.5/4, and `AssistantManager`. |
| 2 | Incomplete parent task finalization | **RESOLVED WITH EVIDENCE** | `core/orchestrator.py:326-453` (`_schedule_parent`, `_finalize_parent`) + `DeterministicScheduler._check_graph_completion` (`core/scheduler/scheduler.py`). Verified by passing `tests/execution/test_phase9_lifecycle.py` `[TEST VERIFIED]`. |
| 3 | Missing orchestrator startup recovery | **RESOLVED WITH EVIDENCE** | `server/app.py:38-40` runs `ApprovalManager.startup_crash_recovery_sweep()` + `orchestrator.recover_durable_queue()`; invalid legacy admissions park cleanly (`core/orchestrator.py:460-576`). Verified by `test_phase9_recovery.py`, `test_recovery_invalid_admission.py`, `test_server_fresh_startup.py` `[TEST VERIFIED]`. |
| 4 | Incomplete typed execution and `AgentHarness` convergence | **PARTIALLY RESOLVED** | Nodes with `parent_task_id` run via `DeterministicScheduler._execute_task_worker` (`L589-612`) -> `PydanticAIExecutionAgent.execute_step` -> `AgentHarness.execute_assigned_step` -> `ToolCallingLayer` (`test_phase9_execution_chain.py` passed). Fallback `else` branch (`scheduler.py:615`) remains for legacy step calls without `parent_task_id`. |
| 5 | Incorrect `OUTCOME_UNKNOWN` mapping | **RESOLVED WITH EVIDENCE** | `contracts/agents/orchestration.py:61` maps `FinalTaskOutcome.OUTCOME_UNKNOWN -> TaskStateEnum.OUTCOME_UNKNOWN` `[SOURCE VERIFIED]`. Note: `CANONICAL_TO_GRAPH_STATUS_MAP` (`contracts/task_state.py:175-189`) omits `OUTCOME_UNKNOWN` and `PARTIALLY_COMPLETED`. |
| 6 | Incorrect `PARTIALLY_COMPLETED` mapping | **RESOLVED WITH EVIDENCE** | `contracts/agents/orchestration.py:58` maps `PARTIALLY_COMPLETED -> TaskStateEnum.PARTIALLY_COMPLETED` `[SOURCE VERIFIED]`. (`CANONICAL_TO_GRAPH_STATUS_MAP` still missing `PARTIALLY_COMPLETED`, failing `test_canonical_to_graph_mapping_completeness`). |
| 7 | Production cancellation bypass | **CONFIRMED UNRESOLVED** | `UnifiedInputPipeline` (`L218`) calls `orchestrator.cancel_task()`, **but** `server/router.py:651-668` (`/api/tasks/{id}/cancel`) and `server/ws.py:416-427` (`CANCEL_TASK`) still call `get_task_scheduler().cancel_task()`, bypassing `DeterministicScheduler` and the `INVOKING`/`OUTCOME_UNKNOWN` guard (`orchestrator.py:596-602`). |
| 8 | Unsafe modification of executing plans | **CONFIRMED UNRESOLVED** | `Orchestrator.modify_task()` (`core/orchestrator.py:635-704`) writes `plan_vN` to `task_plans` without cancelling, serializing against, or rescheduling the executing `DeterministicScheduler` graph; fails offline with `PlanValidationError` (`test_orchestrator_phase7.py`). |
| 9 | Incomplete mixed-workload concurrency validation | **PARTIALLY RESOLVED** | Isolated SQLite claim benchmark passes (`100` claims / `4` workers, `p50=17.48ms`, `0` leaks), and `test_phase8_reliability.py` passes, but full mixed chat + multi-step task + live modification + approval suspend/resume soak validation is absent. |
| 10 | Incomplete desktop and voice integration | **PARTIALLY RESOLVED** | React `OperationalOrb` (`thinking-orbs@0.3.2`), `useTaskActivity.ts` (1.5s poll + WS `task_summary`), and `audio_architecture` tests pass (`52/52` FE, `115/115` voice+provider BE). **However**, `cargo check` fails (`binaries/sam-backend` missing), `ConversationSession._lock` blocks during routing/LLM, and `RESOLVE_APPROVAL` does not resume `DeterministicScheduler` steps. |

---

## 3. Subsystem Maturity Ratings (M0–M5)

| Subsystem | Maturity | Core Evidence Summary |
| :--- | :---: | :--- |
| **Production Startup & ASGI Lifecycle** | **M3** | `main.py` + `server/app.py` fails closed on approval recovery, runs `recover_durable_queue()`, sets `execution_ready`; `cargo check` packaging fails (`binaries/sam-backend`). |
| **Unified Input & Intent Routing** | **M2** | `MainAgent` + `UnifiedInputPipeline` primary path converged; caller `intent_decision` override trust gap, PII plaintext logs, and `self._scheduler=None` Branch 4 remain. |
| **Orchestration & Scheduling** | **M3** | `Orchestrator -> DeterministicScheduler -> ExecutionAgent -> VerifierAgent -> _finalize_parent` wired; REST/WS `/cancel` bypasses it, `modify_task` unsafe, unbounded `_graphs`. |
| **Continuous Voice & Audio** | **M2** | Frontend `SAM1`/`SAM2` Web Audio (`echoCancellation: true`) + Wake/Silero/Whisper/Kokoro tests pass; `ConversationSession._lock` blocks on LLM/routing, no streaming STT in production, broken `InterruptRouter`. |
| **Context & Memory Architecture** | **M2** | `SessionContext`/`TurnContext`/`TaskStateStore` separation clear, but `memory/__init__` <-> `core/__init__` circular import breaks `test_database_isolation.py`, `conversation_sessions` unused (`0` rows). |
| **Agents & Planning Contracts** | **M2** | Four PydanticAI agents operational; `contracts/agents/` has 2 runtime-neutrality import violations, `CANONICAL_TO_GRAPH_STATUS_MAP` incomplete, offline replan crashes. |
| **Trusted Execution & Security Policy** | **M2** | Strong HMAC capability, `trusted_approvals`, hash-chained ledger, `PathSanitizer`; **broken** UI approval suspend/resume loop (`WAITING_FOR_CONFIRMATION` collapsed to `FAILED`) + fail-open catch (`L677-680`). |
| **Modular Tool & Capability Registry** | **M2** | 4 fragmented registries (`Tool`, `Capability`, `Skill`, `Verification`); `capabilities/` empty scaffold; adding new app still touches hardcoded router/planner patterns. |
| **Persistence & Recovery** | **M3** | 27-table SQLite WAL store, `BEGIN IMMEDIATE` dispatch claims, atomic approval finalization; 110 parked legacy records in `memory.db`, missing Windows handle TOCTOU check. |
| **Frontend & Tauri Desktop UI** | **M3** | Vitest `52/52` & Vite build pass, `thinking-orbs` operational projection verified; `CANCEL_TASK` & `/api/system/telemetry` hit legacy scheduler, Tauri offline check fails. |

---

## 4. Deep Subsystem Architecture Audits & 15 Verified Mermaid Diagrams

### Diagram 1: Overall System Component Map (Actual Current Implementation)

```mermaid
flowchart TB
    subgraph Client["Desktop / Browser Frontend (React + Tauri 2)"]
        UI["App.tsx / OperationalOrb / TaskList / ApprovalCard"]
        AIM["AudioInputManager (16kHz AudioWorklet + AEC)"]
        APM["AudioPlaybackManager (Web Audio Buffer)"]
        API["api.ts + websocketService.ts (SAM1/SAM2)"]
    end

    subgraph TauriHost["Tauri 2 Host (src-tauri)"]
        LIB["lib.rs -> backend.rs (spawns sam-backend or python main.py)"]
    end

    subgraph Server["FastAPI / Uvicorn Server (server/)"]
        APP["app.py Lifespan (Store -> Approval Sweep -> Queue Recovery)"]
        REST["router.py REST Endpoints"]
        WS["ws.py WebSocket Manager & EventBus '*' Bridge"]
        AUDGW["audio_ingress.py (SAM1 Decoder)"]
    end

    subgraph Voice["Voice Subsystem (services/ & pipelines/)"]
        AIR["AudioInputRuntime (CLIENT_INGRESS)"]
        CS["ConversationSession + TurnManager (Silero VAD) + WakeWord"]
        STT["STTProvider (OpenVINO / Faster-Whisper)"]
        TTS["TTSRuntime (Kokoro ONNX -> SAM2 WS / Local)"]
    end

    subgraph Core["Orchestration & Legacy Plane (core/ & execution/)"]
        UIP["UnifiedInputPipeline"]
        MA["MainAgent (3-Layer Classification)"]
        ORCH["Orchestrator (Canonical Parent Lifecycle)"]
        DS["DeterministicScheduler (4 Workers)"]
        EA["ExecutionAgent -> AgentHarness -> ToolCallingLayer"]
        VA["VerifierAgent -> VerificationRegistry"]
        LEG["LEGACY (STILL REACHED): TaskScheduler / ExecutiveAgent / ConversationTaskRouter"]
    end

    subgraph State["Persistence & Providers"]
        DB[("SQLite WAL (27 Tables): TaskStateStore & SecurityAuditLedger")]
        GW["LLM Gateway (OpenRouter -> Gemini -> OpenAI -> xAI / Local)"]
    end

    TauriHost -. spawns .-> APP
    UI --> API
    AIM -->|SAM1 PCM16| WS
    WS -->|SAM2 Audio| APM
    API --> REST
    API --> WS
    WS --> AUDGW --> AIR --> CS --> STT --> UIP
    REST -->|/api/commands| UIP
    WS -->|SUBMIT_COMMAND| UIP
    UIP --> MA
    MA -->|ACTIONABLE_TASK / CONTROL| ORCH
    MA -->|CHAT| GW
    MA -->|CHAT Speak| TTS -->|SAM2| WS
    ORCH --> DS --> EA --> VA --> ORCH
    EA --> DB
    ORCH --> DB
    ORCH --> GW
    REST -->|"LEGACY BYPASS: /cancel, /telemetry"| LEG
    WS -->|"LEGACY BYPASS: CANCEL_TASK"| LEG
    CS -->|Barge-in| LEG
```

---

### Diagram 2: Actual Startup & Shutdown Lifecycle Sequence

```mermaid
sequenceDiagram
    participant Tauri as Tauri backend.rs
    participant Main as main.py
    participant Life as server/lifecycle.py
    participant App as server/app.py Lifespan
    participant Store as TaskStateStore
    participant AM as ApprovalManager
    participant Orch as Orchestrator
    participant Asst as AssistantManager

    Tauri->>Main: Spawn sam-backend or python main.py --server --headless
    Main->>Life: start_server_in_thread()
    Life->>App: Start Uvicorn (port, auth token)
    App->>Store: get_task_state_store() [init tables/PRAGMA WAL]
    App->>AM: startup_crash_recovery_sweep() [fail-closed on err]
    App->>Orch: recover_durable_queue() [reconstruct valid or park REVIEW_REQUIRED]
    App->>App: execution_ready = True (/health ready)
    Main->>Asst: assistant.start()
    Asst->>Asst: Start LifecycleManager, DesktopContext, TTSRuntime, STT, WakeWord, AudioInputRuntime(CLIENT_INGRESS), ConversationSession
    Note over Tauri,Asst: On Exit / WindowEvent::Destroyed:
    App->>Orch: get_scheduler().shutdown(wait=False)
    Main->>Asst: Shutdown SpeechInputRuntime & Assistant services
```

---

### Diagram 3: Production Execution Routing (Actual Routes vs Legacy Bypasses)

```mermaid
flowchart LR
    V["Voice Transcript"] --> UIP["UnifiedInputPipeline.submit()"]
    R["REST POST /api/commands"] --> UIP
    W["WS SUBMIT_COMMAND"] --> UIP
    A["V2ProductionAdapter (is_shadow=False)"] --> UIP

    UIP -->|"Bypass if metadata.intent_decision"| EXT{"Injected Decision?"}
    UIP -->|"Normal"| MA["MainAgent.classify_sync()"]

    MA -->|ACTIONABLE_TASK| ORCH["Orchestrator.submit_task()"]
    MA -->|TASK_CONTROL / MOD| ORC2["Orchestrator.cancel_task() / modify_task()"]
    MA -->|CHAT| CHAT["gateway.generate_chat() + speak()"]
    MA -->|CLARIFICATION_REQUIRED| CLAR["Return clarification prompt"]
    EXT -->|"Unmatched / Branch 2,3.5,4"| CRASH["Legacy ExecutiveAgent / ConversationTaskRouter / self._scheduler.create_task() (None -> Crash!)"]

    RC["REST POST /api/tasks/:id/cancel"] -->|"BYPASS!"| TS["Legacy get_task_scheduler().cancel_task()"]
    WC["WS CANCEL_TASK"] -->|"BYPASS!"| TS
    TEL["REST GET /api/system/telemetry"] -->|"BYPASS!"| TS
    AG["REST GET /api/agents"] -->|"BYPASS!"| TS
    APPR["REST /api/approvals/resolve & WS RESOLVE_APPROVAL"] -->|"BROKEN LINK"| APMAN["ApprovalManager (Does NOT wake DeterministicScheduler.confirm_task!)"]
```

---

### 4.1 Continuous Voice Interaction Subsystem Audit

**[PRODUCTION PATH VERIFIED]** & **[SOURCE VERIFIED]**
- **Capture (`AudioInputManager.ts`):** `16kHz`, mono, `80ms` (`1280` Int16 samples) via `AudioWorklet`, Web Audio `getUserMedia` sets `echoCancellation: true`, `noiseSuppression: true`, `autoGainControl: true`. Outgoing queue bounded at `MAX_QUEUE_DEPTH = 50` frames (~4s). Packed into 32-byte `SAM1` WS frames.
- **Ingress (`server/ws.py` -> `server/audio_ingress.py` -> `services/audio/audio_input_runtime.py`):** Default `mode="CLIENT_INGRESS"` prevents backend PyAudio hardware mic conflict. Continues receiving frames during TTS playback and background task execution.
- **Wake-Word (`services/wakeword/engine.py`, `providers/wakeword/openwakeword_provider.py`):** `OpenWakeWordDetector` (`openwakeword==0.6.0`) + `SpeakerWakeVerifier`. Continuous `ConversationSession` keeps session alive (`10s`–`12s` inactivity window) for multi-turn conversation without repeating wake word.
- **VAD & Speech Segmentation (`services/voice/voice_session_manager.py`):** `TurnManager` uses `silero-vad==6.2.1` + RMS fallback (`min_silence_ms=800`, `10s` max turn).
- **STT (`providers/stt/`):** `OpenVINOWhisperSTT` (`Whisper Large-v3` on Intel NPU/GPU/CPU with compiled cache) or `FasterWhisperSTT` (`faster-whisper==1.2.1`, `beam_size=3`, `vad_filter=True`, hallucination regex filters). **Complete-utterance recognition in production:** `StreamingSTTEngine` (`pipelines/voice/streaming_stt_session.py`) is an isolated prototype (`FINAL_TRANSCRIPT`-only agent gate), not active in `ConversationSession`.
- **TTS (`pipelines/voice/tts_runtime.py`, `services/voice/speak.py`):** Kokoro ONNX (`kokoro-onnx==0.4.7`, 24kHz, `15s` hard duration reject), streams binary `SAM2` chunks to `AudioPlaybackManager.ts` (`Web Audio AudioBufferSourceNode`), bypassed if `get_voice_engine() in ("GEMINI_LIVE", "CLOUD", "LIVE")`. Note: `TTSRuntime` is complete-text-to-PCM synthesis, not incremental token-streamed TTS.
- **Concurrency Bottleneck (Confirmed P1):** In `services/voice/conversation_session.py:632`, `_process_turn_async()` acquires `self._lock` right after `provider.transcribe()` and holds it through `IntentionalSpeechGate`, `Layer1IntentRouter`, and `UnifiedInputPipeline.submit("VOICE", ...)`, stalling `on_audio_frame()` while synchronous `MainAgent` / `generate_chat` / `Orchestrator.submit_task` executes!
- **Interruption Conflation (Confirmed P1):** `_handle_barge_in()` (`L596-608`, `rms >= 0.020`, `2`–`3` frames) invokes `interrupt_speech()` AND `get_executive_agent().cancel_active_goal()`, while `services/interrupt_router.py:39` fails silently (`NameError: threading`). **Gemini Live-like seamless full-duplex interruption is NOT achieved** (`IntentionalSpeechGate` + lock contention + non-streaming utterance STT + coupled barge-in).

#### Thread & Async Task Ownership Matrix
| Component | Owner Thread / Loop | Shared State / Locks | Blocks Audio Capture? |
| :--- | :--- | :--- | :--- |
| Frontend Mic Capture | Browser AudioWorklet thread | Bounded `outgoingQueue` (50) | No |
| FastAPI / WebSocket `/ws` | Uvicorn asyncio event loop | `ws_manager` active sockets | No |
| `ConversationSession.on_audio_frame` | Ingress / runtime callback thread | `ConversationSession._lock` (RLock) | **YES if turn worker holds `_lock`** |
| `ConversationSession._process_turn_async` | Worker thread | Holds `self._lock` across `UnifiedInputPipeline.submit` (`L632`) | **Blocks `on_audio_frame` during LLM/orch** |
| `TTSRuntime._worker_loop` | Dedicated daemon thread | `Queue` + `ws_manager.send_tts_audio_sync` | No |
| `DeterministicScheduler` | 4-thread `ThreadPoolExecutor` | `TaskStateStore` (`BEGIN IMMEDIATE`) | Only if waiting inside `_process_turn_async` |

### Diagram 4: Actual Current Voice Pipeline Architecture

```mermaid
flowchart LR
    MIC["Frontend Mic (getUserMedia AEC/NS/AGC)"] --> AW["AudioWorklet (16kHz Mono PCM16 80ms)"]
    AW --> AIM["AudioInputManager (max 50 frames)"]
    AIM -->|"WS Binary SAM1"| WSIN["server/ws.py -> AudioIngressGateway"]
    WSIN --> AIR["AudioInputRuntime (CLIENT_INGRESS)"]
    AIR --> CS["ConversationSession.on_audio_frame"]
    CS --> WW["WakeWord (OpenWakeWord) / Barge-in RMS>=0.020"]
    CS --> TM["TurnManager (Silero VAD, 800ms silence)"]
    TM -->|TURN_COMPLETE| STT["OpenVINO / Faster-Whisper (Full Utterance)"]
    STT -->|"Acquires self._lock (BOTTLENECK)"| GATE["IntentionalSpeechGate + Layer1IntentRouter"]
    GATE -->|"Still holds self._lock"| UIP["UnifiedInputPipeline.submit('VOICE')"]
    UIP -->|Response text| SPK["speak() -> TTSRuntime (Kokoro ONNX)"]
    SPK -->|"WS Binary SAM2"| APM["AudioPlaybackManager (Web Audio)"]
    NOTE["NOTE: pipelines/voice/streaming_stt_session.py NOT wired in active ConversationSession"]
```

### Diagram 5: Voice Session & Barge-In State Machine

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> ACTIVATING: Wake phrase detected (OpenWakeWord)
    ACTIVATING --> ACTIVE_LISTENING: Mic session open
    ACTIVE_LISTENING --> TRANSCRIBING: TurnManager end-of-speech (800ms silence)
    TRANSCRIBING --> INPUT_READY: Valid STT transcript
    TRANSCRIBING --> ACTIVE_LISTENING: NO_SPEECH / HALLUCINATION_FILTERED
    INPUT_READY --> PROCESSING: Lock acquired -> Gate/L1/UIP (15s watchdog)
    PROCESSING --> SPEAKING: TTS playback started (SAM2 / PLAYBACK_STARTED)
    PROCESSING --> WAITING_FOR_USER: Non-speaking completion / waiting prompt
    SPEAKING --> INTERRUPTING: 2-3 frames rms >= 0.020 -> _handle_barge_in
    INTERRUPTING --> ACTIVE_LISTENING: cancel_tts_audio_sync + ExecutiveAgent.cancel_active_goal
    SPEAKING --> WAITING_FOR_USER: PLAYBACK_COMPLETED
    WAITING_FOR_USER --> IDLE: Inactivity timeout (10s-12s)
```

---

### Diagram 6: Unified Input & Intent Classification Routing

```mermaid
flowchart TD
    IN["Inputs: VOICE / TEXT / WS SUBMIT_COMMAND / REST / V2Adapter"] --> TRUST{"metadata.intent_decision present?"}
    TRUST -->|"Yes (GAP-11 Bypass)"| USEDEC["Trust Caller Decision Directly"]
    TRUST -->|"No"| L1["MainAgent._classify_deterministic()"]
    L1 -->|Matched| VAL["MainAgent._validate_decision()"]
    L1 -->|Miss| LLM["MainAgent._classify_with_model() (PydanticAI + SamGatewayModel)"]
    LLM -->|Fail| FB["MainAgent._fallback_classification()"]
    LLM --> VAL
    FB --> VAL
    USEDEC --> DISPATCH

    subgraph DISPATCH["UnifiedInputPipeline.submit() Early-Return Dispatch"]
        B1["TASK_CONTROL / MOD -> orchestrator.cancel_task() / modify_task()"]
        B2["ACTIONABLE_TASK -> orchestrator.submit_task()"]
        B3["IGNORE -> No-op drop"]
        B4["CHAT -> gateway.generate_chat() + speak()"]
        B5["CLARIFICATION_REQUIRED -> Prompt without task"]
        BFALL["Unmatched Fallthrough -> Branches 2, 3.5, 4 (self._scheduler=None -> AttributeError / ExecutiveAgent)"]
    end
```

---

### Diagram 7: Context & Memory Data Flow

```mermaid
flowchart LR
    U["User Utterance / Transcript"] --> TC["TurnContext (session/context.py)"]
    TC --> SC["SessionContext (max_history_messages=50, active_task_ids, pending_confirmations)"]
    PB["PromptBuilder / ContextManager"] --> SC
    LMM["memory/layered_memory_manager.py"] -->|"CIRCULAR IMPORT HAZARD (GAP-07)"| CA["core/context_assembler.py"]
    LMM --> MEMDB[("SQLite memory tables: episodic_memories=94, daily_summaries=7, task_context_embeddings=749")]
    ORCH["Orchestrator"] --> TCT["TaskContext & CanonicalTaskState (SQLite canonical_tasks)"]
    NOTE["conversation_sessions table exists with 0 rows; Gateway embedding failures fall back to lightweight vectors"]
```

---

### Diagram 8: Orchestration & Canonical Task Lifecycle (`CanonicalTaskState`)

```mermaid
stateDiagram-v2
    [*] --> CREATED
    CREATED --> QUEUED: Admitted
    QUEUED --> PLANNING: Orchestrator._plan_and_schedule
    PLANNING --> RUNNING: PlanValidator + save_task_plan + submit_graph
    PLANNING --> WAITING_FOR_USER: Startup recovery invalid admission (parked)
    RUNNING --> VERIFYING: All graph steps completed
    RUNNING --> WAITING_FOR_USER: Confirmation / Clarification (BROKEN on Tool WAITING_FOR_CONFIRMATION)
    RUNNING --> CANCELLED: Orchestrator.cancel_task (unless INVOKING)
    RUNNING --> OUTCOME_UNKNOWN: Recovery on interrupted INVOKING attempt
    VERIFYING --> COMPLETED: OUTCOME_TO_TASK_STATE_MAP[COMPLETED]
    VERIFYING --> PARTIALLY_COMPLETED: OUTCOME_TO_TASK_STATE_MAP[PARTIALLY_COMPLETED]
    VERIFYING --> FAILED: OUTCOME_TO_TASK_STATE_MAP[FAILED]
    VERIFYING --> OUTCOME_UNKNOWN: OUTCOME_TO_TASK_STATE_MAP[OUTCOME_UNKNOWN]
    OUTCOME_UNKNOWN --> VERIFYING: Manual/reconcile verification
    OUTCOME_UNKNOWN --> WAITING_FOR_USER: Recovery parked
```

---

### Diagram 9: Agent Roles, Typed Contracts & Execution Loop

```mermaid
sequenceDiagram
    participant UIP as UnifiedInputPipeline
    participant MA as MainAgent
    participant Orch as Orchestrator
    participant Plan as PlannerAgent + PlanValidator
    participant Sched as DeterministicScheduler
    participant Exec as ExecutionAgent + AgentHarness
    participant TCL as ToolCallingLayer
    participant Ver as VerifierAgent

    UIP->>MA: classify_sync(text) -> IntentDecision
    MA-->>UIP: ACTIONABLE_TASK
    UIP->>Orch: submit_task(goal)
    Orch->>Plan: plan() -> PlanProposalContract -> TaskGraphContract
    Orch->>Sched: submit_graph(parent_task_id, plan_id, step_id, on_complete)
    Sched->>Exec: _execute_task_worker -> execute_step() -> execute_assigned_step()
    Exec->>TCL: execute_call(ToolCallRequest)
    TCL-->>Exec: ActionResult
    Exec-->>Sched: StepExecutionReport
    Sched->>Ver: _verify_assigned_step() -> VerificationReport
    Ver-->>Sched: VERIFIED_SUCCESS / FAILED / OUTCOME_UNKNOWN
    Sched->>Orch: on_complete -> _finalize_parent()
```

---

### Diagram 10: Tool Execution & Trusted Approval Pipeline

```mermaid
flowchart TD
    REQ["ToolCallRequest"] --> RES["ToolRegistry / ALIAS_MAP + SkillRegistry + PolicyEngine"]
    RES --> SENS{"Static or Dynamic Risk >= CONFIRMATION_REQUIRED?"}
    SENS -->|"No (READ_ONLY / SAFE_WRITE)"| BASE["BaseTool.execute(_do_execute)"]
    SENS -->|"Yes"| ATT["TaskStateStore: Create execution_attempt (PREPARING)"]
    ATT --> APPR{"Existing APPROVED row in trusted_approvals?"}
    APPR -->|"No"| CREATE["Create PENDING trusted_approval -> Return WAITING_FOR_CONFIRMATION"]
    CREATE -.->|"BUG (GAP-02): ExecutionAgent maps to FAILED"| FAIL["Collapsed Step Failure!"]
    APPR -->|"Yes"| CLAIM["Atomic Claim (BEGIN IMMEDIATE) + HMAC Capability Issue"]
    CLAIM -->|"On Exception (GAP-04)"| FAILOPEN["Logs warn & runs tool.execute(cap=None)!"]
    CLAIM -->|"OK"| INV["Update attempt -> INVOKING -> Tool._do_execute(cap)"]
    INV --> AUD["Finalize attempt & CONSUMED approval + SHA-256 hash-chained approval_audit_log"]
```

---

### Diagram 11: Crash Recovery & Startup Reconciliation Flow

```mermaid
flowchart TD
    BOOT["server/app.py Lifespan"] --> SWEEP["ApprovalManager.startup_crash_recovery_sweep()"]
    SWEEP -->|"Revokes stale non-terminal process approvals"| REC["orchestrator.recover_durable_queue()"]
    REC --> SCAN["Scan non-terminal canonical_tasks"]
    SCAN --> ADMIT{"Valid REQUEST_ACCEPTED event AND active plan_id?"}
    ADMIT -->|"No"| PARK["Transition WAITING_FOR_USER / OUTCOME_UNKNOWN -> REVIEW_REQUIRED"]
    ADMIT -->|"Yes"| ATTCHK{"Check execution_attempts"}
    ATTCHK -->|"INVOKING present"| UNK["Preserve OUTCOME_UNKNOWN (No blind external replay!)"]
    ATTCHK -->|"PREPARING / None"| REBUILD["Reconstruct & reschedule uncompleted plan steps"]
```

---

### Diagram 12: Persistence Schema & Write-Authority Boundaries

```mermaid
flowchart TB
    subgraph Writers["Authoritative Writers"]
        ORCH["Orchestrator"]
        SCHED["DeterministicScheduler"]
        AM["ApprovalManager"]
        EB["server/ws.py EventBus '*' Bridge"]
        LEGACY["LEGACY VIOLATIONS: UnifiedInputPipeline Br2 / ConversationTaskRouter"]
    end

    subgraph Tables["SQLite WAL Schema (database/memory.db — 27 Tables)"]
        CT["canonical_tasks (state, versions) + task_plans"]
        EV["task_events + task_executions + tasks"]
        DC["task_dispatch_claims (lease, generation)"]
        SEC["trusted_approvals + execution_attempts + approval_audit_log"]
        BR["browser_task_contexts + checkpoints + events"]
        MEM["episodic_memories + daily_summaries + task_context_embeddings + working_memories + conversation_sessions"]
    end

    ORCH --> CT
    SCHED --> DC
    AM --> SEC
    EB --> EV
    LEGACY -.->|"Direct uncoordinated write"| CT
```

---

### Diagram 13: Concurrency, Threading & Asyncio Ownership

```mermaid
flowchart LR
    subgraph Loops["Event Loops & Worker Pools"]
        L1["Uvicorn asyncio loop (REST + WS + lifespan)"]
        L2["AssistantManager background threads"]
        L3["ConversationSession._lock + _process_turn_async thread"]
        L4["DeterministicScheduler 4-worker ThreadPoolExecutor"]
        L5["TTSRuntime single daemon thread"]
    end

    L1 -->|"Reads/Writes"| DB[("SQLite WAL (BEGIN IMMEDIATE)")]
    L4 -->|"Worker step execution"| DB
    L3 -->|"Holds _lock across UIP/MainAgent/LLM"| L3
    L4 -->|"on_complete"| SCHED["DeterministicScheduler._graphs (Unbounded Dict GAP-15)"]
```

---

### Diagram 14: Frontend / Desktop / Backend Real-Time Sync Architecture

```mermaid
sequenceDiagram
    participant React as App.tsx + useTaskActivity.ts (1.5s poll)
    participant WS as websocketService.ts + api.ts
    participant BackWS as server/ws.py
    participant BackREST as server/router.py
    participant Store as TaskStateStore & EventBus

    BackWS->>React: INITIAL_STATE + real-time EventBus broadcast (with task_summary)
    React->>React: selectOrbPresentation() -> OperationalOrb (thinking-orbs@0.3.2)
    React->>BackREST: GET /api/tasks & GET /api/approvals/pending
    React->>BackWS: WS CANCEL_TASK / RESOLVE_APPROVAL
    Note over BackWS,Store: CANCEL_TASK -> Legacy TaskScheduler! / RESOLVE_APPROVAL -> No scheduler wake!
```

---

### Diagram 15: Modular Capability Onboarding Flow (`ReferenceCapability` Reality Check)

Adding a hypothetical `ReferenceCapability` (e.g., `notes.create`) to SAM today is **NOT** plug-and-play in one location — it requires touching at least **7 distinct files/registries**:

```mermaid
flowchart TD
    N1["1. Driver & Adapter: execution/drivers/ + execution/adapters/notes.py (Tool subclass)"]
    N2["2. Tool Registration: execution/tools/registry.py (+ ALIAS_MAP if aliased)"]
    N3["3. Verification Hook: execution/verification/registry.py (read-only domain verifier)"]
    N4["4. Skill & Policy Rule: core/skills/registry.py (SkillDefinition + PolicyRule)"]
    N5["5. App Spec: core/capability_registry.py & capabilities/notes/capability.py"]
    N6["6. Intent Patterns: execution/agents/main_agent.py / fast_router.py / router.py"]
    N7["7. Offline Plan Heuristic: core/planner/planner.py (_try_heuristic_plan if offline support needed)"]
    N1 --> N2 --> N3 --> N4 --> N5 --> N6 --> N7
```

---

## 5. Security & Filesystem Policy Review

- **Positive Verified Controls:**
  - HMAC-signed single-use `ExecutionCapability` tokens tied to `attempt_id` (`security/approval_manager.py`).
  - Hash-chained SHA-256 tamper-evident `approval_audit_log` (`security/audit_ledger.py`, 139 rows verified in `memory.db`).
  - Strict `PathSanitizer` (`execution/security/path_sanitizer.py`) and `ScopedFileSystemPolicy` (`security/filesystem_policy.py`) blocking traversal, null bytes, Windows DOS reserved names (`CON`, `NUL`, `AUX`, `COM*`, `LPT*`), `.ssh`/`.aws`/`.gnupg`/`Windows`/`ProgramFiles`, and protecting `database/memory.db` & `.env`.
  - `_sanitize_error_msg` in `providers/llm/gateway.py` masks API keys (including `XAI_API_KEY`).
- **Confirmed Security Gaps:**
  - **GAP-04 (`calling_layer.py:677-680`)**: Fail-open `cap=None` exception fallback in sensitive capability issuance.
  - **GAP-11 (`unified_input_pipeline.py:158-167`)**: Caller-supplied `metadata["intent_decision"]` skips `MainAgent` + raw user text logged in clear.
  - **GAP-20**: Path validation before adapter I/O without Windows opened-handle TOCTOU proof.
  - **UI-to-Backend Auth Note:** Ephemeral `SAM_AUTH_TOKEN` works via `X-Session-Token` header / Tauri IPC (`api.ts`, `backend.rs`), though `REST/WS` cancel/approval bypasses weaken control integrity.
