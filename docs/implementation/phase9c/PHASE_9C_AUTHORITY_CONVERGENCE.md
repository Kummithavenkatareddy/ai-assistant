# SAM — Phase 9C Authority Convergence Report

## 1. Authoritative Production Ownership Inventory

- **Production Orchestration Authorities:** `1` (`core/orchestrator.py:Orchestrator`)
- **Active Production Scheduling Authorities:** `1` (`core/scheduler/scheduler.py:DeterministicScheduler`)
- **Authoritative Persistent Task State Stores:** `1` (`core/task_state_store.py:TaskStateStore`)
- **Authoritative Input Classifiers / Routers:** `1` (`core/unified_input_pipeline.py:UnifiedInputPipeline` -> `execution/agents/main_agent.py:MainAgent`)
- **Authoritative Step Execution Pathways:** `1` (`DeterministicScheduler` -> `PydanticAIExecutionAgent.execute_step` -> `AgentHarness.execute_assigned_step` -> `ToolCallingLayer` -> `BaseTool.execute` -> `VerifierAgent`)

---

## 2. Before-and-After Production Call-Path Matrix

| Production Consumer | Before Phase 9C | After Phase 9C | Status |
| :--- | :--- | :--- | :--- |
| `POST /api/tasks/{task_id}/cancel` (`server/router.py`) | `get_task_scheduler().cancel_task()` | `get_orchestrator().cancel_task_detailed()` | Converged |
| `WS CANCEL_TASK` (`server/ws.py`) | `get_task_scheduler().cancel_task()` | `get_orchestrator().cancel_task_detailed()` | Converged |
| `GET /api/system/telemetry` (`server/router.py`) | `get_task_scheduler().active_tasks` / `completed_tasks` | `get_task_state_store()` canonical queries | Converged |
| `GET /api/tasks/{task_id}` (`server/router.py`) | Fallback to `get_task_scheduler()._tasks` | Fallback to `get_orchestrator().get_scheduler().inspect_task()` | Converged |
| `Orchestrator.get_agents_panel_state()` -> `GET /api/agents` | `get_task_scheduler()` when `self._scheduler is None` | `self.get_scheduler()` + `get_task_store()` | Converged |
| `Orchestrator.execute_task_graph()` | `get_task_scheduler().schedule_graph()` | `submit_task()` / canonical parent admission + `DeterministicScheduler.submit_graph()` | Converged |
| `UnifiedInputPipeline` unmatched fallback | Disabled Branch 2 + Branches 3.5/4 (`ConversationTaskRouter`, `process_turn`, `self._scheduler.create_task`) | Removed legacy fallback; exhaustive allowlist failing closed (`INPUT_REJECTED`) | Converged |
| `DeterministicScheduler._execute_task_worker` (`else:` branch) | Legacy `tool_calling_layer.execute_call()` without `parent_task_id` | Mandatory identity check -> `PydanticAIExecutionAgent.execute_step`; missing identity fails closed | Converged |
| `ProactiveEngine.can_interrupt()` | `get_executive_agent().goal_status` / `.goals` | `get_task_state_store().get_nonterminal_canonical_tasks()` | Converged |
| `AssistantManager._input_consumer_loop` & `_process_text_pipeline_impl` | `ExecutiveAgent.set_goal` / `.resume_goal` / `.cancel_goal` | `UnifiedInputPipeline.submit()` + `TaskStateStore` + `Orchestrator` | Converged |
| `ConversationManager.process_message()` control handling | `ExecutiveAgent.cancel_goal` / `.cancel_active_goal` | `Orchestrator.cancel_task` + `TaskStateStore` + `ConfirmationManager` | Converged |
| `ActionExecutor` & `VisionAutomation` (`vision.py`) | `get_executive_agent()` fallback/state mutation | `TaskStateStore` lookup; removed `ExecutiveAgent` mutation | Converged |
| `ConversationSession._handle_barge_in()` | `interrupt_speech()` + `ExecutiveAgent.cancel_active_goal()` | `interrupt_speech()` + conversational `invalidate_generation()` only | Converged |
| `InterruptRouter.handle_interrupt()` | Missing `import threading` (`NameError`) + `ExecutiveAgent.cancel_active_goal()` | `import threading` fixed + speech halt + optional explicit `Orchestrator.cancel_task()` | Converged |

---

## 3. Remaining Legacy References & Justification

| Location | Reference Kind | Status / Justification |
| :--- | :--- | :--- |
| `core/task_scheduler.py` | Legacy module definition | Retained as inactive compatibility module for legacy tests; never instantiated by FastAPI startup, REST, WS, telemetry, or `UnifiedInputPipeline`. |
| `core/executive_agent.py` | Legacy module definition | Retained for legacy scripts/tests without deletion; no active production caller invokes `ExecutiveAgent` execution. |
| `core/harness/harness.py` (`SamHarness`) | Deprecated compatibility facade | Retained cleanly marked deprecated; not invoked by canonical `Orchestrator.submit_task` or `UnifiedInputPipeline`. |
| `core/orchestrator.py:Orchestrator.process_turn` | Legacy routing method | Retained only for historical scripts/tests; removed from `UnifiedInputPipeline`. |
| `core/confirmation_manager.py:resolve_confirmation` | Legacy test compatibility helper | Used only in `tests/hardening/test_oct13_defect_regressions.py`; production `/api/approvals/resolve` and `WS RESOLVE_APPROVAL` do not invoke it (approval resumption owned by Phase 9D `GAP-02`). |
| `core/capability_registry.py` | Declarative metadata strings | `executor_delegate="TaskScheduler"` string labels deferred to Phase 13 capability registry unification (`GAP-13`). |

---

## 4. Updated System Architecture Diagrams

### 4.1 Canonical Input and Intent Dispatch

```mermaid
flowchart TD
    Ingress["REST /api/commands | WS SUBMIT_COMMAND | Voice ConversationSession | V2Adapter"] --> Sanitize["UnifiedInputPipeline.submit() - Strip Untrusted Metadata"]
    Sanitize --> MainAgent["MainAgent.classify_sync()"]
    MainAgent --> Validate{Valid IntentDecisionContract?}
    Validate -- No --> Reject["INPUT_REJECTED (Fail Closed)"]
    Validate -- CHAT --> Gateway["providers.llm.gateway.generate_chat() -> Speak / EventBus"]
    Validate -- ACTIONABLE_TASK --> OrchSubmit["Orchestrator.submit_task()"]
    Validate -- TASK_CONTROL --> OrchCancel["Orchestrator.cancel_task_detailed()"]
    Validate -- TASK_MODIFICATION --> OrchModify["Orchestrator.modify_task()"]
    Validate -- CLARIFICATION_REQUIRED --> Clarify["Prompt User (Zero Task Admission)"]
    Validate -- IGNORE --> Drop["INPUT_ACCEPTED (IGNORED)"]
```

### 4.2 Canonical Task Admission

```mermaid
flowchart LR
    Req["OrchestrationRequest"] --> Store["TaskStateStore.create_canonical_task_once (QUEUED)"]
    Store --> Evt["persist REQUEST_ACCEPTED"]
    Evt --> Plan["Planner -> PlanValidator -> save_task_plan (vN)"]
    Plan --> Bind["Bind parent_task_id, plan_id, plan_version, step_id, correlation_id"]
    Bind --> Running["Transition -> RUNNING"]
    Running --> Submit["DeterministicScheduler.submit_graph(on_complete=_finalize_parent)"]
```

### 4.3 Unified Production Execution Chain

```mermaid
flowchart LR
    Sched["DeterministicScheduler._execute_task_worker"] --> Claim["TaskStateStore.claim_dispatch()"]
    Claim --> IdCheck{Canonical Identity Valid?}
    IdCheck -- Missing --> Reject["Fail Closed: MISSING_CANONICAL_IDENTITY"]
    IdCheck -- Valid --> ExecAgent["PydanticAIExecutionAgent.execute_step()"]
    ExecAgent --> Harness["AgentHarness.execute_assigned_step()"]
    Harness --> Calling["ToolCallingLayer -> Security / Approval / Capability Reservation"]
    Calling --> Tool["BaseTool.execute()"]
    Tool --> Verify["VerifierAgent.verify() (Read-Only Probe)"]
    Verify --> Final["Orchestrator._finalize_parent()"]
```

### 4.4 REST / WebSocket Cancellation Flow

```mermaid
flowchart TD
    Client["REST POST /api/tasks/{id}/cancel OR WS CANCEL_TASK"] --> Orch["Orchestrator.cancel_task_detailed()"]
    Orch --> Guard{INVOKING or OUTCOME_UNKNOWN?}
    Guard -- Yes --> Preserve["Preserve Uncertainty -> Emit TASK_CANCELLATION_REQUESTED"]
    Guard -- No --> Term{Already Terminal?}
    Term -- Yes --> RespTerm["Return Idempotent CANCELLED or Reject Terminal"]
    Term -- No --> Sched["DeterministicScheduler.cancel_parent_task()"]
    Sched --> InFlight{Cooperative Worker Still In-Flight?}
    InFlight -- Yes --> Pending["Return CANCELLATION_PENDING"]
    InFlight -- No --> FinalCancel["TaskStateStore -> CANCELLED + TASK_CANCELLED"]
```

### 4.5 Cancellation Token Ownership

```mermaid
flowchart TB
    Root["core.cancellation.token.CancellationToken (Unified)"]
    GraphCTS["Graph CancellationTokenSource"] --> Step1["Step 1 Child Token"]
    GraphCTS --> Step2["Step 2 Child Token"]
    SpeechCTS["Session Generation / Speech Token"] --> Gen1["Turn LLM Token"]
    SpeechCTS -. Zero Parent Edge .-> GraphCTS
```

### 4.6 Speech Interruption vs Task Cancellation

```mermaid
flowchart LR
    BargeIn["Voice Barge-In / InterruptRouter (no task target)"] --> StopTTS["interrupt_speech() + TTS_AUDIO_CANCEL"]
    BargeIn --> InvalGen["session.invalidate_generation()"]
    BargeIn -. Isolated .-> BgTask["Background Canonical Tasks Continue Running"]
    ExplicitCtrl["Explicit TASK_CONTROL / REST / WS Cancel"] --> OrchCancel["Orchestrator.cancel_task_detailed()"]
```

### 4.7 Canonical Telemetry and Frontend State

```mermaid
flowchart LR
    Store["TaskStateStore (SQLite canonical_tasks)"] --> TelAPI["GET /api/system/telemetry"]
    Store --> TasksAPI["GET /api/tasks & /api/tasks/{id}"]
    Store --> AgentsAPI["GET /api/agents"]
    Sched["DeterministicScheduler"] --> AgentsAPI
    EventBus["EventBus -> WS Task Events"] --> UI["React Desktop UI (useTaskActivity / OperationalOrb)"]
```

### 4.8 Remaining Legacy Compatibility Boundaries

```mermaid
flowchart TD
    ActiveProd["Production FastAPI / WS / Voice / Orchestrator"] --> Canon["DeterministicScheduler + TaskStateStore + AgentHarness"]
    LegacyTests["Pre-Phase-9 Legacy Tests / Scripts Only"] -. Isolated .-> LegacyMods["core/task_scheduler.py | core/executive_agent.py | SamHarness | Orchestrator.process_turn"]
```
