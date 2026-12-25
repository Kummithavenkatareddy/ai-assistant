# 06 — Task Execution Workflow & State Machines

---

## 1. End-to-End Task Execution Trace (Verified Call Chain)

1. **User Input:** Text entered in `PromptInput.tsx` / `App.tsx`, spoken via `AudioInputManager.ts` (`SAM1` binary WS frames → `AudioIngressGateway` → `AudioInputRuntime` → `ConversationSession`), or submitted via REST `POST /api/commands`.
2. **Frontend Request:** `App.tsx:676` sends WS `SUBMIT_COMMAND` (or `api.ts:117` `POST /api/commands`, currently unused in UI).
3. **Backend Handler & Ingress:**
   - WS handler `WebSocketConnectionManager.handle_client_message` (`server/ws.py:719-771`) spawns an async task offloading blocking `pipeline.submit()` via `asyncio.to_thread` and replies `COMMAND_ACCEPTED`.
   - `UnifiedInputPipeline.submit()` (`interaction/input_pipeline.py:207`) strips untrusted control metadata (`_UNTRUSTED_CONTROL_METADATA_KEYS`), runs `MainAgent.classify()`, checks pending interactions/confirmations, and dispatches actionable tasks to `Orchestrator.submit_task()`.
4. **Durable Admission & Task Initialization:**
   - `Orchestrator.submit_task(req)` (`orchestration/orchestrator.py:218-276`): checks `SafetyController.authorize_dispatch()` (L242), records stage timing (`OutcomeEvaluationService.record_task_stage`), creates `CanonicalTaskState(status="QUEUED")` in `TaskStateStore.create_canonical_task_once()` (L263), persists `REQUEST_ACCEPTED` (L274).
5. **Planning & Identity Binding:**
   - `Orchestrator._plan_and_schedule()` (`:278-446`): transitions parent `QUEUED → PLANNING` (L293), calls `plan_task_graph()` (L334) which instantiates `PlanValidator` and `Planner` per call (L878-882).
   - `Planner.plan()` (`orchestration/planning/planner.py:224`): attempts `_try_heuristic_plan` (L257), else calls `PydanticAIPlannerAgent.plan_sync()` (L277) → `BoundedAgentCallRunner.run_coro_sync()` → `self.agent.run()` → `PlanProposalContract.validate_dag()` + tool registry grounding → `PlanValidator.validate()` (`TaskGraph`, max 50 tasks).
   - Post-plan cancellation/emergency-stop check (L337-363).
   - `bind_graph_step_identities()` (L371-379) assigns child IDs `"{parent_task_id}:v{plan_version}:{task_id}"` and binds `parent_task_id`, `plan_id`, `plan_version`, `step_id`, `correlation_id`.
   - Persists plan via `store.save_task_plan()` (L388), transitions parent `PLANNING → RUNNING` (L390).
6. **Scheduling & Approval Parking:**
   - `Orchestrator._schedule_parent()` (`:448-555`) registers `finish(graph_result, active_graph)` callback and calls `DeterministicScheduler.submit_graph()` (`scheduler.py:310-406`).
   - `_evaluate_and_dispatch()` (L881-994): checks confirmation gating (if required, creates pending durable approval via `ApprovalManager`, parks step `WAITING_FOR_CONFIRMATION`, syncs parent `WAITING_FOR_USER`), checks `is_plan_eligible()`, cancellation, and `SafetyController.authorize_dispatch()`, transitions step to `READY`, and submits `_execute_task_worker` to `sam-worker` (`ThreadPoolExecutor(max_workers=4)`) with copied `contextvars`.
7. **Step Execution & Tool Enforcement:**
   - `_execute_task_worker(task)` (`scheduler.py:996-1626`): claims `WorkerStatus` slot, acquires `task.required_resources` in `LockMode.EXCLUSIVE`, transitions `EXECUTING`, arms `threading.Timer` timeout, records durable `store.claim_dispatch()` (L1184).
   - Inside retry loop: acquires `SafetyController` `ExecutionLease` & `authorize_dispatch` (L1278, L1296), calls `execution_agent.prepare_execution()` (L1334), checks identity/plan freshness, calls `execution_agent.execute_step()` (L1404).
   - `PydanticAIExecutionAgent.execute_step()` (`agents/execution_agent.py:568-1122`): validates request & caller security, optionally selects tool via bounded PydanticAI call, instantiates `AgentHarness(tool_calling_layer).execute_assigned_step()` (L868-870).
   - `AgentHarness.execute_assigned_step()` (`execution/harness.py:349-405`): validates identity/security/deadline/safety, calls `request.to_tool_call_request()` (re-rejects forged keys), persists `STEP_INVOKING`, calls `calling_layer.execute_call()` (L405).
   - `ToolCallingLayer.execute_action()` (`execution/tools/calling_layer.py:389-1450`): enforces caller security, read-only `VerifierAgent` isolation (L607-624), schema validation, dynamic risk & HITL approval (`PermissionManager` + `ApprovalManager`), shadow-mode dry run (L816-839), `with resource_manager.hold(...)` (L843-872, adding `fs_path:<normcase>` and `["desktop_focus", "desktop_input"]` as required), plan-fence double-check, two-sided approval claim → `CapabilitySigner.sign_capability()` → `store.record_invoking_boundary()`, final safety gate, **`BaseTool.execute()` → `_do_execute()`**, and `store.finalize_execution_and_approval()` in `finally`.
   - Worker persists `EXECUTION_REPORT` (L1441) and evaluates via `execution_agent.evaluate_result()` (L1465).
8. **Verification & Reconciliation:**
   - `_handle_task_outcome()` (`scheduler.py:1628-1848`): for `OUTCOME_UNKNOWN` or successful steps needing verification (`bool(task.parent_task_id) or explicit_verification or not is_read_only`), invokes `_verify_assigned_step()` (L1850-1884) → **`VerifierAgent.verify()`** (`agents/verifier_agent.py:401-618`).
   - `VerifierAgent` validates provenance, collects read-only observations via `VerificationRegistry`, runs `_reconcile_outcome_unknown` or `_run_deterministic_verification` (and optional LLM fallback — currently broken under PydanticAI `2.66.0`), persists `VERIFICATION_REPORT`.
   - Only `verified and verification_status == "VERIFIED"` transitions step to `TaskStatus.COMPLETED` (+ `_persist_verified_artifact`); `FAILED`/`INCONCLUSIVE` transitions `FAILED` and propagates downstream failure.
9. **Failure Handling / Retry / Auto-Replanning:**
   - **Step retry:** exponential backoff `backoff_s * (2 ** (attempt - 1))` up to `task.retry_policy["max_retries"]` (default `0`). Halts immediately on `WAITING_FOR_CONFIRMATION`, `OUTCOME_UNKNOWN`, `retryable=False`, emergency stop, or 39 explicit non-retryable error types (`scheduler.py:1511-1551`).
   - **Corrective replan:** `Orchestrator._should_auto_replan()` (`:560-613`) triggers a daemon thread `sam-replan-{task_id}` only when `auto_replan=True`, runtime not stale, `attempt < max_replans` (clamped `0..2`, default `1`), no pending modification, parent not in terminal/paused/waiting/unknown states, zero steps in `OUTCOME_UNKNOWN`/`WAITING_FOR_CONFIRMATION`, `recovery_eligible is not False`, and error lacks `"security violation"` / `"approval rejected"`.
10. **State Persistence & Finalization:**
    - When graph completes, `OutcomeEvaluationService.finalize_parent()` (`outcome_evaluator.py:62-316`) checks runtime staleness, `modification_pending`, and plan supersession; aggregates artifacts; transitions parent `RUNNING → VERIFYING → canonical_task_state`; persists `PARENT_FINALIZED`; emits `ORCHESTRATOR_TASK_FINALIZED` and `USER_EVENT` (`SAM_RESPONSE`).
11. **Progress Updates & Final Response:**
    - `EventBus.publish()` fans out non-blockingly (`sam-evbus`, 2 workers) to `WebSocketConnectionManager._on_event_bus_event()` (`server/ws.py:456-598`), which redacts fields, attaches `task_snapshot`, deduplicates `event_id` (`deque(maxlen=256)`), and pushes JSON frames to connected clients. Frontend updates `useTaskActivity` + `ActivityTimeline` + `OperationalOrb` + `MessageList`.

---

## 2. Exact State Machines & Transition Guards

SAM maintains **three separate task state enums** (plus `SafetyState`, `ConversationSessionState`, and `VoiceSessionState`):

### 2.1 Persistent Canonical Parent State — `TaskStateEnum` (`contracts/task_state.py:22-146`)

- **15 states:** `CREATED`, `QUEUED`, `PLANNING`, `RUNNING`, `WAITING_FOR_USER`, `WAITING_FOR_RESOURCE`, `PAUSED`, `RECOVERING`, `VERIFYING`, `COMPLETED`, `FAILED`, `CANCELLED`, `EXPIRED`, `PARTIALLY_COMPLETED`, `OUTCOME_UNKNOWN`.
- **Terminal (`TERMINAL_TASK_STATES`, L53-59):** `COMPLETED`, `FAILED`, `CANCELLED`, `EXPIRED`, `PARTIALLY_COMPLETED`. (`OUTCOME_UNKNOWN` is **non-terminal** and can only transition to `VERIFYING` or `WAITING_FOR_USER`.)
- **Selected transitions (`VALID_TASK_TRANSITIONS`, L62-146):**
  - `CREATED` → `{QUEUED, PLANNING, RUNNING, WAITING_FOR_USER, WAITING_FOR_RESOURCE, CANCELLED, FAILED}`
  - `QUEUED` → `{PLANNING, RUNNING, WAITING_FOR_USER, WAITING_FOR_RESOURCE, CANCELLED, FAILED}`
  - `PLANNING` → `{RUNNING, WAITING_FOR_USER, WAITING_FOR_RESOURCE, PAUSED, RECOVERING, CANCELLED, FAILED}`
  - `RUNNING` → `{PLANNING, WAITING_FOR_USER, WAITING_FOR_RESOURCE, PAUSED, RECOVERING, VERIFYING, COMPLETED, FAILED, CANCELLED, PARTIALLY_COMPLETED, OUTCOME_UNKNOWN}`
  - `WAITING_FOR_USER` → `{RUNNING, PLANNING, QUEUED, PAUSED, RECOVERING, CANCELLED, FAILED, EXPIRED, PARTIALLY_COMPLETED, OUTCOME_UNKNOWN}`
  - `VERIFYING` → `{COMPLETED, RUNNING, RECOVERING, FAILED, CANCELLED, PARTIALLY_COMPLETED, OUTCOME_UNKNOWN, WAITING_FOR_USER}`
  - `OUTCOME_UNKNOWN` → `{VERIFYING, WAITING_FOR_USER}`
- **Inconsistency:** `is_valid_task_transition(s, s)` allows non-terminal self-loops (L160-161), whereas `CanonicalTaskState.can_transition_to(s)` returns `False` (L333-339).

### 2.2 Executable Scheduler Step State — `TaskStatus` (`orchestration/task_graph/states.py:29-175`)

- **18 states:** `RECEIVED`, `CLASSIFIED`, `PLANNING`, `READY`, `WAITING_FOR_DEPENDENCY`, `WAITING_FOR_RESOURCE`, `WAITING_FOR_CONFIRMATION`, `EXECUTING`, `VERIFYING`, `COMPLETED`, `PARTIALLY_COMPLETED`, `OUTCOME_UNKNOWN`, `FAILED`, `CANCELLED`, `SKIPPED`, `AMBIGUOUS`, `TIMEOUT`, `REJECTED`.
- **Terminal (`is_terminal`):** `COMPLETED`, `PARTIALLY_COMPLETED`, `FAILED`, `CANCELLED`, `SKIPPED`, `REJECTED`, `TIMEOUT`.
- **Settled (`is_settled`):** terminal ∪ `{OUTCOME_UNKNOWN}`.
- **Active (`is_active`):** `PLANNING`, `EXECUTING`, `VERIFYING`.
- **Guard:** `Task.transition_to()` raises `InvalidStateTransitionError` on illegal transition unless `force=True`.

### 2.3 Phase C Contract State (Partial) — `contracts.task_graph.TaskStatus` (`:48-209`)

- Different 18-state set (`CREATED`, `BLOCKED`, `QUEUED`, `ASSIGNED`, `REASONING`, `READY_TO_EXECUTE`, `WAITING_FOR_USER`, `RECOVERING`, etc.). Used only by `TaskNode`/`TaskGraphEngine`/`TaskResultAggregator`.

### 2.4 Safety & Voice State Machines

- **`SafetyState` (`contracts/safety.py:44-51`):** `NORMAL`, `TAKEOVER_PAUSED`, `QUIESCING`, `EMERGENCY_STOP_LATCHED`, `HOOK_UNAVAILABLE_SUSPENDED`.
- **`ConversationSessionState` (`interaction/voice/session.py:61-74`):** `IDLE`, `ACTIVATING`, `ACTIVE_LISTENING`, `TRANSCRIBING`, `INPUT_READY`, `PROCESSING`, `SPEAKING`, `WAITING_FOR_USER`, `INTERRUPTING`, `MUTED`, `ERROR`, `STOPPED`.
- **`VoiceSessionState` (`interaction/voice/turn_manager.py:30-39`):** `IDLE`, `WAITING_FOR_WAKE`, `WAKE_CONFIRMED`, `LISTENING`, `TRANSCRIBING`, `TURN_COMPLETE`, `CANCELLED`, `ERROR`.

---

## 3. Cancellation, Modification, Concurrency & Foreground Control

- **Cancellation guards:** `TaskCancellationCoordinator.cancel_task_detailed()` (`:107-129, 216-234`) refuses cancelling when parent is `OUTCOME_UNKNOWN` or any attempt is `INVOKING`/`OUTCOME_UNKNOWN`. Waits up to `0.25s` for cooperative unwind. `DeterministicScheduler.cancel_parent_task()` preserves `COMPLETED` and `OUTCOME_UNKNOWN` steps.
- **Mid-execution modification & fencing:** `PlanModificationCoordinator.modify_task_detailed()` executes atomic CAS `store.admit_modification_and_fence_tx()`, calls `scheduler.fence_parent_plan()`, revokes old approvals, awaits settlement (`MAX_SETTLEMENT_WORKERS=2`, `MAX_PENDING_SETTLEMENTS=8`, `MAX_SETTLEMENT_WAIT_SECONDS=30.0`), reconciles verified steps, validates replacement via `PlanValidator.validate_replacement()`, and activates `v_next` under the partial unique index `WHERE is_active = 1`.
- **Concurrency pools:**
  - `BoundedAgentCallRunner`: `max_workers=4`, `max_in_flight=8` (`sam-agent-call`), interactive slot reservation (`2`).
  - `DeterministicScheduler`: `max_workers=4` (`sam-worker`).
  - `PlanModificationCoordinator`: `max_workers=2` (`sam-mod-settle`).
  - `EventBus`: `max_workers=2` (`sam-evbus`).
  - `SamGatewayModel._BoundedDaemonExecutor`: `max_workers=8`, `max_queue=32`.
  - `EpisodicMemoryManager`: `max_workers=1` (`episodic_bg`).
- **API vs. GUI Operations & Exclusive Foreground Control:**
  - Non-GUI / API tools (e.g., `weather`, `spotify` Web API, `filesystem` read) lock only their declared resources (or `fs_path:<normcase>` for filesystem ops).
  - GUI / desktop / native-input tools (`requires_desktop_focus` truthy) additionally acquire **`["desktop_focus", "desktop_input"]`** exclusively via `DesktopFocusManager` / `ResourceManager` using **alphabetically sorted lock acquisition** to prevent deadlocks (`execution/resources/resource_manager.py:92`), rollback on failure (`:123-129`), and reentrant `(owner_id, thread_id)` exclusive locks.
  - `SafetyController` execution leases enforce single-owner foreground GUI exclusivity, deferred quiescence (`QUIESCING` until `in_flight == 0`), and `TAKEOVER_PAUSED` on human/foreign input activity (jitter filter: `18px`, `0.25s`, `3` samples).
