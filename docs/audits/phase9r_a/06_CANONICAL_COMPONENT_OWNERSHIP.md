# SAM — Phase 9R-A Canonical Component Ownership
## Audit Date: 2026-11-25

---

## 1. Agent Inventory

### Active Production Agents

| Agent | File | LOC | Role | PydanticAI? | Status |
|---|---|---|---|---|---|
| **MainAgent** | `execution/agents/main_agent.py` | 782 | Intent classification and routing | YES | ACTIVE_PRODUCTION |
| **PlannerAgent** | `execution/agents/planner_agent.py` | 221 | Task graph planning (IPlanner) | YES | ACTIVE_PRODUCTION |
| **ExecutionAgent** | `execution/agents/execution_agent.py` | 1,016 | Step execution (IExecutionAgent) | YES | ACTIVE_PRODUCTION |
| **VerifierAgent** | `execution/agents/verifier_agent.py` | 1,032 | Outcome verification (IVerifier) | YES | ACTIVE_PRODUCTION |

### Legacy / Overlapping Agents

| Agent | File | LOC | Role | Status |
|---|---|---|---|---|
| **ExecutiveAgent** | `core/executive_agent.py` | 3,012 | Old orchestrator/goal runner | **LEGACY** — predates V2 |
| **SamHarness** | `core/harness/harness.py` | 284 | Old execution harness | **LEGACY** — predates AgentHarness |
| **Coordinator** (V2) | `core/coordinator/coordinator.py` | 436 | V2 coordinator | ACTIVE — but role overlaps Orchestrator |

### Agent Architecture Invariants (from source)

1. **MainAgent**: 3-layer decision pipeline (deterministic fast-path → PydanticAI classification → validation). Never executes tools. Intent decision ≠ execution authorization.
2. **PlannerAgent**: IPlanner interface. Strictly read-only. Never invokes tools.
3. **ExecutionAgent**: IExecutionAgent interface. Drives execution via ToolCallingLayer.
4. **VerifierAgent**: IVerifier interface. Never mutates application state.

### Agent Ownership Matrix

| Responsibility | Owner | Secondary |
|---|---|---|
| Intent classification | MainAgent | fast_router (deterministic pre-pass) |
| Conversation routing | MainAgent → ConversationManager | — |
| Task planning | PlannerAgent | core/planner/ |
| Task graph execution | ExecutionAgent | AgentHarness |
| Outcome verification | VerifierAgent | — |
| Goal coordination (legacy) | ExecutiveAgent | SUPERSEDED by Orchestrator |

---

## 2. Orchestration Inventory

### Production Orchestrator

| Component | File | LOC | Role | Status |
|---|---|---|---|---|
| **Orchestrator** | `core/orchestrator.py` | 2,700 | Central decision point for all inputs | **ACTIVE_PRODUCTION** |

**Orchestrator responsibilities:**
- Task admission (idempotent, durable)
- Plan lifecycle management (QUEUED → PLANNING → RUNNING → VERIFYING → COMPLETED)
- Recovery of durable queue on startup
- Approval resumption for WAITING_FOR_USER tasks
- Cancellation authority
- Delegation to PlannerAgent, DeterministicScheduler, Orchestrator callback

### Legacy Orchestrators (Competing Authority Risk)

| Component | File | LOC | Role | Reachable from Production? | Status |
|---|---|---|---|---|---|
| **ExecutiveAgent** | `core/executive_agent.py` | 3,012 | Old goal scheduler | **YES** — imported by `services/action_executor.py` | **LEGACY** |
| **TaskScheduler** (old) | `core/task_scheduler.py` | 1,772 | Old resource-aware scheduler | **YES** — imported by `core/harness/harness.py` | **LEGACY** |
| **SamHarness** | `core/harness/harness.py` | 284 | Old execution harness | UNKNOWN | **LEGACY** |
| **Coordinator** | `core/coordinator/coordinator.py` | 436 | V2 coordinator (partial) | UNKNOWN | REVIEW_REQUIRED |

> [!WARNING] `core/executive_agent.py` (3,012 LOC) is imported by `services/action_executor.py`. If `ActionExecutor` is still on the production path, the legacy ExecutiveAgent may still be reachable. This is a **competing execution authority** — a critical architectural risk.

---

## 3. Scheduler Inventory

| Component | File | LOC | Interface | Status |
|---|---|---|---|---|
| **DeterministicScheduler** | `core/scheduler/scheduler.py` | 1,601 | IScheduler | **ACTIVE** — used by Orchestrator |
| **TaskScheduler** (legacy) | `core/task_scheduler.py` | 1,772 | None (standalone) | **LEGACY** — used by legacy harness |

**DeterministicScheduler responsibilities:**
- DAG dependency resolution
- ResourceManager lock acquisition
- Concurrent worker dispatch (ThreadPoolExecutor)
- Cooperative cancellation
- Confirmation gating (WAITING_FOR_CONFIRMATION state)
- GraphExecutionResult synthesis

**Legacy TaskScheduler (core/task_scheduler.py):**
- Pre-V2 resource-aware scheduler
- Has its own `Task`, `TaskStatus`, `TaskPriority` enums (duplicates `core/task_graph/`)
- Uses thread pools and resource locks
- Should NOT be in production use — DeterministicScheduler is canonical

---

## 4. Single Source of Truth Matrix

| Responsibility | Canonical Owner | Other Writers | Duplicate/Conflict? |
|---|---|---|---|
| **User input ingestion** | `UnifiedInputPipeline` | `AssistantManager._run_loop()` (direct submit) | PARTIAL — two submit paths |
| **Conversation history** | `server/ws.py:WebSocketConnectionManager._conversation_history` | None | UNIQUE |
| **Session state** | `core/session/manager.py` | AssistantManager (conversation_mode) | CONFLICTED |
| **Intent classification** | `MainAgent` | `Orchestrator.process_turn()` (legacy path) | CONFLICTED |
| **Task admission** | `Orchestrator.submit_task()` | `TaskScheduler.enqueue()` (legacy) | CONFLICTED |
| **Task identity (task_id)** | `TaskStateStore` | `Orchestrator._plan_and_schedule()` | OK |
| **Plan identity** | `TaskStateStore.save_task_plan()` | None | UNIQUE |
| **Canonical task state** | `TaskStateStore.transition_canonical_task()` | Multiple writers | REVIEW_REQUIRED |
| **Scheduler dispatch** | `DeterministicScheduler` | `TaskScheduler` (legacy) | **CONFLICTED** |
| **Execution attempt** | `security/approval_manager.py` | `TaskStateStore` | SHARED (intentional) |
| **Task lifecycle** | `TaskStateStore` | None | UNIQUE |
| **Cancellation** | `Orchestrator.cancel_task()` + `CancellationToken` | `AssistantManager._consumer_loop()` | OK |
| **Approval lifecycle** | `security/approval_manager.py` | `TaskStateStore` (shared schema) | INTENTIONAL per ADR 3 |
| **Capability issuance** | `security/capability.py` (CapabilitySigner) | None | UNIQUE |
| **Permission policy** | `security/permission_manager.py` | None | UNIQUE |
| **Tool definition** | `execution/tools/registry.py` (ToolRegistry) | None | UNIQUE |
| **Tool registration** | `execution/tools/builtins.py` | None | UNIQUE |
| **Verification** | `VerifierAgent` + `execution/verification/registry.py` | None | UNIQUE |
| **Database schema migration** | `TaskStateStore._bootstrap()` | `ApprovalManager._bootstrap()` | **SPLIT** — both manage tables in same DB |
| **Event emission** | `core/events.py:emit_event()` + `core/event_bus.py` | Multiple | DUAL SYSTEM (see note) |
| **Frontend state** | React state in `App.tsx` | None | UNIQUE |
| **Voice playback state** | `AudioPlaybackManager.ts` (frontend) | None | UNIQUE |
| **Model/provider config** | `config/models_config.json` + `config/settings.py` | None | UNIQUE |

### Critical Conflict: Database Schema Ownership

Both `TaskStateStore` and `ApprovalManager` initialize (bootstrap) tables in `database/memory.db`:
- `TaskStateStore._bootstrap()` creates: `canonical_tasks`, `task_lifecycle_events`, `task_plans`, `execution_attempts`
- `ApprovalManager._bootstrap()` creates: `trusted_approvals`, `execution_attempts` (also!)

The `execution_attempts` table appears to be shared between both. Per Phase 9D, this overlap is **intentional** (atomic approval/attempt binding per ADR 3), but it means two classes own schema for overlapping tables.

### Critical Issue: Dual Event System

SAM has TWO overlapping event systems:
1. **`core/events.py:emit_event()`** — simple function, stores state dict, fires to WebSocket
2. **`core/event_bus.py:EventBus`** — subscriber pattern, used by AssistantManager and ws.py

Both are subscribed by `ws.py` and `AssistantManager`. This creates potential for duplicate events or missed events.

---

## 5. Persistence Ownership

| Store | Owner Class | File | Tables | Status |
|---|---|---|---|---|
| `database/memory.db` | TaskStateStore | `core/task_state_store.py` | canonical_tasks, task_lifecycle_events, task_plans, execution_attempts | ACTIVE |
| `database/memory.db` | ApprovalManager | `security/approval_manager.py` | trusted_approvals, execution_attempts (shared) | ACTIVE |
| `database/memory.db` | Memory subsystem | `memory/` | episodic memories, vector embeddings | ACTIVE |
| ChromaDB | MemoryManager | `memory/` | Vector embeddings | ACTIVE |

---

## 6. Voice Architecture Ownership

| Component | Owner | Thread | Status |
|---|---|---|---|
| Microphone (backend) | `AudioInputRuntime` | AudioInputThread | ACTIVE (backend path) |
| Microphone (frontend) | `AudioInputManager.ts` | Web AudioContext | ACTIVE (frontend path) |
| Wake word detection | `WakeWordService` + `WakeWordSupervisor` | WakeWordThread | ACTIVE |
| VAD | `ConversationSession` | Background | ACTIVE |
| STT | `STTProvider` (Faster-Whisper/OpenVINO) | Via pipeline | ACTIVE |
| TTS (Kokoro) | `TTSRuntime` | TTSThread | ACTIVE |
| Audio playback (frontend) | `AudioPlaybackManager.ts` | Web AudioContext | ACTIVE |
| Audio ingress (backend) | `server/audio_ingress.py` | Uvicorn async | ACTIVE |

> [!WARNING] The microphone ownership is split: for `LOCAL` pipeline, `AudioInputRuntime` is the backend owner. For the frontend-owned architecture (new Tauri approach), `AudioInputManager.ts` captures audio in the browser and streams it. Both paths appear active for different configurations, creating a dual ownership risk.
