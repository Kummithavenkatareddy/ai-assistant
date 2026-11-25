# SAM — Phase 9A: Verified Production Call Paths

**Audit Date:** 2026-11-25  
**Repository Baseline:** Branch `agents-hardening`, Commit `356c5321192bb27d82ffa37c46baff514750006b`  
**Methodology:** Direct source inspection of production entry points, routers, WebSocket handlers, runtime loops, orchestrator, scheduler, agents, tools, and frontend clients.

---

## 1. Evidence Labels Used

- **[SOURCE VERIFIED]**: Directly observed in repository source code or configuration files.
- **[PRODUCTION PATH VERIFIED]**: Traced end-to-end across caller -> callee boundaries in production code.
- **[TEST VERIFIED]**: Observed in isolated test execution during this audit.
- **[HISTORICALLY REPORTED]**: Claimed in pre-existing markdown audit/delivery reports.
- **[INFERRED]**: Logical deduction from observed source; explicitly marked.
- **[UNKNOWN]**: Could not be verified without live hardware, credentials, or external side effects.

---

## 2. Application Startup & Shutdown Sequence

**[PRODUCTION PATH VERIFIED]**

### 2.1 Desktop Launch (Tauri 2 -> Python Sidecar/Script)
1. Tauri entry `src-tauri/src/lib.rs` invokes setup in `src-tauri/src/backend.rs`.
2. `src-tauri/src/backend.rs` generates/passes `SAM_AUTH_TOKEN`, chooses an available loopback port, and spawns either bundled `binaries/sam-backend` (`sam-backend.exe`) or `python main.py --server --port <port> --headless` with `--token` / `SAM_AUTH_TOKEN`.
   - **[TEST VERIFIED]** `cargo check --manifest-path src-tauri/Cargo.toml --offline` failed because `tauri.conf.json` bundles `binaries/sam-backend`, which does not exist in the unbuilt source tree (`resource path 'binaries\sam-backend' doesn't exist`).
3. `src-tauri/src/backend.rs` polls `GET /health` until healthy.
4. `frontend/src/services/api.ts:10-35` detects Tauri (`isTauri()`), retrieves native `sessionToken` (`get_session_token`) and dynamic `port` (`get_backend_port`) via `frontend/src/services/tauriBridge.ts`, updates `BASE_URL` and `webSocketService` URL (`ws://127.0.0.1:<port>/ws`), and injects `X-Session-Token`.
5. On `WindowEvent::Destroyed`, `src-tauri/src/backend.rs` terminates the spawned child backend process.

### 2.2 Python Server & Runtime Initialization (`main.py` -> `server/app.py` -> `services/assistant_manager.py`)
1. `main.py` parses `--server`, `--port`, `--host`, `--token`, `--headless`.
2. `main.py` calls `server/lifecycle.py:start_server_in_thread()`, which starts Uvicorn hosting FastAPI app from `server/app.py` and blocks up to `startup_timeout=60.0` waiting on `server.started`.
3. `server/app.py` FastAPI `lifespan` executes synchronously/async at ASGI startup:
   - Initializes `get_task_state_store()` (`core/task_state_store.py`, SQLite WAL database with 27 tables when initialized alongside memory tables).
   - Runs `ApprovalManager.startup_crash_recovery_sweep()` (`security/approval_manager.py`), failing closed if an exception occurs.
   - Runs `await asyncio.to_thread(orchestrator.recover_durable_queue)` (`core/orchestrator.py:460-576`), reconstructing valid active plans or parking invalid legacy admissions in `WAITING_FOR_USER` / `OUTCOME_UNKNOWN`.
   - Sets server readiness flag `execution_ready=True` (exposed via `/health`).
   - Mounts REST `router` (`server/router.py`) and WebSocket `/ws` (`server/ws.py`).
4. In parallel/after server launch, `main.py` calls `assistant.start()` (`services/assistant_manager.py`):
   - Starts `LifecycleManager`, `DesktopContextManager`, `LocalModelEngine` (only when `SAM_LLM_MODE == "LOCAL"`), `TTSRuntime` (Kokoro ONNX), `STT` provider, `WakeWordService`, `VoicePipeline`, `AudioInputRuntime(mode="CLIENT_INGRESS")`, `ConversationSession`, `InputConsumerThread`, and `WakeWordSupervisor`.
5. Note on background shutdown:
   - `server/app.py` lifespan teardown calls `orchestrator.get_scheduler().shutdown(wait=False)`.
   - `main.py` shutdown invokes `SpeechInputRuntime` shutdown and assistant teardown.

---

## 3. Unified Input Ingestion & Intent Classification Paths

**[PRODUCTION PATH VERIFIED]**

Four main user-facing channels feed `UnifiedInputPipeline.submit()` (`core/unified_input_pipeline.py`), while some task-control / telemetry / approval endpoints bypass it.

### 3.1 Converged Entry Channels -> `UnifiedInputPipeline.submit()`
| Source | Entry Point | Adapter / Call | Destination |
| :--- | :--- | :--- | :--- |
| **Voice** | Frontend `AudioInputManager.ts` -> WS `SAM1` -> `AudioIngressGateway` -> `AudioInputRuntime` -> `ConversationSession` | `Layer1IntentRouter` pre-check -> `UnifiedInputPipeline.submit("VOICE", ...)` | `core/unified_input_pipeline.py` |
| **REST Text** | `POST /api/commands` (`server/router.py`) | `UnifiedInputPipeline.submit("TEXT", ...)` | `core/unified_input_pipeline.py` |
| **WebSocket Text** | `WS SUBMIT_COMMAND` (`server/ws.py`) | `UnifiedInputPipeline.submit(...)` | `core/unified_input_pipeline.py` |
| **V2 Integration Adapter** | `V2ProductionAdapter.submit_text(is_shadow=False)` (`core/integration/production_adapter.py`) | `get_unified_pipeline().submit("TEXT", ...)` | `core/unified_input_pipeline.py` |

### 3.2 Classification & Routing Decision Tree inside `UnifiedInputPipeline.submit()`
1. If caller supplies `metadata["intent_decision"]`, `core/unified_input_pipeline.py:158-167` accepts it directly without re-running `MainAgent` (**Trust Boundary Gap**: caller-supplied decisions bypass classification).
2. Otherwise `MainAgent.classify_sync()` (`execution/agents/main_agent.py`) runs 3 layers:
   - Layer 1: `_classify_deterministic()` (pattern/fast heuristic match).
   - Layer 2: `_classify_with_model()` via PydanticAI `Agent` + `SamGatewayModel` (`providers/llm/pydantic_ai_adapter.py`).
   - Layer 3: `_validate_decision()` / `_fallback_classification()`.
3. Early-return branches in `core/unified_input_pipeline.py`:
   - `TASK_CONTROL` / `TASK_MODIFICATION` (`L204`): calls `orchestrator.cancel_task()` or `orchestrator.modify_task()`.
   - `ACTIONABLE_TASK` (`L226`): calls `orchestrator.submit_task()`.
   - `IGNORE` (`L245`): drops non-actionable noise/backchannel.
   - `CHAT` (`L342`): calls `providers/llm/gateway.py:generate_chat()` and optionally `services/voice/speak.py:speak()`.
   - `CLARIFICATION_REQUIRED` (`L560`): prompts user without creating a task.
4. **Legacy Fallthrough Hazard (`L262-337`, `L501-543`, `L605-925`)**:
   - If execution does not hit an early return (e.g., injected/unmatched `intent_type`), execution falls into legacy branches:
   - `Branch 2 (L262-337)`: mutates `TaskStateStore` directly to `CANCELLED` and calls `ExecutiveAgent.cancel_active_goal()`.
   - `Branch 3.5 (L501-543)`: `confirmation_resolved == "CONFIRMED"` calls `ExecutiveAgent.resume_goal_with_clarification()`.
   - `Branch 4 (L605-925)`: calls `ConversationTaskRouter` (`core/conversation_task_router.py`, which mutates `CanonicalTaskState` during routing at `L818`, `L860`, `L940`), then calls `self._scheduler.create_task(...)` (`L875-884`) where `self._scheduler = None` (`L28`) -> guaranteed `AttributeError` if reached!

---

## 4. Authoritative Task Orchestration, Planning, Execution & Verification Path

**[PRODUCTION PATH VERIFIED]**

1. **Admission & Planning**:
   - `Orchestrator.submit_task()` (`core/orchestrator.py:326-453`) creates `CanonicalTaskState` in `TaskStateStore` (`QUEUED` -> `PLANNING`), records durable admission event (`REQUEST_ACCEPTED`), and calls `_plan_and_schedule()`.
   - Planning invokes `Planner.plan()` (`core/planner/planner.py`) -> tries deterministic heuristic `_try_heuristic_plan()` (imports `FastRouter` in `core/coordinator/router.py`), else `PlannerAgent.plan_sync()` (`execution/agents/planner_agent.py`) via PydanticAI -> validated by `PlanValidator` (`core/planner/validator.py`).
   - Persists validated plan into `task_plans` (`save_task_plan`), binds `parent_task_id`, `plan_id`, `plan_version`, and step `step_id` onto each `TaskNode`, and transitions canonical task to `RUNNING`.
2. **Scheduling & Dispatch**:
   - `Orchestrator._schedule_parent()` submits `TaskGraphContract` to `DeterministicScheduler.submit_graph(on_complete=...)` (`core/scheduler/scheduler.py:130`).
   - 4-worker `ThreadPoolExecutor` executes `_execute_task_worker`:
     - Acquires atomic SQLite dispatch claim via `TaskStateStore.claim_dispatch()` (`BEGIN IMMEDIATE` on `task_dispatch_claims`).
     - For nodes carrying `parent_task_id`, dispatches directly to `PydanticAIExecutionAgent.execute_step()` (`execution/agents/execution_agent.py`) (**NOTE**: a fallback `else` branch at `scheduler.py:615` remains for legacy step execution without `parent_task_id`).
3. **Trusted Step Execution & Approval Boundary**:
   - `PydanticAIExecutionAgent.execute_step()` instantiates `AgentHarness` (`core/agent_harness.py`) and calls `execute_assigned_step()` (single-step mode; does not enter `AgentHarness.run_loop()`).
   - Tool execution flows through `ToolCallingLayer.execute_call()` (`execution/tools/calling_layer.py`):
     - Resolves tool via `ToolRegistry` (`execution/tools/registry.py`, including `ALIAS_MAP`), `CapabilityRegistry` (`core/capability_registry.py`), or `SkillRegistry` (`core/skills/registry.py` + `core/skills/policy_engine.py`).
     - For sensitive operations: creates `ExecutionAttempt` (`PREPARING` -> `CAPABILITY_ISSUED` -> `INVOKING`) and checks `ApprovalManager` (`security/approval_manager.py`, backed by `trusted_approvals` + hash-chained `approval_audit_log`).
     - If confirmation is required, `ToolCallingLayer.execute_action()` returns `ExecutionStatus.WAITING_FOR_CONFIRMATION` (`calling_layer.py:517-532`) after registering pending approval with child `task_id` (`calling_layer.py:615`).
     - **[GAP IDENTIFIED]** `ExecutionAgent.execute_step()` (`execution_agent.py:788-872`) checks only `is_unknown` and `raw_result.success`, collapsing `WAITING_FOR_CONFIRMATION` into `ExecutionOutcome.FAILED`.
     - **[GAP IDENTIFIED]** `calling_layer.py:677-680` catches exceptions during sensitive capability issuance, logs a warning, and proceeds with `cap=None` (mitigated on base `Tool` when `subclass_handles_capability=False` per `contracts/tool.py:124`, but unsafe fail-open design if a subclass inspects `cap`).
4. **Independent Verification & Parent Finalization**:
   - `DeterministicScheduler._handle_task_outcome()` invokes `_verify_assigned_step()` -> `VerifierAgent` (`execution/agents/verifier_agent.py`) -> `VerificationRegistry` (`execution/verification/registry.py`) for read-only post-condition checks (desktop/browser/whatsapp/spotify/filesystem).
   - Once all nodes finish, `_check_graph_completion()` invokes `Orchestrator._finalize_parent()` (`core/orchestrator.py`), which aggregates step verification outcomes using `OUTCOME_TO_TASK_STATE_MAP` (`contracts/agents/orchestration.py:56-63`) and atomically finalizes `CanonicalTaskState` (`VERIFYING` -> `COMPLETED` / `PARTIALLY_COMPLETED` / `FAILED` / `OUTCOME_UNKNOWN`).
   - `EventBus` emits `TASK_*` / `EXECUTOR_*` / `VERIFIER_*` / `ORCHESTRATOR_TASK_FINALIZED` events; `server/ws.py` `*` bridge persists events to `task_events` and pushes state with `task_summary` (`server/task_presentation.py`) to the React frontend (`useTaskActivity.ts` + `OperationalOrb.tsx`).

---

## 5. Continuous Voice & Audio Pipeline Path

**[PRODUCTION PATH VERIFIED]**

1. **Frontend Capture**: `AudioInputManager.ts` calls `navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } })`, converts frames via `AudioWorklet` (`16kHz`, mono, `80ms` = `1280` PCM16 samples), computes RMS/peak orb telemetry, packs `SAM1` 32-byte binary frames (`audioProtocol.ts`), and sends over WebSocket (`MAX_QUEUE_DEPTH = 50` frames).
2. **Backend Ingress**: `server/ws.py` decodes binary `SAM1` via `AudioIngressGateway` (`server/audio_ingress.py`) -> `AudioInputRuntime.feed_client_frame()` -> `ConversationSession.on_audio_frame()`.
3. **Wake / VAD / Turn Acquisition**:
   - `ConversationSession` (`services/voice/conversation_session.py`) coordinates states (`IDLE`, `ACTIVATING`, `ACTIVE_LISTENING`, `TRANSCRIBING`, `INPUT_READY`, `PROCESSING`, `SPEAKING`, `WAITING_FOR_USER`, `INTERRUPTING`).
   - Wake-word engine (`services/wakeword/engine.py` + `providers/wakeword/openwakeword_provider.py`: `OpenWakeWordDetector` + `SpeakerWakeVerifier`).
   - Turn segmentation uses `TurnManager` (`services/voice/voice_session_manager.py` with `silero-vad` `6.2.1` + RMS energy fallback, `800ms` min silence, `10s` max turn).
4. **STT & Gating**:
   - Complete utterance (`TURN_COMPLETE`) passes synchronously to active `STTProvider` (`providers/stt/openvino_whisper.py` or `providers/stt/faster_whisper.py`, `Whisper Large-v3` with hallucination regex + confidence filtering).
   - NOTE: `pipelines/voice/streaming_stt_session.py` implements an incremental `StreamingSTTEngine` prototype, where `PARTIAL_TRANSCRIPT` is informational only, not active in `ConversationSession`'s main complete-utterance path.
   - `ConversationSession._process_turn_async` (`L632`) acquires `self._lock` AFTER `provider.transcribe`, and holds `self._lock` across `IntentionalSpeechGate`, `Layer1IntentRouter`, and `UnifiedInputPipeline.submit("VOICE", ...)` (**Concurrency Bottleneck**: blocks `on_audio_frame` while LLM routing/planning runs).
5. **TTS Egress & Playback**:
   - `services/voice/speak.py:speak()` -> `TTSRuntime` (`pipelines/voice/tts_runtime.py`) -> Kokoro ONNX (`kokoro-onnx==0.4.7`, 24kHz, 15s max reject) -> streams `SAM2` binary chunks via `ws_manager.send_tts_audio_sync()` (or local `AudioRuntime` fallback). (Bypassed when `get_voice_engine() in ("GEMINI_LIVE", "CLOUD", "LIVE")`).
   - `frontend/src/services/audio/AudioPlaybackManager.ts` decodes `SAM2` frames and plays via Web Audio `AudioBufferSourceNode`, reporting `PLAYBACK_*` lifecycle back over WS.
6. **Barge-In / Interruption**:
   - During `SPEAKING`, `ConversationSession._check_tts_barge_in` triggers after `2`–`3` consecutive frames with `rms >= 0.020`.
   - `_handle_barge_in` (`conversation_session.py:596-608`) calls `interrupt_speech()` (sending `cancel_tts_audio_sync`) AND `get_executive_agent().cancel_active_goal(reason="Barge-in interrupt")`.

---

## 6. Competing / Bypass / Legacy Production Call Paths

**[SOURCE VERIFIED]**

| Call Site | What It Calls Today | Why It Bypasses Convergence |
| :--- | :--- | :--- |
| `server/router.py:651-668` (`POST /api/tasks/{task_id}/cancel`) | `get_task_scheduler().cancel_task(...)` | Bypasses `Orchestrator.cancel_task()` and `DeterministicScheduler`; ignores `INVOKING`/`OUTCOME_UNKNOWN` safety guard (`core/orchestrator.py:596-602`). |
| `server/ws.py:416-427` (`WS CANCEL_TASK`) | `get_task_scheduler().cancel_task(...)` | Same bypass on WebSocket desktop control plane. |
| `server/router.py:254-257` (`GET /api/system/telemetry`) | `get_task_scheduler().active_tasks` / `completed_tasks` | Reports legacy scheduler counts instead of `Orchestrator` / `DeterministicScheduler` / `TaskStateStore`. |
| `core/orchestrator.py:740-747` (`execute_task_graph`) | Falls back to `get_task_scheduler()`; calls `sched.schedule_graph(...)` | `DeterministicScheduler` implements `submit_graph`, not `schedule_graph` (`core/scheduler/scheduler.py:130`). |
| `core/orchestrator.py:787-792` (`get_agents_panel_state` -> `GET /api/agents`) | `get_task_scheduler()` | Agents UI panel queries legacy `TaskScheduler` worker pool when `self._scheduler is None`. |
| `server/router.py` (`/api/approvals/resolve`) & `server/ws.py` (`RESOLVE_APPROVAL`) | Resolves `ApprovalManager`, `ConfirmationManager`, `PendingInteractionManager` | Does NOT signal `Orchestrator` or `DeterministicScheduler.confirm_task(child_task_id)` to resume suspended graph steps. |
| `services/interrupt_router.py:39` | `threading.current_thread().name` + `get_executive_agent().cancel_active_goal()` | Missing `import threading` causes `NameError` swallowed by `except Exception` at line 42 before `interrupt_speech()` executes. |
| `core/unified_input_pipeline.py` (Branches 2, 3.5, 4) | Direct `TaskStateStore` writes, `ExecutiveAgent`, `ConversationTaskRouter`, `self._scheduler.create_task` | Reached on unmatched/injected `IntentDecision`; `self._scheduler` is `None`. |
| `execution/drivers/desktop/vision.py:104-112` & `services/action_executor.py:299-301` & `core/proactive_engine.py:104-105` | `get_executive_agent()` | Legacy coordinator queries instead of canonical `Orchestrator`/`TaskStateStore`. |
