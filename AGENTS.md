# SAM — Architecture & Engineering Rules (`AGENTS.md`)

**Status:** Phase `9R-C9` Consolidated Governance (modular `capabilities/`, canonical `agents/`, `orchestration/`, `execution/`, `interaction/`, `events/`, `persistence/`, `security/`, `bootstrap/`, `contracts/`, and `providers/`; compatibility shims and dormant `core/agent_pool.py` & `core/conversation_task_router.py` retired; see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)).

---

## 1. Current Authoritative Production Implementations & Verified Call Path

Canonical step execution flow:
`UnifiedInputPipeline` -> `MainAgent` -> `Orchestrator` -> `PlannerAgent` -> `TaskStateStore` -> `DeterministicScheduler` -> `PydanticAIExecutionAgent` -> `AgentHarness.execute_assigned_step` -> `ToolCallingLayer` -> `BaseTool.execute` -> `_do_execute` -> `VerifierAgent`.

New features, bug fixes, and integrations MUST target **only** these canonical paths:

- **Application Composition Root (Phase 9R-C3 / 9R-C4 / 9R-C8):**
  - `bootstrap/composition.py` (`AppRuntime`, `build_runtime`, `get_runtime`, `set_runtime`, `reset_runtime` — sole composition authority; supports isolated multi-runtime construction `isolated=True`, rollback on partial failure, and explicit DI into agents/scheduler/orchestrator/pipeline)
  - `bootstrap/capabilities.py` (`create_default_tool_registry`, `register_builtin_capabilities`, `register_builtin_verifiers` — sole concrete wiring authority connecting neutral execution/verification registries to modular domain packages under `capabilities/`)
  - `bootstrap/lifecycle.py` (`startup`, `shutdown` — ordered idempotent startup/shutdown & restart rebuilding; shuts down `DeterministicScheduler`, isolated DB connections, runtime-scoped `reset_memory_singletons(target_db_path=...)`, provider HTTP sessions via `close_provider_sessions()`, and non-isolated `BoundedAgentCallRunner`; `server/app.py:lifespan` delegates here)
- **Contract Layer (Phase 9R-C3 / 9R-C4 / 9R-C8 — runtime-neutral, zero security/execution/core module-level imports):**
  - `contracts/capability.py` (`ApplicationRegistrationType`, `CapabilityActionSpec`, `ApplicationCapability`, `CONFIRMATION_TOKENS` — pure capability contracts cleanly decoupled from `capabilities/registry.py` and `interaction/`)
  - `contracts/tool.py` (`ToolContract`, `BaseToolContract` — pure ABC; default `verify()` fails closed with `VerificationStatus.UNAVAILABLE` and `verified=False`)
  - `contracts/planner.py` (`PlannedTask`, `PlannerOutput` — canonical dataclasses; `core/planner/schemas.py` re-exports for compatibility)
  - `contracts/goal.py` (`GoalStatus`, `GoalResult` — runtime-neutral goal status & result contracts replacing `core/goal.py`)
  - `contracts/protocols.py` (`CancellationTokenProtocol`, `TurnContextProtocol`, `TaskContextProtocol`, `TaskProtocol`, `TaskGraphProtocol`, `SystemEventProtocol`)
  - `contracts/timeouts.py` (`set_user_response_timeout_resolver`, `get_user_response_timeout_resolver`, `timeout_resolver_scope`)
  - `contracts/agents/` (abstract interfaces `IPlanner`, `IExecutionAgent`, `IVerifier` + Pydantic contracts; `ICoordinator` retired in `9R-C4`)
- **Interaction, Sessions, Context, Pending, Routing & Voice Coordination (`interaction/` — Phase 9R-C7):**
  - `interaction/input_pipeline.py` (`UnifiedInputPipeline`; tracks thread-safe, bounded session-scoped `PipelineRoutingRecord` telemetry with `clear_session_routing()`; `core/unified_input_pipeline.py` is a thin compatibility shim)
  - `interaction/sessions/` (`SessionManager`, `SessionContext`, `TurnContext`, `TaskContext`, `TaskExecutionContext`, `StateDomain`, `CANONICAL_OWNERS`; `core/session/*.py` shims)
  - `interaction/context/` (`ContextManager` conversation/turn `ContextPackage` builder, `ContextAssembler` 9-layer task execution `DecisionContext` builder, `ContextPolicy`, `format_context_for_llm`; `core/context/*.py` & `core/context_assembler.py` shims)
  - `interaction/routing/` (`Layer1IntentRouter`, `LayaIntentClassifier`, `PendingInteractionResolver`, `TaskOwnershipResolver`, `InteractionType`, `InteractionDecision`; `core/interaction/*.py` & `core/task_ownership_resolver.py` shims)
  - `interaction/pending/` (`PendingInteractionManager`, `ConfirmationManager`, `PendingInteraction`, `PendingConfirmation`; `core/pending_interaction.py` & `core/confirmation_manager.py` shims)
  - `interaction/conversation/` (`ConversationManager`; `core/conversation_manager.py` shim)
  - `interaction/voice/` (`ConversationSession` with non-blocking lock around TTS & pipeline submission, `TurnManager`, `VoiceSessionManager`, `TTSRuntime` using `register_audio_egress_handler` without importing `server.ws`, `IntentionalSpeechGate`, `TranscriptQualityGate`, `speak`, `listen`, `VoiceInputEvent`; `services/voice/*.py` & `pipelines/voice/*.py` shims)
- **Canonical Agents (`agents/` — Phase 9R-C4, PydanticAI `2.66.0`, bounded concurrency):**
  - `agents/main_agent.py` (`MainAgent` — intent triage)
  - `agents/planner_agent.py` (`PlannerAgent` / `PydanticAIPlannerAgent` — DAG planning via `PlanProposalContract`)
  - `agents/execution_agent.py` (`PydanticAIExecutionAgent` / `ExecutionAgent` — step execution; delegates to `AgentHarness`)
  - `agents/verifier_agent.py` (`VerifierAgent` — read-only outcome verification)
  - `agents/_concurrency.py` (`BoundedAgentCallRunner` — single shared bounded executor `max_workers=4`, `max_in_flight=8`, cooperative cancellation wakeup & late-result discard)
  - `execution/agents/*.py`: zero-logic compatibility shims re-exporting from `agents.*`
- **Orchestration, Planning & Scheduling (`orchestration/` — Phase 9R-C4):**
  - `orchestration/orchestrator.py` (`Orchestrator` — slim coordinator for durable admission, delegated lifecycle coordination & scheduler worker projection; `core/orchestrator.py` is a thin compatibility shim)
  - `orchestration/decision_models.py` (`OrchestrationDecision`, `ExecutionRoute`, `ExecutionMode`, `ActionResultEvaluation`, decision enums)
  - `orchestration/lifecycle/` (`ApprovalResumptionCoordinator`, `TaskCancellationCoordinator`, `OutcomeEvaluationService`, `TaskContextController`)
  - `orchestration/recovery/durable_recovery.py` (`DurableQueueRecoveryService`)
  - `orchestration/planning/` (`Planner`, `PlanValidator`, `DeterministicTaskGraphBuilder`, `contract_to_task_graph`, `bind_graph_step_identities`, `core/planner/*.py` shims)
  - `orchestration/scheduling/scheduler.py` (`DeterministicScheduler` — sole authoritative scheduler; `core/scheduler/*.py` shims)
  - `orchestration/task_graph/` (`Task`, `TaskGraph`, `TaskGraphEngine`, `TaskGraphValidator`, `core/task_graph/*.py` shims)
  - `orchestration/cancellation/__init__.py` (re-exports neutral `core/cancellation/token.py:CancellationToken` & `TaskCancellationCoordinator`)
  - `orchestration/goal.py` (`Goal`, `ExecutionContext` — relocated from `core/goal.py`)
- **Execution Infrastructure & Tool Runtime (`execution/` — Phase 9R-C5 / 9R-C8 domain-neutral framework only):**
  - `execution/harness.py` (`AgentHarness` — step execution harness called via `execute_assigned_step` by `PydanticAIExecutionAgent`; `core/agent_harness.py` is a thin compatibility shim)
  - `execution/resources/` (`ResourceManager`, `ResourceLock`, `DesktopFocusManager`, errors — relocated from `core/resources/`, which remains a thin compatibility shim package)
  - `execution/tools/calling_layer.py` (`ToolCallingLayer` — capability enforcement & approval gating; preserves non-secret group identity metadata cleanly)
  - `execution/tools/base.py` (`BaseTool` — concrete enforcement subclass of `ToolContract`; ALL 21 legacy adapter overrides migrated to `_do_execute` in `9R-C5`; `REVIEWED_BASETOOL_EXECUTE_ALLOWLIST = {}`)
  - `execution/tools/registry.py` (`ToolRegistry`, `register_tool_registry_factory`) & `execution/verification/registry.py` (`VerificationRegistry`, `BaseVerifier` in `base.py`) — decoupled from concrete `capabilities/` via `bootstrap/capabilities.py` registration hooks
- **Modular Domain Capabilities (`capabilities/` — Phase 9R-C8):**
  - `capabilities/registry.py` (`CapabilityRegistry`; `core/capability_registry.py` shim)
  - `capabilities/browser/` (`tools.py`, `drivers/`, `verification.py`, `verification_manager.py`, `task_manager.py`, `task_planner.py`, `automation_session.py`, `observation_provider.py`, `decision_engine.py`, `workflow.py`, DOM & search adapters)
  - `capabilities/whatsapp/` (`tools.py`, `driver.py`, `contact_resolver.py`, `contacts_db.py`, `contact_index.py`, `sender.py`, `chat_verification.py`, `verification.py`, `workflow.py`)
  - `capabilities/terminal/` (`tools.py`, `driver.py`, `verification.py`, `capability.py` — isolated from generic desktop while preserving `security/terminal_policy.py` purity)
  - `capabilities/spotify/` (`tools.py`, `controller.py`, `driver.py`, `matcher.py`, `shortcuts.py`, `verification.py`, `workflow.py`)
  - `capabilities/desktop/` (`tools.py`, `router.py`, `engine.py`, `app_actions.py`, `native.py`, `uia.py`, `vision.py`, `verification.py`, etc.)
  - `capabilities/filesystem/` (`tools.py`, `safe_writer.py`, `path_sanitizer.py`, `verification.py` — keeping `security/filesystem_policy.py` in `security/`)
  - `capabilities/vscode/`, `capabilities/antigravity/`, `capabilities/utilities/` (`weather.py`, `tools.py`, `capability.py`)
  - Relocated paths under `execution/{adapters,drivers,verification,tools/builtins.py,security/path_sanitizer.py}`, `orchestration/planning/browser_planner.py`, `core/{capability_registry.py,workflow_state_machine.py}`, and `workflows/{browser,spotify,whatsapp}/workflow.py` remain zero-logic compatibility/alias shims pending `9R-C9`.
- **Security (`security/` — Phase 9R-C5 decoupled from `execution/`):**
  - `security/approval_manager.py` (`ApprovalManager` — durable HITL approval & attempt binding; uses `register_tool_defaults_resolver` callback instead of importing `execution/`, and delegates schema init to `persistence.migrations`)
  - `security/capability.py` (`CapabilitySigner`, `ExecutionCapability`)
  - `security/permission_manager.py` (`PermissionManager` — pure policy evaluation only)
  - `security/terminal_policy.py` (`evaluate_risk` — pure command risk classification)
- **Events, Telemetry, Projections & Transport (`events/` — Phase 9R-C6 & 9R-C7 follow-ups):**
  - `contracts/events.py` (runtime-neutral `EventCategory`, `EventEnvelope`, `TaskActivityProjection`, `RuntimeReadinessProjection`)
  - `events/bus.py` (`EventBus` — sole canonical operational EventBus with `MAX_SUBSCRIBERS_PER_TOPIC=256`, `MAX_TOPICS=256`, `non_blocking` bounded worker delivery, shutdown guard, duplicate registration prevention, `owner_id` cleanup, exception isolation, monotonic `event_seq`, and `ContextVar` `event_bus_scope()`; `core/event_bus.py` is a thin compatibility shim)
  - `events/state.py` (`RuntimeState`, `runtime_state_scope`, `get_system_state`, `set_system_state`, `emit_event`, `emit_chain_event`, `update_runtime_dimension`, `get_runtime_dimensions`, `reset_runtime_state`; `core/events.py` is a thin compatibility shim)
  - `events/user_stream.py` (`emit_user_event`, `VALID_USER_EVENT_TYPES`; `core/user_event_stream.py` is a thin compatibility shim)
  - `events/telemetry.py` (`TelemetryCollector`, `telemetry_scope`, `get_telemetry_collector`, `reset_telemetry_collector`, `redact_sensitive_fields` — bounded `maxlen=200` events, `max_metrics=128`, `max_counters=128`, inline bearer/key redaction preserving user `content`)
  - `events/projections/` (`project_task_summary`, `project_tasks_snapshot`, `project_agents_panel_state`, `project_runtime_readiness` — pure read-only runtime projections)
  - `server/ws.py` (`WebSocketConnectionManager` — read-only non-blocking EventBus subscriber, session-bound approval/task dispatch, registers audio egress callbacks with `TTSRuntime`, per-connection send timeouts, bounded duplicate suppression, and zero durable SQLite writes)
- **Persistence, Memory, Schema Migrations & Providers (`persistence/`, `memory/`, `providers/` — Phase 9R-C5 & 9R-C7):**
  - `persistence/task_state_store.py` (`TaskStateStore` — relocated from `core/task_state_store.py`, which remains a thin compatibility shim)
  - `persistence/database.py` (canonical SQLite & vector DB path resolver & connection lifecycle — fail-closed under `TESTING=1`)
  - `persistence/migrations/` (`runner.py`, `v001_task_approval_schema.py`, `v002_contacts_schema.py`, `v003_memory_schema.py` — sole canonical SQLite schema migration mechanism with `schema_migrations` ledger; resolves `episodic_memories` user history vs `LayeredMemoryManager` `task_episode_strategies`)
  - `memory/` (`MemoryManagerV2`, `LayeredMemoryManager`, `EpisodicMemoryManager`, `MemoryService`, `reset_memory_singletons()` — decoupled from `services/` & `orchestration/` via `register_active_project_resolver` and direct `providers.llm.gateway` summarization; zero hardcoded DB paths)
  - `providers/llm/gateway.py` (sole LLM Gateway), `providers/llm/gemini_client.py` (decoupled from `interaction`/`services`/`core.vision_manager` via `register_gemini_context_builder`), `providers/llm/pydantic_ai_adapter.py` (`SamGatewayModel`), and `providers/resource_manager/` (relocated model resource manager; legacy `models/resource_manager/` source mirror remains uncommitted-safe pending post-commit cleanup)

## 2. Retired Modules & Consolidation Deferrals

These legacy modules were **deleted in Phases `9R-C2`–`9R-C4`** and must NEVER be re-introduced, imported, or mimicked (`test_architecture_rules.py` enforces `LEGACY_HITS=0` and anti-resurrection):

- `core/executive_agent.py` (`ExecutiveAgent`)
- `core/task_scheduler.py` (`TaskScheduler`)
- `core/harness/harness.py` (`SamHarness`), `core/harness/__init__.py`
- `services/action_executor.py` (`ActionExecutor`)
- `core/fast_router.py`, `core/intent_router.py`, `core/llm_router.py`, `core/multi_level_decision_router.py`
- `core/workflow_engine.py`, `core/workflow_planner.py`, `core/workflow_context.py`, `workflows/whatsapp/langgraph_workflow.py`
- `core/coordinator/` (`coordinator.py`, `router.py`, `interfaces.py`, `results.py`), `core/integration/` (`runtime.py`, `production_adapter.py`, `controlled_adapters.py`), `infrastructure/__init__.py`, `core/orchestrator.py:process_turn()`
- `core/models.py` (deleted in `9R-C3`; consumers migrated to `contracts.action_result` / `contracts.schemas`)
- `core/planner/task_graph_planner.py` (deleted in `9R-C4`; consolidated into `orchestration/planning/graph_builder.py`)
- `contracts/agents/coordinator.py` (`ICoordinator` deleted in `9R-C4`)
- `core/goal.py` (deleted in `9R-C4`; status/result moved to `contracts/goal.py` and `Goal` moved to `orchestration/goal.py`)

- **Compatibility Shims & Dormant Modules Retired in `9R-C9`:**
  - All temporary Python compatibility shims under `execution/agents/`, `execution/adapters/`, `execution/drivers/`, `execution/verification/{browser,desktop,filesystem,spotify,whatsapp}.py`, `execution/tools/builtins.py`, `execution/security/path_sanitizer.py`, `core/{agent_harness,capability_registry,conversation_manager,confirmation_manager,context_assembler,event_bus,events,orchestrator,pending_interaction,task_ownership_resolver,task_state_store,unified_input_pipeline,user_event_stream,workflow_state_machine}.py`, `core/{context,interaction,planner,resources,scheduler,session,task_graph}/`, `services/voice/`, `pipelines/voice/`, `providers/wakeword/detector.py`, `workflows/{browser,spotify,whatsapp}/workflow.py` are deleted and enforced absent by `tests/architecture/test_architecture_rules.py`.
  - Dormant `core/agent_pool.py`, `core/conversation_task_router.py`, `core/app_intelligence.py`, `core/hardware_inspector.py`, `core/interfaces/assistant_interface.py`, `core/llm_providers/ollama_client.py`, `services/greeting_engine.py`, `services/vision/vision_actions.py`, and `workflows/cross_app/` are deleted.
  - `models/resource_manager/` source mirror remains physically untouched on disk while `providers/resource_manager/` is uncommitted in Git (pending explicit user Git cleanup authorization).

Do not introduce a competing agent framework, scheduler, orchestrator, task store, or approval authority. Any duplicate responsibility requires explicit architecture review.

## 3. Critical Architectural & Safety Invariants

1. **Hermetic Database Paths:** Never hardcode `"database/memory.db"` or `"database/contacts.db"`. Always route DB resolution through `persistence/database.py`. Tests running under `TESTING=1` must fail closed if isolated paths are unconfigured.
2. **Pure Security Policy:** `security/` modules must NEVER import desktop/UI drivers (`execution/drivers/`), instantiate browser/WhatsApp automations, or spawn subprocesses during risk evaluation.
3. **Diagnostic Audio Privacy:** Debug PCM/WAV capture in `interaction/voice/tts.py` (shimmed at `pipelines/voice/tts_runtime.py`) and `services/audio/audio_output.py` is disabled by default; only opt in via `SAM_DEBUG_AUDIO_DUMP=1` into an isolated diagnostics directory (never repo root).
4. **Repository Hygiene:** Never track `agent/`, `database/`, `.env`, `scratch/chrome_profile/`, or root debug WAVs. Keep legitimate test/training assets untouched.
5. **Contract Layer Purity (Phase 9R-C3 / 9R-C4):** `contracts/` modules must NOT import `execution/`, `security/`, `services/`, `core/`, `agents/`, `orchestration/`, or `providers/` at module level. Only `typing`, stdlib, and other `contracts/` submodules permitted. `execution/tools/base.py` is the sole location for security-importing `BaseTool` enforcement. `REVIEWED_CONTRACTS_LAZY_RUNTIME_IMPORTS = {}` (all 8 lazy imports eliminated in 9R-C3). Default `ToolContract.verify()` fails closed (`VerificationStatus.UNAVAILABLE`, `verified=False`).
6. **Forged Metadata Rejection:** `StepExecutionRequest.parameters` and `.metadata` validators (and re-validation in `to_tool_call_request()`) recursively reject keys `{bypass_approval, confirmed, _confirmed, approved, is_confirmed, is_approved, bypass_permission, skip_confirmation, trusted_override, force_safe, tool_verified, tool_reported_verified, assume_verified, force_verified, trust_execution, skip_verification, bypass_verification}`. `StepExecutionReport` uses typed fields `tool_reported_verified: bool` and `tool_summary: Optional[str]`.
7. **Bounded Agent Concurrency:** `MainAgent`, `PlannerAgent`, and `PydanticAIExecutionAgent` execute model calls via `BoundedAgentCallRunner` (`agents/_concurrency.py`) with cooperative cancellation wakeup and late-result discard; never create unbounded ad-hoc per-call `ThreadPoolExecutor(max_workers=1)` executors inside agents.
8. **WhatsApp Group Trust Boundary:** `evaluate_dynamic_risk()` reads `resolved_obj.group_jid` and `resolved_obj.is_group` from the canonically resolved identity object. `PermissionManager._evaluate_risk` treats caller-supplied `group_jid` as `CONFIRMATION_REQUIRED` trigger.

## 4. Phase 9R-C Revised Consolidation Sequence & Corrections

- Active sequence: `9R-C0`..`9R-C7` (complete) -> `9R-C8` (complete: modular domain capabilities, driver/verifier isolation, registration boundary & C7 follow-ups) -> `9R-C9` (frontend, packaging, tests, shim deletion & docs) -> `9R-D` -> `9R-FC` -> `9E` -> `9F` -> `9G` (impact-based testing & continuous voice readiness).
- Target boundary corrections applied for future batches: `bootstrap/` owns concrete capability registration; `execution/` and `capabilities/` avoid mutual concrete coupling; `orchestration/` and `interaction/` communicate via narrow contracts without circular init; `EventBus` and telemetry `StateStore` stay separate; `contracts/` is top-level runtime-neutral (all 8 lazy inside-method runtime imports eliminated in `9R-C3`; `BaseTool` split complete); `terminal` is its own capability (`capabilities/terminal/`).

## 5. Mandatory Testing Governance & Impact-Based Selection Policy (Phase 9G+)

Per owner directive (effective Phase `9G+`; see [docs/TESTING.md](docs/TESTING.md) and `scripts/select_tests.py`):

1. **No Automatic Full Regression (`pytest tests/`):** Do NOT run the full offline backend test suite automatically for implementation phases, ordinary edits, pre-edit baselines, or post-edit gates. Full regression (`T5`) is reserved strictly for explicitly authorized release/major integration gates.
2. **Default Focused Tiers (`T0`–`T3`):** Select and execute only modified modules, transitive dependents, affected security/persistence/orchestration invariants, and impacted frontend Vitest/build checks using `scripts/select_tests.py` (`--files`, `--changed`, `--base`, `--subsystem`, `--tier`, `--preview`, `--run`).
3. **Escalation on Foundational Changes:** Changes to `contracts/`, `bootstrap/`, `persistence/`, `security/`, `execution/tools/calling_layer.py`, `execution/tools/base.py`, or shared test fixtures must automatically widen selection to `T3` critical invariants and explicitly report any uncertainty.
4. **Honest Evidence Reporting:** Always report the exact subset of newly executed tests and keep historical full-suite results (`1,944 passed` baseline in `scratch/pytest_9f_final.xml`) strictly separated as historical context—never imply unexecuted tests were re-run.
5. **Preserve Assertions & Avoid Unnecessary Model Init:** Never delete existing behavioral test coverage or add `skip`/`xfail` to buy speed; deterministic offline suites (`TESTING=1`) must avoid loading real model weights (`Laya`, `Qwen`, `Whisper`, `Kokoro`, OpenVINO) unless specifically testing model inference under `T4`.
