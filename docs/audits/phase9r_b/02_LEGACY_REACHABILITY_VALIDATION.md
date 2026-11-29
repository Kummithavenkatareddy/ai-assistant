# Phase 9R-B — Legacy Reachability & Runtime Call-Path Validation (`02_LEGACY_REACHABILITY_VALIDATION.md`)

**Date:** 2026-11-25  
**Method:** Static AST Import & Call-Graph Inspection + Isolated 15-Scenario Dynamic Execution Probe (`dynamic_reachability_probe.py`, fresh `%TEMP%` SQLite WAL DB, mocked LLM/TTS/drivers, zero modifications to production source).

---

## 1. Static vs Dynamic Authoritative Production Pipeline

```text
User Input (REST POST /api/commands | Voice Transcript)
  └─> UnifiedInputPipeline.submit()                [orchestration/input_pipeline.py]
        └─> MainAgent.classify_sync()              [agents/main_agent.py]
              ├─ CHAT ──────────────────────────> providers/llm/gateway + memory
              ├─ TASK_CONTROL (APPROVE/REJECT) ─> Orchestrator.resolve_approval() -> ApprovalManager
              ├─ TASK_CONTROL (CANCEL) ─────────> Orchestrator.cancel_task_detailed()
              ├─ CLARIFICATION_REQUIRED ────────> PendingInteraction / user prompt
              └─ ACTIONABLE_TASK ───────────────> Orchestrator.submit_task()
                    ├─ TaskStateStore.create_canonical_task_once()
                    ├─ Planner / PlannerAgent.plan_sync()
                    └─ DeterministicScheduler.submit_graph()
                          └─> PydanticAIExecutionAgent.execute_step()
                                └─> AgentHarness.execute_assigned_step()
                                      └─> ToolCallingLayer.execute()
                                            ├─ Safe tools ─> BaseTool.execute()
                                            └─ Dangerous without approval ─> ApprovalManager.create_pending_approval()
                                                                             -> WAITING_FOR_USER
                                            └─ Approved ─> claim_approval_for_attempt() + ExecutionCapability -> BaseTool.execute()
                                └─> VerifierAgent.verify() (read-only) -> TaskStateStore COMPLETED/FAILED
```

**FastAPI Lifespan Startup (`server/app.py:lifespan`):**  
Wires `TaskStateStore`, `ApprovalManager`, `ws_manager` (`EventBus`), and executes `Orchestrator.recover_durable_queue()` on boot. Neither `main.py` nor `server/app.py` imports `Coordinator`, `V2IntegrationRuntime`, `ExecutiveAgent`, `TaskScheduler`, `SamHarness`, `ActionExecutor`, `MultiLevelDecisionRouter`, `core/llm_router.py`, `WorkflowEngine`, or `LangGraphWhatsAppWorkflow`.

---

## 2. Dynamic Reachability Probe Results (15 Scenarios)

An isolated probe script exercised real `create_app()`, `UnifiedInputPipeline`, `Orchestrator`, `DeterministicScheduler`, `PydanticAIExecutionAgent`, `AgentHarness`, `ToolCallingLayer`, `ApprovalManager`, `TaskStateStore`, `EventBus`, and `ws_manager` across all 15 required scenarios:

| Scenario | Trigger Mechanism | Outcome Observed |
|---|---|---|
| 1. General text conversation | `POST /api/commands` (`"hello there"`) | Classified `CHAT` -> fast-path LLM response (`INPUT_ACCEPTED COMPLETED`) |
| 2. Voice transcript submission | `pipeline.submit(source="VOICE", text="how are you")` | Classified `CHAT` -> completed |
| 3. Simple harmless task | `POST /api/commands` (`"open notepad simple"`) | Canonical task -> `desktop.open_app` -> verified `COMPLETED` |
| 4. Multi-step task | `POST /api/commands` (`"run multi step spotify"`) | 2-step dependent DAG (`s1 -> s2`) -> `desktop` + `spotify` -> `COMPLETED` |
| 5. Browser task (fake adapter) | `POST /api/commands` (`"browser search flights"`) | `browser.search` -> `VerifierAgent` -> `COMPLETED` |
| 6. Terminal task (fake adapter) | `POST /api/commands` (`"terminal git status"`) | `terminal.execute` -> `VerifierAgent` -> `COMPLETED` |
| 7. Spotify task (fake adapter) | `POST /api/commands` (`"spotify ambient"`) | `spotify.play` -> `VerifierAgent` -> `COMPLETED` |
| 8 & 14. Clarification + follow-up | `"ambiguous request"` then `"open notepad after clarification"` | First returned clarification; follow-up executed cleanly |
| 9. Explicit cancellation | Slow `terminal.execute` then `"cancel task"` | Task located in session & cancelled cleanly |
| 10 & 11. Approval creation + REST approve | `"whatsapp message Rahul hello"` -> `POST /api/approvals/resolve` | Suspended in `WAITING_FOR_USER` -> `APPROVED` -> resumed -> `fake_driver:whatsapp` executed -> `COMPLETED` |
| 12. WebSocket approval resolution | `"whatsapp message Priya hi"` -> WS `RESOLVE_APPROVAL` | Real WS frame received `INITIAL_STATE` & resumed execution -> `COMPLETED` |
| 13. Conversational approval resolution | `"whatsapp message Kiran hey"` -> voice `"yes approve"` | Classified `TASK_CONTROL (APPROVE_PENDING)` -> resolved & executed -> `COMPLETED` |
| 15. Startup recovery | App lifespan boot + persisted interrupted `RUNNING` task (`task_probe_restart_1`) | `recover_durable_queue()` parked `RUNNING -> OUTCOME_UNKNOWN` (`recovered_count=1`, `REVIEW_REQUIRED`) |

### Exact Observed Method Invocation Counts (`task-540`, exit code 0)

| Component / Method | Role Classification | Probe Invocation Count | Static Prod Importers (Non-Test) | Verification Verdict |
|---|---|---:|---:|---|
| `UnifiedInputPipeline.submit` | CANONICAL_ACTIVE | **15** | 11 | Authoritative ingress |
| `MainAgent.classify_sync` | CANONICAL_ACTIVE | **15** | 2 | Authoritative classifier |
| `Orchestrator.submit_task` | CANONICAL_ACTIVE | **9** | (via `UnifiedInputPipeline`) | Authoritative task intake |
| `TaskStateStore.create_canonical_task_once` | CANONICAL_ACTIVE | **10** | (via `Orchestrator`) | Authoritative task DB |
| `TaskStateStore.transition_canonical_task` | CANONICAL_ACTIVE | **97** | (via `Orchestrator`/`Scheduler`) | Authoritative FSM |
| `DeterministicScheduler.submit_graph` | CANONICAL_ACTIVE | **9** | (via `Orchestrator`) | Authoritative DAG executor |
| `PlannerAgent.plan_sync` | CANONICAL_ACTIVE | **7** | 3 | Authoritative planner (`Planner` fast-paths trivial `open notepad`) |
| `AgentHarness.execute_assigned_step` | CANONICAL_ACTIVE | **(called on all steps)** | `execution_agent.py:735` | **ACTIVE PRODUCTION** (do not delete!) |
| `VerifierAgent.verify` | CANONICAL_ACTIVE | **10** | 3 | Authoritative verifier |
| `ApprovalManager.create_pending_approval` | CANONICAL_ACTIVE | **3** | 13 | Authoritative HITL gate |
| `Orchestrator.resolve_approval` | CANONICAL_ACTIVE | **3** | `server/router.py`, `ws.py`, `uip` | Authoritative approval resolver |
| `ApprovalManager.record_human_decision` | CANONICAL_ACTIVE | **3** | (via `Orchestrator`) | Authoritative durable decision |
| `DeterministicScheduler.confirm_task` | CANONICAL_ACTIVE | **3** | (via `Orchestrator`) | Authoritative graph wake-up |
| `Orchestrator.recover_durable_queue` | CANONICAL_ACTIVE | **2** | `server/app.py:lifespan` | Authoritative startup recovery |
| `Orchestrator.process_turn` | DEAD_METHOD_ON_CANONICAL | **0** | **0** (grep verified) | **DEAD CODE** (~1,130L strip target) |
| `ExecutiveAgent` (`get_executive_agent` / `set_goal` / `cancel_active_goal`) | LEGACY_UNREACHABLE | **0** | 2 (`confirmation_manager.py:572` dead helper, `task_scheduler.py`) | **SAFE TO DELETE** (after helper/test migration) |
| `TaskScheduler` (`get_task_scheduler` / `create_task`) | LEGACY_UNREACHABLE | **0** | 2 (`agent_pool.py`, `harness.py`) | **SAFE TO DELETE** (after `agent_pool` split) |
| `SamHarness` (`core/harness/harness.py`) | LEGACY_UNREACHABLE | **0** | `conversation_manager.py:1198` (`format_app_display_name` only) | **SAFE TO DELETE** (extract formatter first) |
| `ActionExecutor` (`services/action_executor.py`) | LEGACY_UNREACHABLE | **0** | `assistant_manager.py:9, 25, 797` (dead `execute_last_intent`) | **SAFE TO DELETE** (clean `AssistantManager`) |
| `Coordinator` (`core/coordinator/coordinator.py`) | DORMANT_V2_ALTERNATIVE | **0** | 1 (`core/integration/runtime.py`) | **RETIRE** (migrate `FAST_ACTION_PATTERNS` + tests) |
| `V2IntegrationRuntime` / `V2ProductionAdapter` | TEST_HARNESS_ONLY | **0** | **0** from `main.py` / `server/` | Relocate to `tests/integration_harness/` or retire |
| `MultiLevelDecisionRouter` | LEGACY_UNREACHABLE | **0** | 2 (`conversation_task_router.py`, `task_scheduler.py`) | **DECOUPLE & DELETE** |
| `core/llm_router.py` (`route_intent`) | LEGACY_UNREACHABLE | **0** | 3 (`workflow_engine.py`, `gemini_client.py:146`, `assistant_manager.py`) | Migrate `gemini_client.py:146` -> **DELETE** |
| `ConversationTaskRouter` | LEGACY_DORMANT_IN_PROD | **0** | `core/orchestrator.py` (dead `process_turn`) | Clarify role vs `interaction/` in `9R-C2` |
| `workflow_engine.py` / `workflow_planner.py` / `workflow_context.py` | LEGACY_UNREACHABLE | **0** | **0** | **SAFE TO DELETE** |
| `workflows/whatsapp/langgraph_workflow.py` | LEGACY_UNREACHABLE | **0** | `core/orchestrator.py:1943` (dead `create_workflow`) | **SAFE TO DELETE** after dead method strip |

---

## 3. External & Hidden Runtime Coupling Audit

1. **External Package Usage Verified by Static Scan:**
   - `google.generativeai`: **0 imports** across repository (`gemini_client.py` calls `providers/llm/gateway.py`, which uses `google.genai` or REST). Candidate `requirements.txt` cleanup after test check.
   - `langgraph`: Imported **only** in `workflows/whatsapp/langgraph_workflow.py` (dead) and mentioned inside dead `core/orchestrator.py:1943`. **0 runtime usage.** Candidate removal from runtime deps once `langgraph_workflow.py` is deleted.
   - `pyttsx3`: Imported in `providers/tts/kokoro_tts.py` as Windows SAPI fallback — **ACTIVE OPTIONAL DEPENDENCY (keep)**.
   - `watchdog`: **0 package imports** (all matches in repo are internal method/variable names such as `processing_watchdog`). Safe to remove from `requirements.txt`.
2. **Hidden Cross-Layer Side-Effects Revealed by Probe:**
   - First probe run (`task-446`) caught `security/permission_manager.py:197-202` importing `execution.drivers.whatsapp.driver.WhatsAppAutomation` and calling `resolve_recipient()` **during `_evaluate_risk()`**, launching/focusing the user's real WhatsApp Desktop window UIA BEFORE any approval record existed!
   - Initial probe startup also logged `[Memory] DB ready: c:\...\database\memory.db` despite `SAM_DATABASE_PATH` pointing to `%TEMP%`, proving `memory/memory_manager.py` and `memory/storage/sqlite_store.py` bypass `SAM_DATABASE_PATH`. Both issues are elevated to `9R-C0`/`9R-C3` mandatory fixes.
