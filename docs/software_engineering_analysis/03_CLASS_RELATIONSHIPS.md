# 03 — Exact Class Relationships & Multiplicities

Every relationship below is verified directly against source code. Durable object relationships (attributes populated in `__init__` or dataclass fields) are explicitly separated from per-call / local method dependencies and global singleton lookups.

---

## 1. Inheritance (`<|--`) & Interface Realization (`<|..`)

| Subclass / Implementer | Relationship | Base / Interface | Static / Runtime | Evidence |
|---|---|---|---|---|
| `BaseTool` | Inherits | `ToolContract` (`ABC`) | Static | `execution/tools/base.py:73` |
| Concrete domain tools (`FileReadTool`, `BrowserClickTool`, `WhatsAppSendMessageTool`, `SpotifyPlayTool`, `TerminalExecuteTool`, etc.) | Inherits | `BaseTool` | Static | `capabilities/*/tools.py`, `capabilities/utilities/weather.py:23` |
| `PydanticAIExecutionAgent` | Realizes (`ABC`) | `contracts.agents.executor.IExecutionAgent` | Static | `agents/execution_agent.py:143` |
| `ExecutionAgent` | Inherits | `PydanticAIExecutionAgent` | Static | `agents/execution_agent.py:1258` |
| `VerifierAgent` | Realizes (`ABC`) | `contracts.agents.verifier.IVerifier` | Static | `agents/verifier_agent.py:89` |
| `DeterministicScheduler` | Realizes (`ABC`) | `orchestration.scheduling.interfaces.IScheduler` | Static | `orchestration/scheduling/scheduler.py:42` |
| `Planner` | Realizes (`ABC`) | `orchestration.planning.interfaces.IPlanner` | Static | `orchestration/planning/planner.py:166` |
| `DeterministicTaskGraphBuilder` | Realizes (`ABC`) | `contracts.agents.planner.IPlanner` | Static | `orchestration/planning/graph_builder.py:201` |
| Domain verifiers (`BrowserVerifier`, `DesktopVerifier`, `FilesystemVerifier`, `SpotifyVerifier`, `TerminalVerifier`, `WhatsAppVerifier`, `ReadOnlyPayloadVerifier`, `ReferenceVerifier`) | Inherits | `BaseVerifier` (`ABC`) | Static | `execution/verification/base.py:47`; `capabilities/*/verification.py` |
| `SamGatewayModel` | Inherits | `pydantic_ai.models.Model` | Static | `providers/llm/pydantic_ai_adapter.py:297` |
| `ModelResourceManager` | Realizes (`ABC`) | `IModelResourceManager` | Static | `providers/resource_manager/manager.py:34` |
| `OpenRouterProvider`, `GeminiProvider`, `LocalProvider`, `LocalConversationProvider`, `OpenAIProvider`, `OllamaProvider`, `XAIProvider` | Inherits | `BaseProvider` | Static | `providers/llm/*_provider.py` |
| `MssCaptureBackend`, `ScreenCaptureServiceCompatibilityBackend` | Inherits | `CaptureBackend` (`ABC`) | Static | `perception/capture.py:164,261,554` |
| `ActionResult` | Inherits | `dict` | Static | `contracts/action_result.py:31` |
| `AgentMessageEnvelope`, `PlanProposalContract`, `StepPlanContract`, `StepExecutionRequest`, `StepExecutionReport`, `VerificationRequest`, `VerificationReport`, `IntentDecisionContract`, `FinalTaskResult`, `TaskModificationRequest`, `TaskModificationResult` | Inherits | `pydantic.BaseModel` | Static | `contracts/agents/*.py` |

> **Notable Non-Inheritance:** `MainAgent` and `PydanticAIPlannerAgent` do **not** inherit from any ABC; `PydanticAIPlannerAgent` is wired directly into `Planner` by duck typing / attribute injection. Also note that `contracts.agents.planner.IPlanner` and `orchestration.planning.interfaces.IPlanner` are **two incompatible ABCs**.

---

## 2. Composition (`*--`) — Strong Ownership / Lifecycle Bound

| Source Class | Multiplicity | Target Class | How Expressed | Evidence |
|---|---|---|---|---|
| `AppRuntime` | `1` → `1` | `ConfigManager`, `TaskStateStore`, `CapabilitySigner`, `ApprovalManager`, `ToolRegistry`, `ToolCallingLayer`, `MainAgent`, `PydanticAIPlannerAgent`, `PydanticAIExecutionAgent`, `VerifierAgent`, `DeterministicScheduler`, `Orchestrator`, `UnifiedInputPipeline` | Required attrs assigned in `__init__`; shut down via `bootstrap/lifecycle.py:shutdown` | `bootstrap/composition.py:75-88` |
| `AppRuntime` | `1` → `0..1` | `SessionManager`, `ContextManager`, `ContextAssembler`, `RuntimeState`, `TelemetryCollector`, `BoundedAgentCallRunner`, `EventBus`, `PerceptionService`, `SafetyController`, `WindowsInputArbiter` | Optional attrs assigned in `__init__` | `bootstrap/composition.py:89-100` |
| `Orchestrator` | `1` → `1` | `OutcomeEvaluationService` | Instantiated in `Orchestrator.__init__` (`_outcome_evaluator`) | `orchestration/orchestrator.py:85-88` |
| `Orchestrator` | `1` → `1` | `ApprovalResumptionCoordinator` | Instantiated in `Orchestrator.__init__` (`_approval_resumption`) | `orchestration/orchestrator.py:89-94` |
| `Orchestrator` | `1` → `1` | `TaskCancellationCoordinator` | Instantiated in `Orchestrator.__init__` (`_cancellation_coordinator`) | `orchestration/orchestrator.py:95-101` |
| `Orchestrator` | `1` → `1` | `TaskContextController` | Instantiated in `Orchestrator.__init__` (`_context_controller`) | `orchestration/orchestrator.py:102-104` |
| `Orchestrator` | `1` → `1` | `PlanModificationCoordinator` | Instantiated in `Orchestrator.__init__` (`_modification_coordinator`) | `orchestration/orchestrator.py:105-114` |
| `Orchestrator` | `1` → `1` | `DurableQueueRecoveryService` | Instantiated in `Orchestrator.__init__` (`_recovery_service`) | `orchestration/orchestrator.py:115-121` |
| `DeterministicScheduler` | `1` → `1` | `ThreadPoolExecutor` (`sam-worker`, default `max_workers=4`) | Owned in `_executor` | `orchestration/scheduling/scheduler.py:104` |
| `DeterministicScheduler` | `1` → `0..*` | `TaskGraph` | Stored in `_graphs: Dict[str, TaskGraph]` (bounded terminal eviction at 16) | `orchestration/scheduling/scheduler.py:107` |
| `DeterministicScheduler` | `1` → `0..*` | `Task` | Stored in `_tasks: Dict[str, Task]` | `orchestration/scheduling/scheduler.py:108` |
| `DeterministicScheduler` | `1` → `4` (default `max_workers`) | `WorkerStatus` | Stored in `_worker_statuses: Dict[str, WorkerStatus]` | `orchestration/scheduling/scheduler.py:121-123` |
| `TaskGraph` | `1` → `0..*` | `Task` | Stored in `_tasks: Dict[str, Task]` | `orchestration/task_graph/task_graph.py:29` |
| `ToolRegistry` | `1` → `0..*` | `BaseTool` | Registered in `_tools: Dict[str, BaseTool]` | `execution/tools/registry.py:36` |
| `VerificationRegistry` | `1` → `0..*` | `BaseVerifier` | Registered in `_verifiers: Dict[str, BaseVerifier]` (`_default_verifier`: `0..1`) | `execution/verification/registry.py:39-40` |
| `ResourceManager` | `1` → `0..*` | `ResourceLock` | Stored in `_locks: Dict[str, ResourceLock]` | `execution/resources/resource_manager.py:35` |
| `ResourceManager` | `1` → `0..*` | `ResourceGrant` | Stored in `_active_grants: Dict[str, List[ResourceGrant]]` | `execution/resources/resource_manager.py:38` |
| `MainAgent` | `1` → `1` | `pydantic_ai.Agent` | Constructed in `__init__` (`self.agent`) | `agents/main_agent.py:400` |
| `PydanticAIPlannerAgent` | `1` → `1` | `pydantic_ai.Agent` | Constructed in `__init__` (`self.agent`) | `agents/planner_agent.py:153` |
| `PlanProposalContract` | `1` → `0..*` | `StepPlanContract` | Field `steps: List[StepPlanContract]` | `contracts/agents/planning.py:95` |
| `PlannerOutput` | `1` → `0..*` | `PlannedTask` | Field `tasks: List[PlannedTask]` | `contracts/planner.py:80` |
| `ApplicationCapability` | `1` → `0..*` | `CapabilityActionSpec` | Field `actions: Dict[str, CapabilityActionSpec]` | `contracts/capability.py:55` |
| `SafetyController` | `1` → `1` | `DoubleEscapeKillSwitch` | Composed inside `SafetyController` | `security/safety_controller.py:104-166` |
| `PerceptionService` | `1` → `1` | `FrameRing`, `ChangeGate`, `ObservationPrivacyPolicy`, `CaptureBackend` | Owned for volatile RAM-only capture lifecycle | `perception/service.py:60-1189` |
| `AudioIngressGateway` | `1` → `0..*` | `IngressSessionState` | Stored in `_sessions: Dict[str, IngressSessionState]` | `server/audio_ingress.py:93,108` |
| `PlanModificationCoordinator` | `1` → `1` | `ThreadPoolExecutor` (`sam-mod-settle`, `max_workers=2`) | Owned in `_settlement_executor` | `orchestration/lifecycle/modification_coordinator.py:84-121` |
| `BoundedAgentCallRunner` | `1` → `1` | `ThreadPoolExecutor` (`sam-agent-call`, `max_workers=4`) | Owned in `_executor` | `agents/_concurrency.py:41-66` |

---

## 3. Aggregation (`o--`) — Injected / Shared Long-Lived References

| Source Class | Multiplicity | Target Class | Runtime / Static | Evidence |
|---|---|---|---|---|
| `Orchestrator` | `1` → `0..1` | `DeterministicScheduler`, `AgentHarness` *(unused)*, `PendingInteractionManager`, `TaskStateStore`, `PydanticAIPlannerAgent`, `PydanticAIExecutionAgent`, `VerifierAgent`, `ApprovalManager` | Runtime DI (`__init__`) | `orchestration/orchestrator.py:70-77` |
| `DeterministicScheduler` | `1` → `1` | `ToolCallingLayer`, `ResourceManager`, `PydanticAIExecutionAgent`, `VerifierAgent` | Runtime DI (`__init__`) | `orchestration/scheduling/scheduler.py:92-98` |
| `DeterministicScheduler` | `1` → `0..1` | `TaskStateStore` | Runtime DI (`_task_store`) | `orchestration/scheduling/scheduler.py:92-98` |
| `ToolCallingLayer` | `1` → `1` | `ToolRegistry`, `PermissionManager`, `ResourceManager`, `DesktopFocusManager` | Runtime DI (`__init__`) | `execution/tools/calling_layer.py:153-160` |
| `ToolCallingLayer` | `1` → `0..1` | `ApprovalManager`, `CapabilitySigner`, `TaskStateStore` | Runtime DI (`__init__`) | `execution/tools/calling_layer.py:153-160` |
| `DesktopFocusManager` | `1` → `1` | `ResourceManager` | Runtime DI / singleton | `execution/resources/desktop_focus.py:36` |
| `MainAgent`, `PydanticAIPlannerAgent`, `PydanticAIExecutionAgent` | `1` → `0..1` | `BoundedAgentCallRunner` | Runtime DI (`_call_runner`) | `agents/main_agent.py:375`; `planner_agent.py:138`; `execution_agent.py:149` |
| `MainAgent`, `PydanticAIPlannerAgent` | `1` → `1` | `SamGatewayModel` (default when `model=None`) | Runtime DI (`self.model`) | `agents/main_agent.py:386`; `planner_agent.py:146` |
| `PydanticAIExecutionAgent` | `1` → `0..1` | `ToolRegistry`, `ToolCallingLayer`, `IModelResourceManager` | Runtime DI | `agents/execution_agent.py:149-179` |
| `VerifierAgent` | `1` → `1` | `VerificationRegistry` | Runtime DI / singleton default | `agents/verifier_agent.py:101-112` |
| `UnifiedInputPipeline` | `1` → `1` | `Orchestrator`, `MainAgent`, `TaskStateStore`, `ApprovalManager` | Runtime DI (`__init__`, lazy getter fallback) | `interaction/input_pipeline.py:101-140` |
| `MemoryService` | `1` → `1` | `AuthoritativeMemoryStore`, `MemoryVectorStore`, `HybridRetriever`, `DefaultEmbeddingProvider`, `MemoryPolicy` | Runtime DI | `memory/service/memory_service.py` |
| `WebSocketConnectionManager` | `1` → `0..1` | `EventBus` (`_subscribed_bus`, wildcard `"*"` subscriber) | Runtime attach/detach | `server/ws.py:76-78,98-105` |
| `PythonBackendManager` (Rust) | `1` → `0..1` | `std::process::Child` (`sam-backend` Python process) | Runtime spawn/kill | `src-tauri/src/backend.rs` |

---

## 4. Associations & Runtime Callback Wiring (`-->`)

- **`ApprovalManager` → `ToolRegistry` (via callback):** `build_runtime()` calls `approval_manager.set_tool_defaults_resolver(build_tool_defaults_resolver(tool_registry))` so `security/` never imports `execution/` (`bootstrap/composition.py:345,356`).
- **`SafetyController` → operational revokers (via 6 callbacks):** `build_runtime()` registers callbacks for task cancellation, approval revocation, perception revocation, virtual cursor hiding, and held-input release (`bootstrap/composition.py:443-450`).
- **`TTSRuntime` → `WebSocketConnectionManager` (via callback):** `ws_manager._register_audio_egress()` registers `has_active_clients`, `send_tts_audio_sync`, and `cancel_tts_audio_sync` via `register_audio_egress_handler()` so `interaction/voice/tts.py` never imports `server.ws` (`server/ws.py:86-96`; `interaction/voice/tts.py:42`).
- **`DesktopContextManager` → `PerceptionService` (subscription):** `bootstrap/composition.py` subscribes `perception_service.on_desktop_context_update` when `not isolated`.
- **`ConfirmationManager` → `ApprovalManager`:** delegates confirmation creation and verification to durable `ApprovalManager` (`interaction/pending/confirmation_manager.py:63,134`).
- **`SessionManager` → `LayeredMemoryManager`:** restores last 20 turns and persists conversation turns (`interaction/sessions/manager.py:80,110`).
- **`EpisodicMemoryManager` → `ProjectTracker` (via callback):** `AssistantManager` registers `project_tracker` resolver (`services/assistant_manager.py:49-55`).
- **`Frontend App.tsx` → `webSocketService` / `api.ts` / `AudioInputManager` / `AudioPlaybackManager`:** HTTP REST + `WS /ws` (text JSON + binary `SAM1`/`SAM2`).
- **`Tauri lib.rs` → `PythonBackendManager`:** manages backend subprocess lifecycle and exposes `get_backend_port` / `get_session_token` IPC commands to `tauriBridge.ts`.

---

## 5. Dependency Relationships (`..>`) — Per-Call / Local / Factory / Global Lookups

> These are **not** durable fields; modeling them as composition would be UML-incorrect.

| Source | Target | Expression / Reason | Evidence |
|---|---|---|---|
| `Orchestrator.plan_task_graph` | `Planner`, `PlanValidator` | Instantiated per planning call | `orchestration/orchestrator.py:878-882` |
| `Orchestrator._build_corrective_replan` | `Planner`, `PlanValidator` | Instantiated per replan call | `orchestration/orchestrator.py:628-631` |
| `PydanticAIExecutionAgent.execute_step` | `AgentHarness` | Instantiated per assigned step | `agents/execution_agent.py:867-870` |
| `PydanticAIExecutionAgent._select_tool_via_model` | `pydantic_ai.Agent` | Instantiated per tool-selection call | `agents/execution_agent.py:454` |
| `TaskCancellationCoordinator.modify_task` / `replan_task` | `PlanModificationCoordinator` | Freshly instantiated per call *(anomaly: bypasses `Orchestrator._modification_coordinator`)* | `orchestration/lifecycle/cancellation_coordinator.py:309,331` |
| `Task.transition_to` | `TaskStateStore` | Lazy global lookup `TaskStateStore.get_instance()` | `orchestration/task_graph/task.py:130-139` |
| `ToolCallingLayer` | `ConfirmationManager`, `SafetyController`, `ApprovalManager`, `CapabilitySigner` | Lazy fallback lookups inside methods when not injected | `execution/tools/calling_layer.py` |
| `ToolCallingLayer.execute_action` | `SecurityAuditLedger` / `TaskStateStore` | Attempt/capability/invoking/finalization writes | `execution/tools/calling_layer.py` |
| `execution/native_input.py` | `SafetyController` | Global lookup in `_assert_safe_to_dispatch()` | `execution/native_input.py:122-129` |
| `bootstrap/capabilities.py` | All `capabilities/*` tools & verifiers | Factory registration hooks (`register_tool_registry_factory`, `register_builtin_verifier_loader`) | `bootstrap/capabilities.py:225-226` |
| `server/router.py:read_file_content` | `FileReadTool` | Direct instantiation & `.execute()` bypassing `ToolCallingLayer` | `server/router.py:577-617` |
| `SamGatewayModel.request` | `providers.llm.gateway` | Dispatches through `_BoundedDaemonExecutor` + cooldown checks | `providers/llm/pydantic_ai_adapter.py:345-498` |
| `VisionManager.analyze_recent_observation` | `PerceptionService` | Read-only observation query respecting `CancellationToken` & emergency stop | `core/vision_manager.py:490` |

---

## 6. Key Multiplicity Summary (Evidence-Backed Only)

- `AppRuntime 1 *-- 1 Orchestrator`, `1 *-- 1 DeterministicScheduler`, `1 *-- 1 ToolCallingLayer`, `1 *-- 1 UnifiedInputPipeline`
- `Orchestrator 1 *-- 1 OutcomeEvaluationService`, `1 *-- 1 ApprovalResumptionCoordinator`, `1 *-- 1 TaskCancellationCoordinator`, `1 *-- 1 TaskContextController`, `1 *-- 1 PlanModificationCoordinator`, `1 *-- 1 DurableQueueRecoveryService`
- `DeterministicScheduler 1 *-- 0..* TaskGraph`, `1 *-- 0..* Task`, `1 *-- 4 WorkerStatus` (default `max_workers=4`)
- `TaskGraph 1 *-- 0..* Task`
- `ToolRegistry 1 *-- 0..* BaseTool`
- `VerificationRegistry 1 *-- 0..* BaseVerifier`
- `ResourceManager 1 *-- 0..* ResourceLock`, `1 *-- 0..* ResourceGrant`
- `PlanProposalContract 1 *-- 0..* StepPlanContract`
- `canonical_tasks 1 -- 0..* task_plans` (at most 1 with `is_active = 1` via partial unique index)
- `tasks 1 -- 0..* task_executions` (`ON DELETE CASCADE`)
- `trusted_approvals 1 -- 0..1 execution_attempts` (`approval_id UNIQUE`, `ON DELETE RESTRICT`)
- `projects 1 -- 0..* project_tasks` (`ON DELETE CASCADE`, **unenforced** while `MemoryManager` sets `foreign_keys=False`)
