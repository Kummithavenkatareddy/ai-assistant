# 02 — Exact Class, Interface & Model Inventory

This inventory documents **28 architecturally significant backend classes/interfaces** (plus key contract models, domain components, and frontend TypeScript structures) verified directly from source files. Line numbers are 1-indexed. Procedural modules are explicitly labeled rather than fabricated into classes.

**Status legend:** `ACTIVE` | `PARTIAL` | `LEGACY` | `TEST-ONLY` | `UNCERTAIN`  
**Visibility convention:** Python public (no prefix), protected (`_name`), private/mangled (`__name`).

---

## 1. Composition Root & Application Shell

### 1.1 `AppRuntime`
- **Qualified name:** `bootstrap.composition.AppRuntime`
- **Source:** `bootstrap/composition.py:42-124`
- **Bases / Interfaces:** `object`
- **Usage status:** `ACTIVE`
- **Purpose:** Sole authoritative composition container owning or referencing every core runtime subsystem. Supports isolated multi-runtime construction (`isolated=True`) and ordered shutdown.
- **Instance attributes** (`__init__`, L45-104):
  - Required keyword-only: `runtime_id: str`, `config: ConfigManager`, `task_store: TaskStateStore`, `capability_signer: CapabilitySigner`, `approval_manager: ApprovalManager`, `tool_registry: ToolRegistry`, `tool_calling_layer: ToolCallingLayer`, `main_agent: Any`, `planner_agent: Any`, `execution_agent: Any`, `verifier_agent: Any`, `scheduler: DeterministicScheduler`, `orchestrator: Orchestrator`, `pipeline: UnifiedInputPipeline`
  - Optional: `session_manager: Optional[SessionManager] = None`, `context_manager: Optional[ContextManager] = None`, `context_assembler: Optional[ContextAssembler] = None`, `runtime_state: Optional[RuntimeState] = None`, `telemetry: Optional[TelemetryCollector] = None`, `isolated: bool = False`, `agent_runner: Optional[Any] = None`, `event_bus: Optional[EventBus] = None`, `perception_service: Optional[PerceptionService] = None`, `safety_controller: Optional[SafetyController] = None`, `input_arbiter: Optional[WindowsInputArbiter] = None`, `runtime_generation: int`
  - Protected: `_started: bool = False`, `_shutdown: bool = False`, `_state_lock: threading.RLock`
- **Properties:** `is_started -> bool` (L106-109), `is_shutdown -> bool` (L111-114)
- **Methods (sync):** `mark_started() -> None` (L116-119), `mark_shutdown() -> None` (L121-124)
- **Lifecycle:** Built by factory `build_runtime()`; global singleton `_runtime` managed via `get_runtime()` / `set_runtime()` / `reset_runtime()` (unless `isolated=True`). Tracked in `_ACTIVE_RUNTIMES: weakref.WeakSet[AppRuntime]`.
- **Procedural companion modules:** `bootstrap/capabilities.py` (concrete wiring of domain tools, capabilities, and verifiers) and `bootstrap/lifecycle.py` (async `startup()`, sync `shutdown()`).

### 1.2 `AssistantManager`
- **Qualified name:** `services.assistant_manager.AssistantManager`
- **Source:** `services/assistant_manager.py:19-1019` (singleton `get_assistant_manager()` at L1025-1032)
- **Bases / Interfaces:** `object`
- **Usage status:** `ACTIVE` (voice/session shell; **contains duplicate `def stop(self)` bug**)
- **Purpose:** Boots voice, wake-word, audio runtime, `ConversationSession`, desktop context monitoring, and proactive suggestions; delegates user commands to `UnifiedInputPipeline`. Does **not** build `AppRuntime`.
- **Instance attributes** (L22-66): `config: ConfigManager`, `wake_word: WakeWordService`, `speech: SpeechService`, `lifecycle: LifecycleManager`, `supervisor`, `_running: bool`, `conversation_mode: bool`, `conversation_start_time`, `last_interaction_time`, `start_time`, `last_greeting_time`, `_greeting_delivered`, `_greeting_lock`, `active_suggestion`, `proactive_engine: ProactiveEngine`, `project_tracker: ProjectTracker`, `consumer_thread`, plus audio/reasoning/execution/tts state strings.
- **Key methods:** `start()` (L207-413), `stop()` (L415-471 **shadowed by** L981-1019), `release_initial_greeting(...)`.
- **Dependencies:** `get_unified_pipeline()`, `get_event_bus()` (subscribes `"*"` at L64-65), `memory.episodic_memory` (registers `project_tracker` resolver at L49-55), `services.audio.audio_input_runtime`, `interaction.voice.session.ConversationSession`.

---

## 2. Canonical Agents & Bounded Concurrency (`agents/`)

### 2.1 `BoundedAgentCallRunner`
- **Qualified name:** `agents._concurrency.BoundedAgentCallRunner`
- **Source:** `agents/_concurrency.py:38-256`
- **Bases / Interfaces:** `object`
- **Usage status:** `ACTIVE`
- **Purpose:** Shared bounded thread pool preventing unbounded per-call executors across agents; supports interactive slot reservation, cooperative cancellation wakeup, and late-result discard.
- **Instance attributes** (`__init__`, L41-66): `_lock: RLock`, `_semaphore: BoundedSemaphore(max_in_flight=8)`, `_background_limit`, `_background_semaphore: BoundedSemaphore`, `_executor: ThreadPoolExecutor(max_workers=4, thread_name_prefix="sam-agent-call")`, `_active_in_flight: int`, `_background_in_flight: int`, `_interactive_in_flight: int`, `_stale_timed_out_count: int`, `_late_discarded_count: int`, `_shutdown: bool`.
- **Properties:** `active_in_flight`, `stale_timed_out_count`, `late_discarded_count`, `is_shutdown`.
- **Methods:** `run_sync(fn, *, timeout_s=30.0, cancellation_token=None, operation_name="agent_call", priority=None) -> T` (L86-214), `run_coro_sync(coro_factory, *, timeout_s=30.0, cancellation_token=None, operation_name="agent_coro", priority=None) -> Any` (L216-247), `shutdown(wait=False, cancel_futures=True) -> None` (L249-255).
- **Lifecycle:** Process singleton (`get_agent_call_runner()`, L263) or runtime-owned when `isolated=True` (`bootstrap/composition.py:338`).

### 2.2 `MainAgent` (alias `PydanticAIMainAgent`)
- **Qualified name:** `agents.main_agent.MainAgent`
- **Source:** `agents/main_agent.py:364-2843` (alias L2869; singleton `get_main_agent()` L2850)
- **Bases / Interfaces:** `object` (no formal ABC)
- **Usage status:** `ACTIVE`
- **Purpose:** Intent triage agent classifying user utterances into `IntentDecisionContract` (`CHAT`, `ACTIONABLE_TASK`, `TASK_CONTROL`, `TASK_MODIFICATION`, `CLARIFICATION_REQUIRED`, `MEMORY_OPERATION`, `IGNORE`). Uses deterministic rules, optional local semantic routing, and PydanticAI LLM classification.
- **Class attributes:** `agent_id: str = "MainAgent"` (L373).
- **Instance attributes** (L375-422): `model` (`SamGatewayModel(RoutingRole.INTENT_ROUTING)` default), `_explicit_task_store`, `_explicit_approval_manager`, `min_confidence: float = 0.65`, `max_retries: int = 2`, `_call_runner: BoundedAgentCallRunner`, `_local_routing_runtime`, `_local_routing_confidence: float = 0.75`, `agent: pydantic_ai.Agent[MainAgentContext, IntentDecisionContract]`.
- **Properties:** `task_store` (L2463-2468).
- **Methods:** `async classify(context, cancellation_token=None, timeout=None) -> IntentDecisionContract` (L2744-2819), `classify_sync(...) -> IntentDecisionContract` (L2821-2842), `_classify_deterministic` (L427), `_classify_memory_operation` (L1271), `_classify_with_local_semantic` (L1861), `_classify_with_model` (L2143), `_validate_decision` (L2230), `_classify_pending_approval_reply` (L2470).
- **Companion dataclass:** `MainAgentContext` (`agents/main_agent.py:57-116`).

### 2.3 `PydanticAIPlannerAgent` (alias `PlannerAgent`)
- **Qualified name:** `agents.planner_agent.PydanticAIPlannerAgent`
- **Source:** `agents/planner_agent.py:130-387` (alias L391; singleton `get_planner_agent()` L396)
- **Bases / Interfaces:** `object` (does **not** inherit `contracts.agents.planner.IPlanner` or `orchestration.planning.interfaces.IPlanner`)
- **Usage status:** `ACTIVE`
- **Purpose:** Converts goal + tool/capability catalogues into validated `PlanProposalContract` DAGs grounded against `ToolRegistry`.
- **Class attributes:** `agent_id: str = "PlannerAgent"` (L136).
- **Instance attributes** (L138-159): `model` (`SamGatewayModel(RoutingRole.TASK_PLANNING)` default), `tool_registry`, `max_retries: int = 2`, `_call_runner: BoundedAgentCallRunner`, `agent: pydantic_ai.Agent[PlannerContext, PlanProposalContract]`.
- **Methods:** `build_tool_catalogue(goal=None) -> List[Dict[str, Any]]` (L207-255), `expand_tool_catalogue()` (L257-259), `@staticmethod build_capability_catalogue()` (L261-276), `async plan(context, cancellation_token=None, timeout=None) -> PlanProposalContract` (L278-362), `plan_sync(context, cancellation_token=None, timeout=None) -> PlanProposalContract` (L364-386).
- **Companion dataclass:** `PlannerContext` (`agents/planner_agent.py:38-91`).

### 2.4 `PydanticAIExecutionAgent` (subclass `ExecutionAgent`)
- **Qualified name:** `agents.execution_agent.PydanticAIExecutionAgent` (`ExecutionAgent` empty subclass L1258-1260)
- **Source:** `agents/execution_agent.py:143-1254` (singleton `get_execution_agent()` L1266)
- **Bases / Interfaces:** `contracts.agents.executor.IExecutionAgent(ABC)`
- **Usage status:** `ACTIVE`
- **Purpose:** Validates `StepExecutionRequest`, optionally selects a tool via bounded PydanticAI call, validates tool arguments, and delegates single-step execution to `AgentHarness.execute_assigned_step`.
- **Instance attributes** (L149-179): `agent_id: str = "ExecutionAgent"`, `registry`, `calling_layer` (via properties), `model_manager`, `event_sink`, `mock_inference`, `model`, `_call_runner`.
- **Methods:** `validate_execution_request(...)` (L233-331), `select_and_prepare_tool(...)` (L337-402), `_select_tool_via_model(...)` (L404-500), `validate_tool_arguments(tool, arguments)` (L502-562), `execute_step(request, context=None, cancellation_token=None, calling_layer=None, current_task_id=None, known_plan_versions=None) -> StepExecutionReport` (L568-1122), `prepare_execution(task, context=None, cancellation_token=None) -> Dict[str, Any]` (L1128-1171), `prepare_execution_request(...) -> StepExecutionRequest` (L1173-1210), `evaluate_result(task, raw_result, context=None) -> ActionResult` (L1212-1239), `evaluate_execution_report(...) -> StepExecutionReport` (L1241-1254).
- **Companion models:** `ExecutorContext` (`@dataclass`, L67-93), `ToolSelectionProposal(BaseModel)` (L96-123).

### 2.5 `VerifierAgent`
- **Qualified name:** `agents.verifier_agent.VerifierAgent`
- **Source:** `agents/verifier_agent.py:89-1252` (singleton `get_verifier_agent()` L1258)
- **Bases / Interfaces:** `contracts.agents.verifier.IVerifier(ABC)`
- **Usage status:** `ACTIVE` (**LLM fallback path `_evaluate_with_llm` contains a runtime API mismatch bug**)
- **Purpose:** Read-only post-execution outcome verifier and `OUTCOME_UNKNOWN` reconciler; queries domain verifiers via `VerificationRegistry`, evaluates evidence sufficiency, and persists `VERIFICATION_REPORT`.
- **Instance attributes** (L101-112): `agent_id: str = "VerifierAgent"`, `registry: VerificationRegistry`, `model`, `event_sink`, `_probe_cache: Dict[str, Any]`.
- **Methods:** `validate_verification_request(request)` (L161-265), `evaluate_evidence_sufficiency(request, observations) -> Tuple[bool, str]` (L271-311), `collect_observations(request) -> List[ObservationRecord]` (L317-395), `verify(request, cancellation_token=None) -> VerificationReport` (L401-618), `_reconcile_outcome_unknown(...)` (L624-769), `_run_deterministic_verification(...)` (L775-879), `_evaluate_with_llm(...)` (L885-1007), `verify_multi_step_plan(...)` (L1013-1091), `verify_task(task, result, context=None, cancellation_token=None) -> ActionResult` (L1097-1198), `assess_recovery(task, failed_result, context=None) -> Dict[str, Any]` (L1200-1252).
- **Companion model:** `LLMVerificationAssessment(BaseModel)` (L64-82).

---

## 3. Orchestration, Lifecycle, Planning & Scheduling (`orchestration/`)

### 3.1 `Orchestrator`
- **Qualified name:** `orchestration.orchestrator.Orchestrator`
- **Source:** `orchestration/orchestrator.py:55-1267` (singleton `get_orchestrator()` L1274)
- **Bases / Interfaces:** `object`
- **Usage status:** `ACTIVE`
- **Purpose:** Slim central coordinator for durable task admission, planning, step-identity binding, scheduler submission, corrective replanning, and delegation to 6 composed lifecycle coordinators.
- **Instance attributes** (L70-123):
  - Aggregated references: `_scheduler`, `_harness` *(stored, never read)*, `_pending_manager`, `_task_store`, `_planner_agent`, `_execution_agent`, `_verifier_agent`, `_approval_manager`
  - Control/state: `_recovery_lock: RLock`, `_shutdown: bool`, `runtime_generation: Optional[int]`, `_runtime_active_check: Optional[Callable[[], bool]]`
  - Composed 1:1 coordinators: `_outcome_evaluator: OutcomeEvaluationService`, `_approval_resumption: ApprovalResumptionCoordinator`, `_cancellation_coordinator: TaskCancellationCoordinator`, `_context_controller: TaskContextController`, `_modification_coordinator: PlanModificationCoordinator`, `_recovery_service: DurableQueueRecoveryService`
- **Key methods:** `submit_task(req)` (L218-276), `_plan_and_schedule` (L278-446), `_schedule_parent` (L448-555), `_finalize_parent` (L557-558), `_should_auto_replan` (L560-613), `_build_corrective_replan` (L615-751), `reconcile_outcome_unknown` (L753-863), `plan_task_graph` (L865-895), `execute_task_graph` (L897-980), `recover_durable_queue` (L986-991), `resolve_approval`, `cancel_task_detailed`, `modify_task_detailed`, `replan_task`, `continue_task`, `get_agents_panel_state`, `evaluate_action_result`, `bind_runtime_generation`, `is_runtime_stale`, `shutdown`.

### 3.2 `Orchestrator` Lifecycle Coordinators (`orchestration/lifecycle/` & `recovery/`)

| Class | Qualified Name & Source | Status | Key Fields & Methods |
|---|---|---|---|
| `ApprovalResumptionCoordinator` | `orchestration.lifecycle.approval_resumption.ApprovalResumptionCoordinator` (`:60-537`) | `ACTIVE` | `resume_parked_parent_with_approval(parent_task_id, approval_rec) -> bool` (L75), `resolve_approval(*, decision, approval_id, confirmation_id, user_id, session_id, parent_task_id, plan_id, plan_version, approved_arguments, approval_method, reason) -> Dict[str, Any]` (L158). Companion helper fn `rehydrate_step_from_reports` (L20-57). |
| `TaskCancellationCoordinator` | `orchestration.lifecycle.cancellation_coordinator.TaskCancellationCoordinator` (`:15-344`) | `ACTIVE` | `cancel_task_detailed(task_id, reason, session_id=None) -> Dict[str, Any]` (L33-299). Note: `modify_task` (L301) / `replan_task` (L323) instantiate fresh `PlanModificationCoordinator` instances instead of reusing `Orchestrator._modification_coordinator`. |
| `TaskContextController` | `orchestration.lifecycle.context_controller.TaskContextController` (`:18-271`) | `ACTIVE` | Active `TaskContext`, workflow continuation, command signal classification (`RuleEngine` + `Layer1IntentRouter`). |
| `PlanModificationCoordinator` | `orchestration.lifecycle.modification_coordinator.PlanModificationCoordinator` (`:84-1999`) | `ACTIVE` | Class attrs `MAX_SETTLEMENT_WORKERS=2`, `MAX_PENDING_SETTLEMENTS=8`, `MAX_SETTLEMENT_WAIT_SECONDS=30.0`. Holds `_settlement_executor: ThreadPoolExecutor(2)`, `_settlement_slots: BoundedSemaphore(8)`, `_active_settlements`, `_shutdown_event`. Implements `modify_task_detailed(...)` (L181). |
| `OutcomeEvaluationService` | `orchestration.lifecycle.outcome_evaluator.OutcomeEvaluationService` (`:21-517`) | `ACTIVE` | Holds `_retry_lock`, `_retryable_task`, `_timings_lock`, `_task_timings` (cap 256), `_shutdown`. Methods: `finalize_parent(req, graph, graph_result) -> FinalTaskResult` (L62-316), `record_task_stage`, `evaluate_action_result` (default `max_retries=2`). |
| `DurableQueueRecoveryService` | `orchestration.recovery.durable_recovery.DurableQueueRecoveryService` (`:20-377`) | `ACTIVE` | Holds `_lock: RLock`. Method: `recover() -> Dict[str, Any]`. Companion helper fn: `inspect_parked_historical_tasks` (L380-439). |

### 3.3 `DeterministicScheduler`
- **Qualified name:** `orchestration.scheduling.scheduler.DeterministicScheduler`
- **Source:** `orchestration/scheduling/scheduler.py:42-2261`
- **Bases / Interfaces:** `orchestration.scheduling.interfaces.IScheduler(ABC)` (9 abstract methods)
- **Usage status:** `ACTIVE` (sole authoritative scheduler)
- **Purpose:** Executes `TaskGraph` DAGs deterministically on a bounded thread pool, enforcing dependency order, exclusive resource locks, durable dispatch claims, approval parking, plan fencing, retries with exponential backoff, safety leases, and `VerifierAgent` verification.
- **Instance attributes** (L92-131): `tool_calling_layer`, `resource_manager`, `execution_agent`, `verifier_agent`, `_task_store`, `event_sink`, `_lock: RLock`, `_executor: ThreadPoolExecutor(max_workers=4, thread_name_prefix="sam-worker")`, `_graphs: Dict[str, TaskGraph]`, `_tasks: Dict[str, Task]`, `_graph_to_tasks`, `_task_to_graph`, `_graph_cancellations`, `_task_cancellations`, `_graph_events`, `_graph_results`, `_active_futures`, `_in_flight_tasks`, `_worker_statuses: Dict[str, WorkerStatus]`, `_completion_callbacks`, `_fenced_parents`, `_fenced_graph_ids`, `_terminal_graph_order: OrderedDict(16)`, `_retired_graph_results: OrderedDict(64)`, `_retired_graph_ids: OrderedDict(1024)`, `_settlement_waiters`.
- **Key methods:** `fence_parent_plan` (L183-253), `submit_graph` (L310-406), `cancel_task` (L678-714), `cancel_parent_task` (L716-773), `_evaluate_and_dispatch` (L881-994), `_execute_task_worker` (L996-1626), `_handle_task_outcome` (L1628-1848), `_verify_assigned_step` (L1850-1884), `inspect_task`, `confirm_task`, `shutdown`.

### 3.4 `Planner`, `PlanValidator`, `Task`, `TaskGraph`
- **`Planner`** (`orchestration.planning.planner.Planner`, `:166-948`) | Implements `orchestration.planning.interfaces.IPlanner(ABC)` | Status: `ACTIVE` | Lifecycle: per-call inside `Orchestrator.plan_task_graph` | Attrs: `model_manager`, `tool_registry`, `validator`, `planner_agent`. Tries `_try_heuristic_plan` (L257) then `planner_agent.plan_sync(context)` (L277).
- **`PlanValidator`** (`orchestration.planning.validator.PlanValidator`, `:34-434`) | Class attr `MAX_PLAN_TASKS = 50` | Status: `ACTIVE` | Methods: `validate(plan) -> TaskGraph` (L45-269), `validate_replacement(...) -> TaskGraph` (L295-434).
- **`Task`** (`orchestration.task_graph.task.Task`, `:18-185`, `@dataclass`) | Status: `ACTIVE` | Executable scheduler step. Method `transition_to(new_status, reason=None, force=False)` (L103-141) raises `InvalidStateTransitionError` and best-effort syncs `TaskStateStore.get_instance()`.
- **`TaskGraph`** (`orchestration.task_graph.task_graph.TaskGraph`, `:20-275`) | Status: `ACTIVE` | Holds `_tasks: Dict[str, Task]`.
- **`DeterministicTaskGraphBuilder`** (alias `TaskGraphPlanner`, `orchestration.planning.graph_builder.py:201-1350`) | Implements `contracts.agents.planner.IPlanner` | Status: `PARTIAL/LEGACY` (note: module-level functions `contract_to_task_graph` L13 and `bind_graph_step_identities` L84 **are `ACTIVE`**!).
- **`TaskGraphEngine`** (`orchestration/task_graph/engine.py:39-401`) & **`TaskResultAggregator`** (`orchestration/aggregator.py:27-245`) & **`Goal`** (`orchestration/goal.py:73-282`) | Status: `PARTIAL/LEGACY`.

---

## 4. Execution Infrastructure (`execution/`)

### 4.1 `AgentHarness`
- **Qualified name:** `execution.harness.AgentHarness`
- **Source:** `execution/harness.py:309-1338`
- **Bases / Interfaces:** `object`
- **Usage status:** `ACTIVE` (`execute_assigned_step`); `run_loop`/`_run_loop_impl` (L407-917) = `PARTIAL/ALTERNATE`
- **Class attributes:** `DEFAULT_MAX_RECOVERIES = 3` (L325).
- **Lifecycle:** Instantiated per step in `PydanticAIExecutionAgent.execute_step` (`agents/execution_agent.py:868`).
- **Key methods:** `execute_assigned_step(assigned, task_ctx, calling_layer, cancellation_token)` (L349-405) — validates identity, caller security, cancellation, deadline, `SafetyController.authorize_dispatch`, persists `STEP_INVOKING`, invokes `calling_layer.execute_call(...)`.

### 4.2 `ToolCallingLayer`
- **Qualified name:** `execution.tools.calling_layer.ToolCallingLayer`
- **Source:** `execution/tools/calling_layer.py:130-1904` (singleton `get_tool_calling_layer()` L1910)
- **Bases / Interfaces:** `object`
- **Usage status:** `ACTIVE`
- **Purpose:** Sole enforcement boundary for tool dispatch: caller security, read-only `VerifierAgent` isolation, schema validation, dynamic risk & HITL approval gating, resource locking, plan fencing, capability signing/verification, shadow-mode dry-run, and optional tool-level verification.
- **Instance attributes** (L153-160+): `registry: ToolRegistry`, `permission_manager: PermissionManager`, `resource_manager: ResourceManager`, `desktop_focus_manager: DesktopFocusManager`, `is_shadow_mode: bool`, `_approval_manager`, `_capability_signer`, `_task_store`, `_cache_lock: RLock`, `_idempotency_cache`, `_request_cache`, `_inflight_lock: RLock`, `_in_flight_parent_counts: Dict[str, int]`.
- **Key methods:** `execute_call(call, context=None)` (L216-328), `execute_action(...)` (L389-1450).

### 4.3 `BaseTool` & `ToolContract`
- **`ToolContract`** (alias `BaseToolContract`): `contracts.tool.ToolContract` (`contracts/tool.py:21-185`, `ABC`). Abstract `execute(...) -> ActionResult`; default `verify(...)` fails closed (`VerificationStatus.UNAVAILABLE`, `verified=False`).
- **`BaseTool`**: `execution.tools.base.BaseTool(ToolContract)` (`execution/tools/base.py:73-300`). Uses `__init_subclass__` (L81-91) to forbid overriding both `execute` and `_do_execute` and transparently rename any subclass `execute` override to `_do_execute` so security checks (forged-flag rejection, availability, single-use `ExecutionCapability` check/consume, `SafetyController`) cannot be bypassed.
- **`ToolRegistry`**: `execution.tools.registry.ToolRegistry` (`:28-269`), holds `_tools: Dict[str, BaseTool]`, `_lock: RLock`, class attr `ALIAS_MAP` (48 entries, L65-118).
- **`BaseVerifier`** (`execution/verification/base.py:47-76`, `ABC`) & **`VerificationRegistry`** (`execution/verification/registry.py:30-98`, singleton).
- **`ResourceManager`** (`execution/resources/resource_manager.py:24-326`), **`ResourceLock`** (`lock_manager.py:13-137`, reentrant `EXCLUSIVE` per `(owner_id, thread_id)` and `SHARED`), **`DesktopFocusManager`** (`desktop_focus.py:28-115`, locks `["desktop_focus", "desktop_input"]`).
- **`TaggedNativeInputDispatcher`** (`execution/native_input.py:152-377`, singleton): Win32 `SendInput` tagged with `SAM_SYNTHETIC_INPUT_TAG = 0x53414D01`.

---

## 5. Interaction, Events & Transport (`interaction/`, `events/`, `server/`)

### 5.1 `UnifiedInputPipeline`
- **Qualified name:** `interaction.input_pipeline.UnifiedInputPipeline`
- **Source:** `interaction/input_pipeline.py:96-2077` (singleton L2084-2100)
- **Usage status:** `ACTIVE` (canonical ingress for REST, WS, and voice)
- **Instance attributes** (L101+): `_orchestrator`, `_main_agent`, `_task_store`, `_approval_manager`, `_scheduler = None` (compat), `_active_requests`, `_completed_requests` (bounded 1,000), `_request_guard_lock`, `_routing_lock`, `_session_routing_decisions` (bounded 1,000), `_last_routing_decision`.
- **Key methods:** `submit(source, text, metadata)` (L207), `_submit_preclassified` (L558), `_dispatch_classified_submission` (L621), `accept` (L2070), `clear_session_routing` (L178), `get_last_routing_decision` (L183).
- **Companion dataclass:** `PipelineRoutingRecord` (L60-93).

### 5.2 `SessionManager` & `ContextManager` / `ContextAssembler`
- **`SessionManager`** (`interaction.sessions.manager.SessionManager`, `:20-274`, `ACTIVE`): manages `SessionContext`, `TurnContext`, restores last 20 turns from `LayeredMemoryManager` zero-LLM (`_restore_persisted_session_locked`, L80), persists turns via `record_conversation_turn` (L110), manages generation tokens & pending confirmations.
- **`ContextManager`** (`interaction.context.manager.ContextManager`, `:145-559`, `ACTIVE`): builds role-budgeted `ContextPackage` (`build`, L171; `_enforce_role_budgets`, L466) using `ContextPolicy` and `DefaultMemoryProvider`.
- **`ContextAssembler`** (`interaction.context.assembler.ContextAssembler`, `:74-496`, `ACTIVE`): 9-layer `DecisionContext` builder (`assemble`, L97).
- **`Layer1IntentRouter`** (`interaction.routing.layer1_router.Layer1IntentRouter`, `:155-554`, `ACTIVE`), **`LayaIntentClassifier`** (`laya_classifier.py:68-511`, `ACTIVE` — live voice disabled by default), **`PendingInteractionResolver`** (`pending_resolver.py:36-354`, `ACTIVE`), **`TaskOwnershipResolver`** (`task_ownership.py:66-747`, `ACTIVE`).
- **`PendingInteractionManager`** (`interaction.pending.pending_interaction.PendingInteractionManager`, `:241-733`, `ACTIVE`) & **`ConfirmationManager`** (`confirmation_manager.py:55-525`, `ACTIVE`).
- **`ConversationSession`** (`interaction.voice.session.ConversationSession`, `:94-2019`, `ACTIVE`, 50 methods), **`TurnManager`** (`turn_manager.py:42-201`), **`VoiceSessionManager`** (`turn_manager.py:204-502`), **`TTSRuntime`** (`tts.py:204-1238`, 30 methods, audio egress decoupled via callback).

### 5.3 `EventBus` & `TelemetryCollector`
- **`EventBus`** (`events.bus.EventBus`, `:50-357`, `ACTIVE`): `MAX_SUBSCRIBERS_PER_TOPIC=256`, `MAX_TOPICS=256`, `MAX_PENDING_ASYNC=256`, `ThreadPoolExecutor(max_workers=2, thread_name_prefix="sam-evbus")`, coalesced overflow daemon thread, `owner_id` cleanup, monotonic `seq_counter`, `ContextVar` `event_bus_scope()`.
- **`RuntimeState`** (`events.state.RuntimeState`, `:23-49`, `ACTIVE`): `system_state`, `audio_frames_received`, `vad_active`, `dimensions`.
- **`TelemetryCollector`** (`events.telemetry.TelemetryCollector`, `:73-184`, `ACTIVE`): bounded samples (`200`), sessions (`128`), metrics (`128`), counters (`128`).

### 5.4 `WebSocketConnectionManager` & `AudioIngressGateway`
- **`WebSocketConnectionManager`** (`server.ws.WebSocketConnectionManager`, `:24-1423`, singleton `ws_manager` L1426, `ACTIVE`): manages active WebSocket clients, per-connection send locks & 2.0s send timeout, bounded per-connection control queues (`maxsize=64`), `deque(maxlen=256)` duplicate suppression, EventBus `"*"` non-blocking subscription, and TTS audio egress callbacks.
- **`AudioIngressGateway`** (`server.audio_ingress.AudioIngressGateway`, `:87-270`, singleton, `ACTIVE`) + **`IngressSessionState`** (`:34-84`): validates binary `SAM1` frames (32B header + 16 kHz mono PCM16, 1280 samples = 2592B) and feeds `AudioInputRuntime`.

---

## 6. Persistence, Memory, Security & AI Providers

### 6.1 `TaskStateStore`
- **Qualified name:** `persistence.task_state_store.TaskStateStore`
- **Source:** `persistence/task_state_store.py` (3,385 lines)
- **Usage status:** `ACTIVE`
- **Purpose:** Authoritative SQLite WAL store for `tasks`, `canonical_tasks`, `task_executions`, `task_events`, `pending_workflows`, `browser_task_*`, `task_plans`, `task_dispatch_claims`, `task_modification_requests`, plus access to `trusted_approvals`/`execution_attempts`.
- **Concurrency:** `foreign_keys=True, wal_mode=True`, `get_sqlite_lock` + `self._db_lock`, `BEGIN IMMEDIATE` atomic CAS methods (`admit_modification_and_fence_tx`, `activate_replacement_plan_tx`, `record_modification_outcome_tx`, `claim_dispatch`).

### 6.2 Memory Classes (`memory/`)
- **`MemoryService`** (`memory.service.memory_service.MemoryService`, `ACTIVE`): canonical R3 memory write/read/forget API (`remember`, `forget_safe`, `rebuild_index`); enforces untrusted-source blocking and `MemoryPolicy`.
- **`AuthoritativeMemoryStore`** (`memory.storage.sqlite_store.AuthoritativeMemoryStore`, `ACTIVE`): SQLite store for `persistent_memories` & `memory_tombstones` (`replace_superseded_atomic`, soft-delete).
- **`MemoryVectorStore`** (`memory.retrieval.vector_store.MemoryVectorStore`, `ACTIVE`): ChromaDB `PersistentClient` wrapper on collection `"persistent_memories"` (`hnsw:space="cosine"`).
- **`DefaultEmbeddingProvider`** (`memory.embeddings.embedding_provider.DefaultEmbeddingProvider`, `:75-162`, `ACTIVE`): deterministic offline 384-dim hash/feature projection (`sam-dense-v1`).
- **`HybridRetriever`** (`memory.retrieval.hybrid_retriever.HybridRetriever`, `ACTIVE`): fuses cosine similarity (`0.50`), structured match (`0.30`), importance (`0.10`), confidence (`0.10`), recency bonus (`max 0.05`).
- **`LayeredMemoryManager`** (`memory.layered_memory_manager.LayeredMemoryManager`, `ACTIVE`): manages `conversation_sessions`, `task_episode_strategies`, `semantic_knowledge`, `user_preferences` + read-only `TaskWorkingMemory` projection.
- **`MemoryManager` / `MemoryManagerV2`** (`memory.memory_manager.MemoryManagerV2`, `ACTIVE/LEGACY`): 11 legacy tables (`foreign_keys=False`).
- **`EpisodicMemoryManager`** (`memory.episodic_memory.EpisodicMemoryManager`, `ACTIVE/LEGACY`): bounded 1-worker bg executor; stores JSON embeddings in SQLite `episodic_memories.embedding`.

### 6.3 Security Classes (`security/`)
- **`ApprovalManager`** (`security.approval_manager.ApprovalManager`, `:132-1572`, `ACTIVE`): process-bound HITL approvals, SHA-256 argument digests, two-sided DB-to-DB claim verification, crash recovery sweep, plan-fencing checks.
- **`SecurityAuditLedger`** (`security.audit_ledger.SecurityAuditLedger`, `:19-257`, `ACTIVE`): SHA-256 hash-chained append-only ledger (`approval_audit_log`).
- **`CapabilitySigner`** (`security.capability.CapabilitySigner`, `:74-260`, `ACTIVE`) + frozen dataclass **`ExecutionCapability`** (`:39-71`): ephemeral 32-byte HMAC-SHA256 secret, single-use monotonic-expiry execution tokens.
- **`PermissionManager`** (`security.permission_manager.PermissionManager`, `:298-439`, `ACTIVE`): pure policy evaluator (WhatsApp recipient provenance, browser irreversible actions, terminal policy delegation).
- **`ScopedFileSystemPolicy`** (`security.filesystem_policy.ScopedFileSystemPolicy`, `ACTIVE`): session/task-scoped TTL grants + Windows reserved/system path blocking.
- **`SafetyController`** (`security.safety_controller.SafetyController`, `:169-1077`, `ACTIVE`) + **`DoubleEscapeKillSwitch`** (`:104-166`): state machine (`NORMAL`, `TAKEOVER_PAUSED`, `HOOK_UNAVAILABLE_SUSPENDED`, `EMERGENCY_STOP_LATCHED`), execution leases, HMAC trusted reset context.
- **`WindowsInputArbiter`** (`security.input_arbiter.WindowsInputArbiter`, `ACTIVE` — disabled by default): non-keylogging Win32 `WH_KEYBOARD_LL` / `WH_MOUSE_LL` observer.

### 6.4 AI Provider Classes (`providers/`)
- **`BaseProvider`** (`providers.llm.base.BaseProvider`, `:4-85`, `ACTIVE`): provider base class.
- **`SamGatewayModel`** (`providers.llm.pydantic_ai_adapter.SamGatewayModel`, `:297-498`, `ACTIVE`): subclasses PydanticAI `Model`; bridges agents to `IModelResourceManager` / `providers.llm.gateway` via `_BoundedDaemonExecutor` (`:71-179`, `max_workers=8`, `max_queue=32`).
- **`ModelResourceManager`** (`providers.resource_manager.manager.ModelResourceManager`, `:34-544`, `ACTIVE`): implements `IModelResourceManager`. *(Exact duplicate mirror exists at `models/resource_manager/`.)*
- Concrete LLM providers: `OpenRouterProvider` (`:146-622`, `ACTIVE`), `GeminiProvider` (`:24-232`, `ACTIVE`), `LocalConversationProvider` (`:99-225`, `ACTIVE`), `LocalProvider` (`:27-197`, `ACTIVE` for local/hybrid profiles), `XAIProvider` (`:25-223`, `PARTIAL`), `OpenAIProvider` (`:7-160`, `PARTIAL`, paid-gated off), `OllamaProvider` (`:10-210`, `PARTIAL`, manual request only).

### 6.5 Key Perception & Capability Classes
- **`PerceptionService`** (`perception.service.PerceptionService`, `:60-1189`, `ACTIVE` — disabled by default) with `ObservationPrivacyPolicy` (`privacy.py:109`), `FrameRing` (`ring.py:43`), `ChangeGate` (`gate.py:62`), `CaptureBackend(ABC)` / `MssCaptureBackend` (`capture.py:164,261`).
- **`CapabilityRegistry`** (`capabilities.registry.CapabilityRegistry`, `:32-289`, `ACTIVE`).
- Concrete domain controllers/tools: 12 browser tools + `BrowserVerifier` + `BrowserTaskManager` + `ChromeCDPSessionManager` + `DOMAnalyzer`; 6 filesystem tools + `SafeFileWriter` + `PathSanitizer`; 4 Spotify tools + `SpotifyController`; 3 WhatsApp tools + `WhatsAppAutomation` + `WhatsAppContactResolver` + `ContactDB`; 3 desktop tools + `DesktopAutomationRouter` + `AutomationEngine`; 2 VS Code tools; 1 terminal tool; 1 weather tool; 1 antigravity tool; 2 unregistered reference tools (`TEST-ONLY`).

---

## 7. Frontend TypeScript & Rust Tauri Constructs

### TypeScript Classes / Services / Hooks / State (no fictional OOP classes)
- **Class (Singleton):** `WebSocketService` (`frontend/src/services/websocketService.ts`, singleton `webSocketService`).
- **Class (Singleton):** `AudioInputManager` (`frontend/src/services/audio/AudioInputManager.ts`, 1,167L), `AudioPlaybackManager` (`AudioPlaybackManager.ts`, 615L).
- **Procedural module:** `frontend/src/services/api.ts` (28 typed HTTP fetch wrappers), `tauriBridge.ts` (Tauri IPC & browser fallbacks), `audioProtocol.ts` (`SAM1`/`SAM2` framing), `state/approvalState.ts`, `state/orbPresentation.ts`.
- **React Hooks:** `useTaskActivity` (`hooks/useTaskActivity.ts`), `useWebSocket` (`hooks/useWebSocket.ts`).
- **Key Interfaces / Types:** `PendingApproval`, `ApprovalResolutionPayload`, `CanonicalTaskItem`, `TaskDetail`, `TaskEventItem`, `BrowserTaskProgress`, `WebSocketEventMessage`, `UserEventPayload`, `SystemState`, `AgentsPanelState`, `RuntimeSettingsData`, `SafetyStatusPayload`, `OrbPresentation`, `VoiceState` *(union type only in `VoiceOrb.tsx` — no component)*.
- **React Functional Components (14):** `App`, `Header`, `OperationalOrb`, `ParticleBackground`, `MessageList`, `PromptInput`, `ActivityTimeline`, `ApprovalCard`, `BrowserInteractionCard`, `TaskList`, `TaskDetailModal`, `AgentsView`, `SystemDiagnostics`, `FilesView`, `SettingsView` *(15 total including `App.tsx`)*.

### Rust Tauri Constructs (`src-tauri/`)
- **Struct:** `PythonBackendManager` (`src-tauri/src/backend.rs`, 316L) — fields: `child: Arc<Mutex<Option<Child>>>`, `port: u16`, `token: String`, `resource_dir: Option<PathBuf>`.
- **IPC Commands** (`#[tauri::command]` in `src-tauri/src/commands/dialog.rs`): `ping`, `get_backend_status`, `get_backend_port`, `get_session_token`.
