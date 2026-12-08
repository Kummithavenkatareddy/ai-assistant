# SAM — Phase 9R-A Production Call Path Atlas
## Audit Date: 2026-11-25

> [!NOTE] All paths are STATIC_ANALYSIS_VERIFIED unless labeled otherwise. Line references are approximate from files read during audit.

---

## 1. Text Conversation (Simple Chat)

**Entry**: User types in React frontend → REST POST `/command` or WebSocket `TEXT_INPUT`

```
Frontend (React/TypeScript)
  → websocketService.ts: send({ type: "TEXT_INPUT", text: "..." })
  → server/ws.py: WebSocketConnectionManager.handle_client_message()
  → core/unified_input_pipeline.py: get_unified_pipeline().submit(source="TEXT", text=...)
  → Orchestrator.process_turn() [or MainAgent route via UnifiedInputPipeline]
  → MainAgent.classify_intent() [PydanticAI structured output]
  → IntentDecisionContract { intent_type: CHAT }
  → core/conversation_manager.py: ConversationManager.respond()
  → providers/llm/pydantic_ai_adapter.py: SamGatewayModel → LLM API
  → Response text
  → emit_event("SAM_RESPONSE", { text: response })
  → EventBus → ws.py → WebSocket → Frontend
```

**Status**: PRODUCTION_PATH_VERIFIED (static analysis)
**Thread boundary**: UI thread → Uvicorn async → ThreadPoolExecutor worker

---

## 2. Voice Conversation (Wake Word → Speech → Response)

**Entry**: User says "Hey Sam" → mic captures audio

```
AudioInputRuntime (backend) or AudioInputManager.ts (frontend)
  → VAD: ConversationSession / services/audio/audio_input_runtime.py
  → WakeWordService.wait_for_wake_word() [OpenWakeWord model]
  → WakeWordConfirmed ["hey sam"]
  → SpeechService.listen() [Faster-Whisper STT]
  → Transcribed text
  → UnifiedInputPipeline.submit(source="VOICE", text=...)
  → [same as text conversation path above]
  → TTS: TTSRuntime / KokoroTTS → audio bytes
  → AudioPlaybackManager.ts (frontend) or services/audio/audio_runtime.py
```

**Status**: PRODUCTION_PATH_VERIFIED (static analysis + AssistantManager._run_loop())

---

## 3. Simple Actionable Task (e.g., "Open Spotify")

```
UnifiedInputPipeline.submit()
  → Orchestrator.process_turn()
  → MainAgent.classify_intent()
  → IntentDecisionContract { intent_type: OPEN_APP, target_app: "spotify" }
  → Orchestrator.submit_task(goal="Open Spotify")
  → TaskStateStore.create_canonical_task_once() [QUEUED]
  → Orchestrator._plan_and_schedule()
  → TaskStateStore.transition(PLANNING)
  → PlannerAgent.plan() [PydanticAI → TaskGraph]
  → TaskGraph { tasks: [{ tool_name: "open_app", args: { app: "spotify" } }] }
  → TaskStateStore.save_task_plan()
  → TaskStateStore.transition(RUNNING)
  → DeterministicScheduler.submit_graph()
  → ResourceManager.acquire_lock(["desktop_input"])
  → ExecutionAgent._execute_step()
  → ToolCallingLayer.call_tool("open_app", args)
  → PermissionManager.evaluate() [SAFE_WRITE → no approval needed]
  → execution/adapters/desktop.py: OpenAppTool._do_execute()
  → execution/drivers/desktop/app_actions.py: launch_application()
  → Windows: subprocess / win32api
  → ActionResult { success: True }
  → VerifierAgent.verify() [window visible check]
  → TaskStateStore.transition(COMPLETED)
  → emit_event("ORCHESTRATOR_TASK_FINALIZED")
  → TTS: "Spotify has been opened."
```

**Status**: PRODUCTION_PATH_VERIFIED (static analysis)

---

## 4. Complex Multi-Step Task (e.g., "Play Weightless by Marconi Union on Spotify")

```
[Same as simple task to PlannerAgent]
  → PlannerAgent.plan() → TaskGraph {
      tasks: [
        { task_id: "step1", tool_name: "open_app", deps: [] },
        { task_id: "step2", tool_name: "spotify_search", deps: ["step1"] },
        { task_id: "step3", tool_name: "spotify_play", deps: ["step2"] }
      ]
    }
  → DeterministicScheduler: dispatch step1 (open Spotify)
  → step1 completes → unlock step2 dependency
  → DeterministicScheduler: dispatch step2 (search for song)
  → execution/drivers/spotify/driver.py: SpotifyDriver.search()
  → step2 completes → unlock step3 dependency
  → DeterministicScheduler: dispatch step3 (play song)
  → execution/drivers/spotify/driver.py: SpotifyDriver.play()
  → VerifierAgent: verify Spotify is playing the right song
  → All steps COMPLETED
  → Orchestrator._finalize_parent() → FinalTaskResult(COMPLETED)
  → TaskStateStore.transition(COMPLETED)
  → emit_event + TTS response
```

**Status**: STATIC_ANALYSIS_VERIFIED

---

## 5. Task Requiring Human Approval

```
[Task reaches ToolCallingLayer]
  → PermissionManager.evaluate(tool, args)
  → RiskLevel: CONFIRMATION_REQUIRED
  → ApprovalManager.create_approval_request(task_id, action_hash, expires_in=300)
  → TaskStateStore.transition(WAITING_FOR_USER)
  → emit_event("APPROVAL_REQUIRED", { approval_id, action_summary, expires_at })
  → WebSocket → Frontend: ApprovalCard.tsx displayed

  [User clicks Approve in frontend]
  → REST POST /approvals/{approval_id}/resolve { decision: "APPROVED" }
  → server/router.py: resolve_approval()
  → ApprovalManager.resolve_approval(approval_id, "APPROVED")
  → Orchestrator._resume_parked_parent_with_approval()
  → DeterministicScheduler: re-submit step with approval context
  → ExecutionAgent: BaseTool.execute() with valid ExecutionCapability
  → ApprovalManager.claim_approval() [atomic UPDATE WHERE status='APPROVED']
  → Tool executes
  → ApprovalManager.finalize() → CONSUMED
  → TaskStateStore.transition(RUNNING → VERIFYING → COMPLETED)
```

**Status**: STATIC_ANALYSIS_VERIFIED | TEST_VERIFIED (tests/security/)

---

## 6. Startup Crash Recovery

```
Tauri restart → Python backend starts
  → server/app.py:lifespan()
  → ApprovalManager.startup_crash_recovery_sweep()
    → Revoke all PENDING approvals from previous process instance
    → expire_overdue_approvals()
  → Orchestrator.recover_durable_queue()
    → For each non-terminal canonical task:
      → Load durable admission event (REQUEST_ACCEPTED)
      → Load latest plan
      → Classify: OUTCOME_UNKNOWN / PLAN_RESUMED / PLANNING_RESUMED / REVIEW_REQUIRED
      → Reconstruct TaskGraph from persisted plan
      → Re-submit to DeterministicScheduler with completed steps pre-filled
```

**Status**: STATIC_ANALYSIS_VERIFIED | TEST_VERIFIED (tests/runtime/test_server_fresh_startup.py)

---

## 7. Task Cancellation

```
User says "cancel" or "stop"
  → AssistantManager._consumer_loop()
  → InterruptRouter.is_interrupt("cancel") → TRUE
  → InterruptRouter.handle_interrupt()
  → Orchestrator.cancel_task(task_id, reason="User cancelled")
  → TaskStateStore.transition(CANCELLED)
  → CancellationToken.cancel()
  → DeterministicScheduler: worker observes token.is_cancelled()
  → Running tool adapter: check_cancellation() raises CancellationError
  → TaskStateStore: step CANCELLED
  → emit_event("TASK_CANCELLED")
```

**Status**: STATIC_ANALYSIS_VERIFIED

---

## 8. Browser Automation Task

```
User: "Search for flights from Mumbai to Delhi on abhibus"
  → MainAgent → TASK_ACTIONABLE { domain: "browser" }
  → PlannerAgent → TaskGraph {
      tasks: [
        { tool_name: "browser_open_url", args: { url: "abhibus.com" } },
        { tool_name: "browser_fill_form", args: { from: "Mumbai", to: "Delhi" } },
        { tool_name: "browser_search_results", args: {} }
      ]
    }
  → ApprovalManager: browser tasks may require approval
  → ExecutionAgent → ToolCallingLayer → execution/adapters/browser.py
  → capabilities/browser/capability.py: BrowserCapability
  → execution/drivers/browser/automation_manager.py
  → execution/drivers/browser/chrome/ [Chrome CDP via playwright]
  → DOM observation → decision engine
  → capabilities/browser/decision_engine.py: next action
  → Loop: observe → decide → act → verify
  → VerifierAgent: browser_verification.py
  → Result extracted
```

**Status**: STATIC_ANALYSIS_VERIFIED

---

## 9. WhatsApp Message Execution

```
User: "Send a WhatsApp message to Rahul saying I'll be late"
  → MainAgent → { intent_type: SEND_WHATSAPP }
  → Orchestrator.submit_task()
  → PlannerAgent → TaskGraph {
      tasks: [
        { tool_name: "whatsapp_open" },
        { tool_name: "whatsapp_find_contact", args: { name: "Rahul" } },
        { tool_name: "whatsapp_send_message", args: { message: "I'll be late" } }
      ]
    }
  → whatsapp_send_message: PermissionLevel = CONFIRMATION_REQUIRED
  → ApprovalManager creates approval → user approves
  → execution/adapters/whatsapp.py: WhatsAppSendMessageTool._do_execute()
  → execution/drivers/whatsapp/driver.py: WhatsAppDriver
  → execution/drivers/desktop/whatsapp.py: desktop automation
  → Windows automation to interact with WhatsApp Web / Desktop
  → VerifierAgent: message_sent verification
```

**Status**: STATIC_ANALYSIS_VERIFIED | TEST_VERIFIED (tests/hardening/test_whatsapp_confirmation_resumption.py)

---

## 10. Frontend State Synchronization

```
Backend emits event:
  → core/events.py: emit_event("SAM_RESPONSE", { text: "..." })
  → core/event_bus.py: EventBus.publish("SAM_RESPONSE", data)
  → server/ws.py: WebSocketConnectionManager._on_event_bus_event()
  → asyncio: ws_manager._send_to_all(json_message)
  → WebSocket → Frontend

Frontend receives:
  → websocketService.ts: onmessage handler
  → hooks/useWebSocket.ts: event dispatcher
  → App.tsx: setEvents([...events, payload])
  → React re-render: MessageList, ActivityTimeline, ApprovalCard, etc.
```

**Status**: PRODUCTION_PATH_VERIFIED

---

## 11. REST Approval Resolution

```
Frontend: POST /approvals/{approval_id}/resolve
  → server/router.py: resolve_approval_endpoint()
  → verify_token() [auth check]
  → ApprovalManager.resolve_approval(approval_id, decision="APPROVED")
  → DB UPDATE: trusted_approvals SET status='APPROVED'
  → Orchestrator._resume_parked_parent_with_approval()
  → Task resumes execution
  → 200 OK response
```

**Status**: STATIC_ANALYSIS_VERIFIED | TEST_VERIFIED (tests/security/test_human_in_the_loop_approvals.py)

---

## 12. Mermaid: Full Production Request Flow

```mermaid
sequenceDiagram
    participant User
    participant FE as React Frontend
    participant WS as WebSocket Server
    participant UIP as UnifiedInputPipeline
    participant MA as MainAgent
    participant Orch as Orchestrator
    participant Plan as PlannerAgent
    participant Sched as DeterministicScheduler
    participant Exec as ExecutionAgent
    participant Tool as ToolCallingLayer
    participant APM as ApprovalManager
    participant Verif as VerifierAgent
    participant DB as TaskStateStore

    User->>FE: Text/Voice input
    FE->>WS: WebSocket message
    WS->>UIP: submit(text, source)
    UIP->>MA: classify_intent()
    MA-->>Orch: IntentDecisionContract [TASK]
    Orch->>DB: create_canonical_task(QUEUED)
    Orch->>Plan: plan_task_graph(goal)
    Plan-->>Orch: TaskGraph
    Orch->>DB: save_task_plan()
    Orch->>DB: transition(RUNNING)
    Orch->>Sched: submit_graph(graph)
    
    loop For each step (topological order)
        Sched->>Exec: execute_step(task)
        Exec->>Tool: call_tool(name, args)
        
        alt Approval Required
            Tool->>APM: create_approval_request()
            APM-->>FE: emit APPROVAL_REQUIRED
            FE-->>APM: REST resolve(APPROVED)
            APM->>Tool: capability issued
        end
        
        Tool->>Tool: BaseTool._do_execute()
        Tool-->>Exec: ActionResult
        Exec->>Verif: verify(task, result)
        Verif-->>Sched: VerificationResult
        Sched->>DB: persist step outcome
    end
    
    Sched-->>Orch: GraphExecutionResult (on_complete callback)
    Orch->>DB: transition(COMPLETED)
    Orch->>FE: emit_event ORCHESTRATOR_TASK_FINALIZED
```

---

## 13. Known Unverified / Legacy Paths

| Path | Status | Notes |
|---|---|---|
| `core/executive_agent.py` execution path | UNKNOWN | Imported by `services/action_executor.py` — unclear if production reachable |
| `core/task_scheduler.py` execution path | UNKNOWN | Used by `core/harness/harness.py` — legacy; unclear production reachability |
| `workflows/whatsapp/langgraph_workflow.py` | UNKNOWN | References LangGraph — may be superseded |
| `core/workflow_engine.py` | UNKNOWN | Unclear relationship to active orchestrator |
| `core/proactive_engine.py` | OPTIONAL_PRODUCTION | Only active when ProactiveEngine.start() is called |
| Barge-in interruption path | KNOWN_PARTIAL | 7 historical test failures remain |
