# SAM V2 — ARCHITECTURE & IMPLEMENTATION CONTRACT

**Document Status:** FROZEN & RATIFIED (PHASE 0)  
**Target Runtime:** Event-Driven Multi-Agent Orchestration Runtime  
**Primary Target:** Windows Desktop AI Assistant  
**Governing Principle:** LLMs propose decisions; deterministic Python code owns scheduling, resource locking, permissions, and tool execution.

---

## 1. ARCHITECTURE LAYERS & RESPONSIBILITIES

```text
┌───────────────────────────────────────────────────────────────────────────────────┐
│ 1. User Interaction Layer (Microphone, Text GUI, Terminal, System Tray)          │
├───────────────────────────────────────────────────────────────────────────────────┤
│ 2. Continuous Session Manager (Global Conversation State, Active Tasks, Context)  │
├───────────────────────────────────────────────────────────────────────────────────┤
│ 3. Fast Router (Qwen3-1.7B-int4-ov / Sub-ms Deterministic Intent Parser)          │
├───────────────────────────────────┬───────────────────────────────────────────────┤
│ Direct Fast Path (Sub-100ms)      │ 4. Coordinator Agent (Task Graph Synthesis)   │
│ (Single-intent instant dispatch)  │ 5. Planner Agent (Heavy Qwen2.5-VL-7B)        │
├───────────────────────────────────┴───────────────────────────────────────────────┤
│ 8. Task Graph / DAG Engine (Nodes, Edges, Dependency Resolution)                  │
├───────────────────────────────────────────────────────────────────────────────────┤
│ 9. Deterministic Python Scheduler (Worker Pool, Readiness, Ordering, Dispatch)   │
├───────────────────────────────────┬───────────────────────────────────────────────┤
│ 10. Resource Manager              │ 11. Model Resource Manager                    │
│ (Named Application / OS Locks)    │ (Priority Queues, Local GPU/CPU Arbitration)  │
├───────────────────────────────────┴───────────────────────────────────────────────┤
│ 6. Execution Agent (Ephemeral Task Worker)                                        │
├───────────────────────────────────────────────────────────────────────────────────┤
│ 12. Tool Calling Layer (Idempotency, Param Normalization, Cancellation Checks)     │
├───────────────────────────────────────────────────────────────────────────────────┤
│ 13. Tool Registry (Domain Tool Contracts: WhatsApp, Browser, Spotify, Files, etc.)│
├───────────────────────────────────────────────────────────────────────────────────┤
│ 14. Permission Engine (SAFE, CONFIRMATION_REQUIRED, DANGEROUS)                    │
├───────────────────────────────────────────────────────────────────────────────────┤
│ 15. Automation Layer (Tier 1: Native → Tier 2: App → Tier 3: UIA → Tier 4: Vision)│
├───────────────────────────────────────────────────────────────────────────────────┤
│ 7. Verifier Agent & 16. Verification Layer (Deterministic State Invariant Checks) │
├───────────────────────────────────────────────────────────────────────────────────┤
│ 17. Event Bus (Pub/Sub Event Backbone, Tracing, Metrics, Telemetry)               │
├───────────────────────────────────────────────────────────────────────────────────┤
│ 18. Streaming Response Layer (Non-blocking Response Synthesizer & Token Streamer) │
├───────────────────────────────────────────────────────────────────────────────────┤
│ 19. Memory Layer (L1: Working Memory, L2: SQLite WAL, L3: Async Episodic/Vector) │
├───────────────────────────────────────────────────────────────────────────────────┤
│ 20. Observability Layer (End-to-end Request Tracing, Latency Breakdown)          │
├───────────────────────────────────────────────────────────────────────────────────┤
│ 21. Voice Runtime (PROTECTED: P0.24 AudioRuntime, WASAPI 48kHz Stereo, Kokoro TTS)│
├───────────────────────────────────────────────────────────────────────────────────┤
│ 22. UI Layer (PySide6 SamMainWindow, SamControlCenter, UIEventBridge Signals)     │
└───────────────────────────────────────────────────────────────────────────────────┘
```

### Layer Specifications

#### 1. User Interaction Layer
- **Responsibility:** Captures raw user input across voice audio streams, Desktop GUI text inputs, terminal console inputs, and OS hotkeys.
- **Inputs:** Physical microphone frames (16 kHz mono), Qt GUI signals, stdin characters.
- **Outputs:** Standardized `UserInputEvent` containing `request_id`, `source`, `text` / `pcm_data`, `timestamp`.
- **Allowed Dependencies:** `speech.input_event`, `voice_runtime.runtime_state`.
- **Forbidden Dependencies:** `ExecutiveAgent`, `ActionExecutor`, `AutomationLayer`, `ModelResourceManager`.
- **Thread/Process:** Dedicated `WakeDetectorThread` (background audio) + Qt Main Event Loop.
- **Failure Behavior:** Drops empty/noise buffers without interrupting active system state.

#### 2. Continuous Session Manager
- **Responsibility:** Manages the long-lived user session, turn sequences, active task states, entity references, and conversational continuity while tasks execute concurrently.
- **Inputs:** `UserInputEvent`, `TaskStatusUpdateEvent`, `InterruptionEvent`.
- **Outputs:** `SessionContext`, scoped `TurnContext`, scoped `TaskContext`, conversational streaming events.
- **Allowed Dependencies:** `core.context`, `core.cancellation`, `core.events`, `core.session`.
- **Forbidden Dependencies:** Native OS automation APIs, direct Win32 GUI APIs, direct PyAutoGUI.
- **Thread/Process:** Thread-safe state container accessible from all worker threads.
- **Failure Behavior:** Falls back to global conversation context if task-scoped context is corrupt.

#### 3. Fast Router
- **Responsibility:** Sub-millisecond direct command classification, multi-intent extraction, and fast-path vs complex-path routing using regex fast-path + `Qwen3-1.7B-int4-ov`.
- **Inputs:** Raw user utterance text, `SessionContext`.
- **Outputs:** `RoutingDecision` (`is_batch: bool`, `intents: List[Intent]`, `path: FAST | COMPLEX`, `suggested_tools: List[str]`).
- **Allowed Dependencies:** `core.fast_router`, `models.fast`, `models.resource_manager`.
- **Forbidden Dependencies:** `HeavyLocalRuntime` (7B), `AutomationLayer`, `ToolCallingLayer`.
- **Thread/Process:** Worker thread managed by scheduler or interactive input thread.
- **Failure Behavior:** If fast model fails, routes to `CoordinatorAgent` / `COMPLEX` path.

#### 4. Coordinator Agent
- **Responsibility:** High-level logical role coordinating multi-intent goals, instantiating Task Graphs, synthesizing multi-task results, requesting replanning, and generating final spoken updates.
- **Inputs:** User request, `SessionContext`, `RoutingDecision`, `TaskResultEvents`.
- **Outputs:** `TaskGraph` (DAG), replanning directives, final user response structure.
- **Allowed Dependencies:** `core.task_graph`, `agents.planner_agent`, `core.events`, `models.resource_manager`.
- **Forbidden Dependencies:** Direct tool execution, OS automation, direct resource lock ownership.
- **Thread/Process:** Ephemeral task-coordinating logical role executed in worker threads.
- **Failure Behavior:** On synthesis error, surfaces structured partial execution results to the user.

#### 5. Planner Agent
- **Responsibility:** Decomposes complex, ambiguous, or multi-step goals into concrete `TaskNode` definitions with declared dependencies and resource requirements using `Qwen2.5-VL-7B-int4`.
- **Inputs:** Goal text, desktop context summary, visual scene summary (if screen-dependent).
- **Outputs:** Array of structured `TaskNode` declarations with dependency edges.
- **Allowed Dependencies:** `models.heavy`, `models.resource_manager`, `core.task_graph`.
- **Forbidden Dependencies:** Tool execution, system mutation, direct resource locking.
- **Thread/Process:** Ephemeral worker invoked strictly on demand via `ModelResourceManager`.
- **Failure Behavior:** Emits `PLANNING_FAILED` with structured reason; triggers user clarification if ambiguous.

#### 6. Execution Agent
- **Responsibility:** Ephemeral worker assigned to an individual ready task node. Prepares tool arguments, resolves parameters against task context, and invokes the `ToolCallingLayer`.
- **Inputs:** Single `TaskNode`, scoped `TaskContext`.
- **Outputs:** `ToolCallRequest`, formatted task status update.
- **Allowed Dependencies:** `tools.registry`, `core.context`, `core.cancellation`.
- **Forbidden Dependencies:** Direct automation calls, bypassing `ToolCallingLayer`, bypassing `PermissionEngine`.
- **Thread/Process:** Executed inside a `SchedulerWorkerThread`.
- **Failure Behavior:** Catches tool execution failures and updates `TaskNode.status = FAILED` with error details.

#### 7. Verifier Agent & Verification Layer
- **Responsibility:** Deterministically evaluates post-execution state against expected invariants (window titles, process IDs, URLs, chat logs, filesystem entries).
- **Inputs:** `ToolCallResult`, expected verification schema, target application context.
- **Outputs:** `VerificationResult` (`verified: bool`, `verification_status: str`, `evidence: Dict[str, Any]`).
- **Allowed Dependencies:** Deterministic inspection tools (Win32 queries, DOM state, file checks).
- **Forbidden Dependencies:** Silent state mutations, generative re-execution of side-effecting actions.
- **Thread/Process:** Runs immediately following tool execution inside the task worker thread.
- **Failure Behavior:** Returns `VERIFICATION_UNAVAILABLE` or `VERIFICATION_FAILED` without asserting execution failure.

#### 8. Task Graph / DAG Engine
- **Responsibility:** Pure data structure representing tasks (nodes) and prerequisite relationships (directed edges). Evaluates cycle freedom, topological ordering, and dynamic node readiness.
- **Inputs:** `TaskNode` definitions, dependency declarations.
- **Outputs:** Graph topology, ready task set, blocked task set, failure impact subgraphs.
- **Allowed Dependencies:** Standard Python data structures (`dataclasses`, `typing`).
- **Forbidden Dependencies:** Threading, network, I/O, LLM models.
- **Thread/Process:** Pure in-memory deterministic object.
- **Failure Behavior:** Raises `CyclicDependencyError` or `InvalidGraphError` during compilation.

#### 9. Deterministic Python Scheduler
- **Responsibility:** SOLE owner of task execution scheduling. Evaluates ready nodes, requests resource locks from `ResourceManager`, dispatches execution to worker threads, and propagates completion/cancellation.
- **Inputs:** `TaskGraph`, resource availability notifications, completion events.
- **Outputs:** Dispatched tasks to thread workers, lifecycle events emitted to `EventBus`.
- **Allowed Dependencies:** `core.task_graph`, `core.resources`, `core.events`, `core.cancellation`.
- **Forbidden Dependencies:** LLM inference calls, direct OS automation.
- **Thread/Process:** Master scheduler thread + bounded thread pool (`SchedulerWorkerPool`).
- **Failure Behavior:** If a dependency fails, marks dependent downstream tasks as `SKIPPED` / `BLOCKED`.

#### 10. Resource Manager
- **Responsibility:** SOLE owner of system resource locking. Manages named exclusive and shared locks, prevents deadlocks via canonical acquisition ordering, and tracks lock ownership.
- **Inputs:** Resource lock requests (`resource_id`, `lock_type`, `task_id`, `timeout`).
- **Outputs:** `ResourceGrant` or timeout exception.
- **Allowed Dependencies:** `threading.RLock`, `core.cancellation`.
- **Forbidden Dependencies:** Agent reasoning, scheduler logic, tool implementations.
- **Thread/Process:** Thread-safe singleton.
- **Failure Behavior:** Releases all acquired locks for a task if acquisition fails or times out.

#### 11. Model Resource Manager
- **Responsibility:** Arbitrates local GPU/CPU compute between `FastLocalRuntime` (1.7B), `HeavyLocalRuntime` (7B), and cloud fallbacks. Enforces priority queueing and prevents VRAM exhaustion.
- **Inputs:** `ModelInferenceRequest` (`tier`, `prompt`, `priority`, `cancellation_token`).
- **Outputs:** Model output stream / text result.
- **Allowed Dependencies:** `models.fast`, `models.heavy`, `ai.gateway`.
- **Forbidden Dependencies:** Automation APIs, UI widgets.
- **Thread/Process:** Thread-safe arbitration queue with priority dispatch.
- **Failure Behavior:** Gracefully degrades to cloud fallback or surfaces model exhaustion error.

#### 12. Tool Calling Layer
- **Responsibility:** Enforces tool execution boundaries, checks permission levels via `PermissionEngine`, attaches idempotency keys, manages step timeouts, and handles cancellation tokens.
- **Inputs:** `ToolCallRequest` (`tool_name`, `arguments`, `task_id`, `idempotency_key`).
- **Outputs:** Standardized `ActionResult`.
- **Allowed Dependencies:** `tools.registry`, `core.permissions`, `core.cancellation`, `core.models`.
- **Forbidden Dependencies:** Direct LLM calls, scheduler loop manipulation.
- **Thread/Process:** Runs synchronously inside the task worker thread.
- **Failure Behavior:** Returns `ActionResult(success=False, error_type=...)` on permission rejection or exception.

#### 13. Tool Registry
- **Responsibility:** Central registry of all declared system tools with strict Pydantic/dataclass argument schemas, required resource declarations, permission defaults, and idempotency flags.
- **Inputs:** Tool registrations.
- **Outputs:** Resolved `Tool` instances, schema metadata for fast/heavy models.
- **Allowed Dependencies:** Tool interface definitions.
- **Forbidden Dependencies:** Runtime automation logic.
- **Thread/Process:** Static registry initialized at application boot.
- **Failure Behavior:** Rejects tools missing required metadata or schema validation.

#### 14. Permission Engine
- **Responsibility:** Evaluates security risk (`SAFE`, `CONFIRMATION_REQUIRED`, `DANGEROUS`) for every tool call before execution occurs. Integrates with `ConfirmationManager`.
- **Inputs:** Tool name, normalized arguments, target entities.
- **Outputs:** `PermissionResult` (`is_allowed`, `risk_level`, `requires_user_confirmation`, `reason`).
- **Allowed Dependencies:** `security.permission_manager`, `core.confirmation_manager`.
- **Forbidden Dependencies:** Automation execution, UI drawing code.
- **Thread/Process:** Synchronous evaluation called by `ToolCallingLayer`.
- **Failure Behavior:** Defaults to `DANGEROUS` / `CONFIRMATION_REQUIRED` for any unrecognized action.

#### 15. Automation Layer
- **Responsibility:** Low-level OS and application manipulation following the 5-tier deterministic hierarchy (Native Win32 → App-specific / DevTools → UIA → Vision Grounding → Coordinate Fallback).
- **Inputs:** Concrete action parameters.
- **Outputs:** Raw execution outcomes (status code, handle, UI element reference).
- **Allowed Dependencies:** `pywinauto`, `win32gui`, `ctypes`, `scipy`, `vision.grounding`.
- **Forbidden Dependencies:** `TaskScheduler`, `CoordinatorAgent`, `SessionManager`.
- **Thread/Process:** Executed on task worker thread holding the required resource lock.
- **Failure Behavior:** Raises typed exceptions (`ElementNotFoundError`, `WindowNotFoundError`) enabling fallback.

#### 16. Verification Layer
- **Responsibility:** Executes domain-specific deterministic checks to confirm action effects without side-effect re-execution.
- **Inputs:** Action metadata, target application handle/URL/path.
- **Outputs:** Structured `ActionResult` with verification fields populated.
- **Allowed Dependencies:** Read-only inspection APIs (`win32gui.GetWindowText`, `psutil`, `os.path.exists`).
- **Forbidden Dependencies:** State-mutating automation APIs.
- **Thread/Process:** Worker thread.
- **Failure Behavior:** Marks verification as `UNAVAILABLE` rather than failing a successful execution.

#### 17. Event Bus
- **Responsibility:** Thread-safe central pub/sub event dispatcher routing state changes, task lifecycle events, telemetry, and observability metrics.
- **Inputs:** Typed system events (`event_type`, `payload`, `correlation_id`, `timestamp`).
- **Outputs:** Dispatches to registered subscribers (UI bridge, logger, observability tracer).
- **Allowed Dependencies:** `threading.Lock`.
- **Forbidden Dependencies:** Business logic, tool execution, model inference.
- **Thread/Process:** Synchronous callback dispatch within publishing thread.
- **Failure Behavior:** Logs subscriber exception and continues dispatching to remaining subscribers.

#### 18. Streaming Response Layer
- **Responsibility:** Synthesizes incremental user-facing responses, delivers text chunk streams to the UI, and enqueues completed sentence clauses to `TTSRuntime` without blocking execution.
- **Inputs:** Task progress events, intermediate results, Fast Model text streams.
- **Outputs:** Spoken audio queue items, UI text stream events.
- **Allowed Dependencies:** `core.events`, `voice_runtime.tts_runtime`.
- **Forbidden Dependencies:** OS automation, resource lock manipulation.
- **Thread/Process:** Dedicated response streaming worker.
- **Failure Behavior:** Emits text directly if audio synthesis queue is congested.

#### 19. Memory Layer
- **Responsibility:** Provides layered memory access: L1 (in-memory working context), L2 (SQLite WAL `database/memory.db`), L3 (asynchronous background episodic embeddings and daily summaries).
- **Inputs:** Context queries, memory storage records, session snapshots.
- **Outputs:** Retrieved entity records, user preferences, historical summaries.
- **Allowed Dependencies:** `sqlite3`, `threading`.
- **Forbidden Dependencies:** Direct automation calls; must NOT execute synchronous embedding models on the interactive path.
- **Thread/Process:** L1 synchronous; L2 WAL synchronous read / async queued write; L3 background worker.
- **Failure Behavior:** On database lock/failure, falls back to L1 working memory.

#### 20. Observability Layer
- **Responsibility:** Captures detailed end-to-end telemetry, latency breakdowns, request correlation IDs, and task execution traces across all layers.
- **Inputs:** Lifecycle events from `EventBus`.
- **Outputs:** Structured logs, trace spans, latency metrics reports.
- **Allowed Dependencies:** Logging frameworks, standard timing primitives.
- **Forbidden Dependencies:** Business logic mutation.
- **Thread/Process:** Non-blocking observer.
- **Failure Behavior:** Silently drops spans if logging buffers overflow.

#### 21. Voice Runtime (PROTECTED)
- **Responsibility:** Master hardware owner for speaker output (WASAPI 48 kHz stereo Realtek), Kokoro ONNX speech synthesis, and microphone stream capture.
- **Inputs:** Text strings to synthesize, physical audio streams.
- **Outputs:** Spoken physical audio, raw 16 kHz audio frames.
- **Allowed Dependencies:** `voice_runtime.audio_runtime`, `voice_runtime.audio_output`, `voice_runtime.tts_runtime`, `voice_runtime.speech_input_runtime`.
- **Forbidden Dependencies:** External agent schedulers, task graphs, tool implementations.
- **Thread/Process:** Dedicated real-time audio threads.
- **Failure Behavior:** Automatic WASAPI stream re-initialization on device disconnection.

#### 22. UI Layer
- **Responsibility:** PySide6 Desktop GUI (`SamMainWindow`) and Developer Terminal Console (`TerminalUI`). Subscribes to `UIEventBridge` Qt signals to present live task graphs, system telemetry, and visual waveforms.
- **Inputs:** `UIEventBridge` Qt signals, user keyboard/mouse input.
- **Outputs:** User commands routed into `UserInputEvent`.
- **Allowed Dependencies:** `PySide6.QtCore`, `PySide6.QtWidgets`, `ui.event_bridge`.
- **Forbidden Dependencies:** Direct automation calls, direct OS resource lock manipulation.
- **Thread/Process:** Windows Qt Main Thread.
- **Failure Behavior:** GUI crash does not terminate background headless assistant core.

---

## 2. AGENT ROLE CONTRACTS

| Agent Role | Model Tier | Lifecycle | Invocations | Primary Responsibility |
| :--- | :--- | :--- | :--- | :--- |
| **Coordinator Agent** | Fast (1.7B) / Logic | Ephemeral per turn | 1 per user turn | Request understanding, Task DAG construction, result merging, user response generation. |
| **Planner Agent** | Heavy (7B VL) | Ephemeral on-demand | 0 to 1 per complex goal | Deep task decomposition, ambiguity resolution, visual reasoning, recovery planning. |
| **Execution Agent** | None / Fast (1.7B) | Ephemeral per task node | 1 per task node | Tool argument normalization, tool invocation via `ToolCallingLayer`. |
| **Verifier Agent** | None / Deterministic | Ephemeral per task step | 1 per executed step | State invariant verification, execution result validation. |

### Role Permissions & Boundaries

#### A. Coordinator Agent
- **MAY:**
  - Ingest multi-intent requests and compile structured Task DAGs.
  - Evaluate whether a request requires the `Planner Agent`.
  - Receive task results from the `Scheduler` and synthesize combined user updates.
  - Trigger replanning if a recoverable task failure occurs.
- **MUST NOT:**
  - Directly execute automation (`pyautogui`, `subprocess`, Win32 API).
  - Acquire OS application resource locks.
  - Schedule worker threads directly (Scheduler responsibility).
  - Bypass the `ToolCallingLayer`.

#### B. Planner Agent
- **MAY:**
  - Decompose multi-step complex workflows into discrete `TaskNode` declarations.
  - Inspect screenshot context when visual reasoning is required.
  - Declare required tool names and resource locks for generated tasks.
- **MUST NOT:**
  - Execute any tool or perform side effects.
  - Acquire resource locks.
  - Communicate directly with external agents in free-form text.

#### C. Execution Agent
- **MAY:**
  - Extract arguments for designated tools from `TaskNode` parameters and `TaskContext`.
  - Invoke `ToolCallingLayer.call_tool()`.
  - Check `CancellationToken` before and during execution.
- **MUST NOT:**
  - Bypass `ToolRegistry` or `PermissionEngine`.
  - Directly execute OS/application code outside the designated tool.
  - Modify task dependencies or schedule other tasks.

#### D. Verifier Agent
- **MAY:**
  - Query application handles, window titles, URLs, process states, and filesystem entries.
  - Return `VerificationResult` (`OK`, `UNAVAILABLE`, `FAILED`).
- **MUST NOT:**
  - Mutate system state or re-execute side-effecting actions.
  - Mark a successful action as `FAILED` purely because verification was unavailable.
  - Trigger infinite replanning loops.

---

## 3. TASK CONTRACT

### Canonical Task Data Model

```python
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid
import threading
from typing import Optional, List, Dict, Any

class TaskPriority(int, Enum):
    USER_INTERRUPTION = 10
    USER_COMMAND      = 20
    ACTIVE_TASK       = 30
    RECOVERY          = 40
    BACKGROUND        = 50
    PROACTIVE         = 60
    MEMORY_EMBEDDING  = 70

class TaskStatus(str, Enum):
    RECEIVED                 = "RECEIVED"
    CLASSIFIED               = "CLASSIFIED"
    PLANNING                 = "PLANNING"
    READY                    = "READY"
    WAITING_FOR_DEPENDENCY   = "WAITING_FOR_DEPENDENCY"
    WAITING_FOR_RESOURCE     = "WAITING_FOR_RESOURCE"
    WAITING_FOR_CONFIRMATION = "WAITING_FOR_CONFIRMATION"
    EXECUTING                = "EXECUTING"
    VERIFYING                = "VERIFYING"
    COMPLETED                = "COMPLETED"
    FAILED                   = "FAILED"
    CANCELLED                = "CANCELLED"
    SKIPPED                  = "SKIPPED"
    AMBIGUOUS                = "AMBIGUOUS"
    TIMEOUT                  = "TIMEOUT"
    REJECTED                 = "REJECTED"

@dataclass
class Task:
    task_id: str = field(default_factory=lambda: f"task_{uuid.uuid4().hex[:8]}")
    parent_task_id: Optional[str] = None
    session_id: str = "default_session"
    turn_id: str = "default_turn"
    goal: str = ""
    task_type: str = "ACTION"  # ACTION | CHAT | COMPLEX
    priority: TaskPriority = TaskPriority.USER_COMMAND
    status: TaskStatus = TaskStatus.RECEIVED
    
    # Dependencies
    dependencies: List[str] = field(default_factory=list)  # Prerequisite task_ids
    dependents: List[str] = field(default_factory=list)    # Downstream task_ids
    
    # Execution & Tooling
    assigned_agent: str = "ExecutionAgent"
    tool_name: str = ""
    tool_arguments: Dict[str, Any] = field(default_factory=dict)
    required_resources: List[str] = field(default_factory=list)
    permission_level: str = "SAFE"  # SAFE | CONFIRMATION_REQUIRED | DANGEROUS
    
    # Control & Cancellation
    timeout: float = 30.0
    retry_policy: Dict[str, Any] = field(default_factory=lambda: {"max_retries": 1, "backoff_s": 1.0})
    cancellation_token: threading.Event = field(default_factory=threading.Event)
    idempotency_key: str = field(default_factory=lambda: f"idem_{uuid.uuid4().hex[:12]}")
    
    # Contexts & Results
    input_context: Dict[str, Any] = field(default_factory=dict)
    result: Optional[Dict[str, Any]] = None
    verification: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    error_type: Optional[str] = None
    
    # Timestamps
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    completed_at: Optional[float] = None
```

### Legal State Transitions

```text
               ┌───────────────┐
               │   RECEIVED    │
               └───────┬───────┘
                       │
                       ▼
               ┌───────────────┐
               │  CLASSIFIED   │
               └───────┬───────┘
                       │
           ┌───────────┴───────────┐
           ▼                       ▼
   ┌───────────────┐       ┌───────────────┐
   │   PLANNING    │       │     READY     │
   └───────┬───────┘       └───────┬───────┘
           │                       │
           ▼                       │
   ┌───────────────┐               │
   │   AMBIGUOUS   │               │
   └───────────────┘               │
           │                       │
           ▼                       ▼
   ┌───────────────────────────────────────┐
   │       WAITING_FOR_DEPENDENCY          │
   └──────────────────┬────────────────────┘
                      │
                      ▼
   ┌───────────────────────────────────────┐
   │        WAITING_FOR_RESOURCE           │
   └──────────────────┬────────────────────┘
                      │
                      ▼
   ┌───────────────────────────────────────┐
   │      WAITING_FOR_CONFIRMATION         │
   └──────────┬─────────────────┬──────────┘
              │                 │ User Rejects
              │ User Confirms   ▼
              │         ┌───────────────┐
              │         │   REJECTED    │
              │         └───────────────┘
              ▼
   ┌───────────────────────────────────────┐
   │               EXECUTING               │
   └──────────┬─────────────────┬──────────┘
              │                 │ Timeout / Error / Cancel
              │ Success         ▼
              │         ┌───────────────┬───────────────┐
              │         │    FAILED     │   CANCELLED   │
              │         └───────────────┴───────────────┘
              ▼
   ┌───────────────────────────────────────┐
   │               VERIFYING               │
   └──────────┬─────────────────┬──────────┘
              │ Verified / OK   │ Verify Failed
              ▼                 ▼
   ┌───────────────────┐ ┌───────────────┐
   │     COMPLETED     │ │    FAILED     │
   └───────────────────┘ └───────────────┘
```

**Single Owner Rule:** The **`Deterministic Python Scheduler`** is the SOLE component authorized to transition `Task.status`. Agents, tools, and verifiers return structured status descriptors to the scheduler, which applies the authoritative state transition.

---

## 4. TASK GRAPH / DAG CONTRACT

### Graph Invariants
1. **Acyclicity:** The `TaskGraph` MUST be a Directed Acyclic Graph. Cycles detected during compilation reject the plan with `CyclicDependencyError`.
2. **Determinism:** Dependency resolution is calculated via deterministic topological sort.
3. **Concurrency Eligibility:** Any task whose `dependencies` are in `COMPLETED` status and whose `required_resources` are granted MUST be dispatched immediately to the worker pool.
4. **Failure Propagation:**
   - If Task A fails and Task B depends on Task A (`A → B`), Task B transitions to `SKIPPED` with reason `"prerequisite_task_failed: Task A"`.
   - Independent Task C (`C` has no dependency on `A`) MUST CONTINUE execution unaffected.
5. **Cancellation Propagation:** Setting the DAG's root `CancellationToken` sets the token on all uncompleted nodes and cancels scheduled workers.

### Graph Example: Compound Batch Command
```text
User: "Open Spotify and play relaxing music, while opening my VS Code project and check Downloads folder."

[Fast Router / Coordinator DAG]:

   ┌── Node 1: spotify.open ─────────► Node 2: spotify.play("relaxing music")
   │   (Resource: spotify.controller)  (Resource: spotify.controller)
   │
   ├── Node 3: vscode.open_project("~/projects/sam")
   │   (Resource: vscode.workspace)
   │
   └── Node 4: files.list_directory("~/Downloads")
       (Resource: filesystem:~/Downloads)

Parallel Execution Bundles:
- Group 1 (Immediate): [Node 1, Node 3, Node 4] run concurrently across worker threads.
- Group 2 (Dependent): Node 2 executes the moment Node 1 reaches COMPLETED.
```

---

## 5. SCHEDULER OWNERSHIP

### Canonical Ownership Architecture
There is **EXACTLY ONE** execution scheduler in Sam V2: the **`DeterministicScheduler`** (`core/scheduler/`).

### Migration of Legacy Schedulers
1. **`ExecutiveAgent._execute_goal_loop_inner`:** Replaced by `SchedulerWorkerPool`.
2. **`TaskScheduler` (`core/task_scheduler.py`):** Replaced by `core/scheduler/deterministic_scheduler.py`.
3. **`WorkflowEngine` (`core/workflow_engine.py`):** Logic absorbed into `TaskGraph` topological dependency resolution.

### Scheduler Responsibilities vs Restrictions
- **Scheduler MUST:**
  - Poll ready DAG nodes.
  - Sort ready tasks by `TaskPriority` and creation time.
  - Request resource lock grants from `ResourceManager`.
  - Dispatch ready tasks to available worker threads in `SchedulerWorkerPool`.
  - Listen for worker completions, update task states, and evaluate newly unblocked dependencies.
  - Publish lifecycle events (`TASK_STARTED`, `TASK_COMPLETED`, `TASK_FAILED`, `TASK_CANCELLED`) to `EventBus`.
- **Scheduler MUST NOT:**
  - Make LLM inference calls or alter task logic.
  - Directly execute OS automation or manipulate windows.
  - Bypass `ResourceManager` to acquire locks directly.

---

## 6. RESOURCE MANAGEMENT CONTRACT

### Canonical Resource Identifier Schema

| Resource Identifier | Lock Type | Scope | Conflict Resolution |
| :--- | :--- | :--- | :--- |
| `whatsapp.session` | Exclusive | WhatsApp desktop window / automation | Serializes all WhatsApp operations |
| `spotify.controller` | Exclusive | Spotify playback & track selection | Serializes search and track playback |
| `browser.instance` | Shared | Browser process availability | Shared across independent tabs |
| `browser.tab:<id>` | Exclusive | Single browser tab / page interaction | Serializes operations on same tab |
| `vscode.workspace:<path>` | Exclusive | Specific workspace folder | Independent workspaces run parallel |
| `terminal.session:<id>` | Exclusive | Specific shell process | Independent sessions run parallel |
| `filesystem:<path>` | Read=Shared, Write=Exclusive | Target file or directory path | Multiple readers allowed; write serializes |
| `desktop.input` | Exclusive | Global physical mouse/keyboard focus | Serializes raw coordinate/UIA typing |
| `model.fast_local` | Exclusive | Resident Qwen3-1.7B-int4-ov engine | Queue-based fast arbitration |
| `model.heavy_local` | Exclusive | Resident Qwen2.5-VL-7B-int4 engine | Queue-based heavy arbitration |

### Deadlock Prevention via Canonical Lock Ordering
When a task requests multiple resources, locks MUST be acquired in **strict alphabetical order** by resource string:
```python
locks_to_acquire = sorted(task.required_resources)
for res_id in locks_to_acquire:
    lock = resource_manager.acquire(res_id, timeout=task.timeout)
```
Locks are released in **exact reverse order** in `finally` blocks upon task completion, cancellation, or failure.

---

## 7. MODEL RESOURCE MANAGER CONTRACT

### Architecture & Priority Arbitration

```text
                            ┌────────────────────────┐
                            │ Model Inference Request│
                            └───────────┬────────────┘
                                        │
                                        ▼
                     ┌───────────────────────────────────────┐
                     │         ModelResourceManager          │
                     │  - Fast Queue (Qwen3-1.7B-int4-ov)    │
                     │  - Heavy Queue (Qwen2.5-VL-7B-int4)   │
                     │  - Cloud Fallback Pool (Gemini)       │
                     └──────────────────┬────────────────────┘
                                        │
             ┌──────────────────────────┼──────────────────────────┐
             ▼                          ▼                          ▼
    [P0: User Interaction]     [P1: Active Task]        [P2: Background / Memory]
    - Transcript routing       - Tool arg extraction    - Daily summaries
    - Fast intent extraction   - Visual UI grounding    - Episodic embeddings
    - Streaming responses      - Recovery planning      - Proactive suggestions
```

### Rules of Model Coexistence
1. **Fast Model (`Qwen3-1.7B-int4-ov`):** Kept warm and resident on `AUTO`/`GPU`. Used for sub-100ms routing, intent extraction, lightweight chat, and response streaming.
2. **Heavy Model (`Qwen2.5-VL-7B-int4`):** Resident on `GPU`. Invoked strictly when complex planning, ambiguous recovery, or visual screenshot grounding is required.
3. **Queue Starvation Guard:** An active user command (`TaskPriority.USER_COMMAND`) preempts queued background memory/episodic indexing tasks.
4. **Future Batching Support:** The request queue accepts batched tokenization payloads without changing calling interfaces.

---

## 8. TOOL CALLING CONTRACT

### Strict Hard Boundary
```text
Agent / Worker
    │
    ▼ ToolCallRequest(tool_name, arguments, task_id, idempotency_key)
ToolCallingLayer
    │
    ├── 1. Schema Validation (ToolRegistry)
    ├── 2. Permission Evaluation (PermissionEngine)
    ├── 3. Resource Lock Verification (ResourceManager)
    ├── 4. Idempotency & Duplicate Check
    │
    ▼ VerifiedToolExecution
Target Tool Implementation (tools/<domain>/)
    │
    ▼ Automation Capability Execution (automation/<tier>/)
Target Application / OS API
    │
    ▼ Deterministic Post-Check
Verifier (agents/verifier/)
    │
    ▼
ActionResult(success, verified, verification_status, duration_ms, data)
```

### Canonical Tool Interface

```python
from abc import ABC, abstractmethod
from typing import Dict, Any, Optional
from core.models import ActionResult

class BaseTool(ABC):
    name: str
    description: str
    permission_level: str  # SAFE | CONFIRMATION_REQUIRED | DANGEROUS
    required_resources: list[str]
    timeout: float = 10.0
    idempotent: bool = False

    @abstractmethod
    def validate_arguments(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Validates and coerces arguments against schema. Raises ValidationError on failure."""
        pass

    @abstractmethod
    def execute(self, arguments: Dict[str, Any], context: Dict[str, Any]) -> ActionResult:
        """Executes the tool operation and returns structured ActionResult."""
        pass

    @abstractmethod
    def verify(self, arguments: Dict[str, Any], result: ActionResult) -> Dict[str, Any]:
        """Performs post-execution verification."""
        pass
```

---

## 9. INITIAL TOOL REGISTRY DOMAINS

| Tool Domain | Canonical Tool Name | Required Resources | Default Permission | Idempotent |
| :--- | :--- | :--- | :--- | :--- |
| **WhatsApp** | `whatsapp.resolve_contact` | `["whatsapp.session"]` | `SAFE` | Yes |
| | `whatsapp.send_message` | `["whatsapp.session", "desktop.input"]` | `CONFIRMATION_REQUIRED` | Yes |
| **Browser** | `browser.open` | `["browser.instance"]` | `SAFE` | Yes |
| | `browser.navigate` | `["browser.tab"]` | `SAFE` | Yes |
| | `browser.search` | `["browser.instance"]` | `SAFE` | Yes |
| | `browser.extract_content`| `["browser.tab"]` | `SAFE` | Yes |
| **Spotify** | `spotify.open` | `["spotify.controller"]` | `SAFE` | Yes |
| | `spotify.play_track` | `["spotify.controller"]` | `SAFE` | No |
| | `spotify.playback_control`| `["spotify.controller"]` | `SAFE` | No |
| **Files** | `files.list_directory` | `["filesystem:<path>"]` | `SAFE` | Yes |
| | `files.read_file` | `["filesystem:<path>"]` | `SAFE` | Yes |
| | `files.write_file` | `["filesystem:<path>"]` | `CONFIRMATION_REQUIRED` | Yes |
| | `files.delete_file` | `["filesystem:<path>"]` | `DANGEROUS` | Yes |
| **VS Code** | `vscode.open_workspace`| `["vscode.workspace:<path>"]` | `SAFE` | Yes |
| | `vscode.run_task` | `["vscode.workspace:<path>"]` | `CONFIRMATION_REQUIRED` | No |
| **Terminal** | `terminal.execute` | `["terminal.session"]` | Evaluated dynamically (`SAFE`/`CONFIRM`/`DANG`) | No |
| **Antigravity**| `antigravity.inspect` | `["antigravity.workspace"]` | `SAFE` | Yes |
| | `antigravity.run_command`| `["antigravity.workspace"]`| `CONFIRMATION_REQUIRED` | No |

---

## 10. PERMISSION CONTRACT

### Evaluation Gate
The `PermissionEngine` evaluates every tool request immediately prior to execution:
```python
perm = permission_engine.evaluate(tool_name, arguments)
if perm.risk == RiskLevel.CONFIRMATION_REQUIRED:
    confirmation_manager.request_confirmation(task_id, prompt=perm.reason)
    scheduler.set_task_status(task_id, TaskStatus.WAITING_FOR_CONFIRMATION)
```

### Safety Invariants
1. **WhatsApp Contact Disambiguation:** If `whatsapp.resolve_contact` yields more than 1 matching identity (`ResolutionStatus.AMBIGUOUS`), the system MUST NEVER auto-select a contact. It transitions to `WAITING_FOR_USER` and prompts for clarification.
2. **WhatsApp Sending Confirmation:** Sending messages with sensitive keywords, bulk recipients, or to untrusted contacts requires explicit user confirmation (`"CONFIRMATION_REQUIRED"`).
3. **Terminal Safety:** Evaluates `DENYLIST` (`format`, `rmdir /s`, `diskpart`), `SHELL_ESCAPE_PREFIXES` (`cmd /c`, `powershell -c`, `bash -c`), and `_COMPOUND_OPERATORS` (`|`, `&&`, `||`, `;`, `` ` ``). Unmatched shell commands default to `DANGEROUS`.

---

## 11. ACTION RESULT CONTRACT

### Standard `ActionResult` Schema
All tool executions and legacy adapters MUST return an object conforming to `ActionResult`:

```python
class ActionResult(dict):
    """
    Standard ActionResult contract for Sam V2.
    Subclasses dict for 100% backward compatibility with dictionary consumers.
    """
    def __init__(
        self,
        success: bool,
        action: str = "",
        message: str = "",
        data: Optional[Dict[str, Any]] = None,
        duration_ms: float = 0.0,
        verified: bool = False,
        verification_status: str = "",  # OK | UNAVAILABLE | FAILED | DELIVERY_UNVERIFIED
        retry_count: int = 0,
        error_type: Optional[str] = None,
        failure_reason: str = "",
        metadata: Optional[Dict[str, Any]] = None,
        **kwargs
    ):
        ...
```

### Semantic Status Matrix

| Scenario | `success` | `verified` | `verification_status` | Interpretation & Scheduler Action |
| :--- | :--- | :--- | :--- | :--- |
| **Clean Success** | `True` | `True` | `"OK"` | Task `COMPLETED`. |
| **Execution OK, Verification Unavailable** | `True` | `True` | `"UNAVAILABLE"` | Task `COMPLETED`. (DO NOT RETRY). |
| **Execution OK, Verification Failed** | `False` | `False` | `"FAILED"` | Task `FAILED`. Eligible for replan if recoverable. |
| **Execution Crash / Tool Exception** | `False` | `False` | `""` | Task `FAILED`. Replanning evaluated. |

---

## 12. VERIFICATION CONTRACT

### Domain Verification Invariants
- **Browser:** Verify active tab URL / document readyState matches expected destination.
- **WhatsApp:** Verify message text appears in target chat history container.
- **Spotify:** Verify window title or playback state is `Playing`.
- **Files:** Verify file existence, modification timestamp, or hash on disk.
- **VS Code:** Verify project directory exists in active window title.
- **Terminal:** Verify process exit code is `0`.

### Non-Replan Triggers (STRICT)
Replanning MUST NOT be triggered for:
1. `verification_status == "UNAVAILABLE"`.
2. `error_type in ("USER_CANCELLED", "USER_REJECTED", "AMBIGUOUS_CONTACT", "UNKNOWN_CONTACT", "PERMISSION_DENIED")`.
3. Background telemetry, memory logging, or proactive suggestion failures.

---

## 13. CONTINUOUS SESSION CONTRACT

### Context Scoping Architecture
```text
┌─────────────────────────────────────────────────────────────────┐
│ Global Conversation Context                                      │
│  - User identity, persistent preferences, recent conversational  │
│    turns, global session timeline.                              │
├─────────────────────────────────────────────────────────────────┤
│ Task-Specific Context (Isolated per TaskNode)                   │
│  - Specific goal parameters, target entities, tool outputs,     │
│    intermediate task results.                                   │
├─────────────────────────────────────────────────────────────────┤
│ Agent Reasoning Context (Ephemeral per model call)              │
│  - System instructions, scoped task inputs, available tools.     │
│  - Discarded after inference to prevent context explosion.       │
└─────────────────────────────────────────────────────────────────┘
```

### Interactive Continuity While Tasks Execute
1. When user inputs command $C_1$, Task Graph $G_1$ is synthesized and starts executing on background worker threads.
2. User immediately speaks command $C_2$ ("What are you doing?").
3. $C_2$ is classified by `Fast Router` as conversational `CHAT` query.
4. Fast Model streams conversational answer immediately without acquiring desktop locks and without waiting for $G_1$ completion.

---

## 14. USER INTERRUPTION CONTRACT

### Priority Invariant
User interactions operate at **`TaskPriority.USER_INTERRUPTION` (Priority 10)**, strictly preempting active execution, proactive analysis, and background embeddings.

### Cancellation Propagation Pipeline
```text
User: "Stop" / "Cancel"
    │
    ▼
InterruptRouter.is_interrupt() == True
    │
    ├── 1. Voice Runtime: interrupt_speech() (Instantly halts Kokoro TTS & drains WASAPI buffer)
    ├── 2. Scheduler: scheduler.cancel_all_active("User cancellation")
    ├── 3. Task Nodes: task.cancellation_token.set()
    └── 4. Active Tools: BaseTool.cancel() invoked to release child subprocesses / tabs
```

---

## 15. BATCH COMMAND CONTRACT

### Processing Workflow
1. User input: `"Open Spotify and open VS Code and check my Downloads"`
2. `Fast Router` extracts 3 distinct intents in a single inference:
   - $T_1$: `spotify.open` (Resource: `spotify.controller`)
   - $T_2$: `vscode.open_workspace` (Resource: `vscode.workspace`)
   - $T_3$: `files.list_directory("Downloads")` (Resource: `filesystem:Downloads`)
3. `Coordinator` generates DAG with 3 independent parallel nodes: `dependencies=[]`.
4. `Scheduler` dispatches $T_1$, $T_2$, $T_3$ concurrently across 3 worker threads.
5. All three complete; `Coordinator` synthesizes a single unified response:
   > *"Done. Spotify is open, VS Code is ready, and Downloads contains 14 files."*

---

## 16. STREAMING CONTRACT

### Channel Separation
- **Channel A (Text Stream):** Fast Model tokens stream directly to `UIEventBridge` -> GUI console.
- **Channel B (Audio Stream):** Completed sentence clauses are queued to `TTSRuntime` worker -> `AudioRuntime` -> WASAPI.
- **Channel C (Task Status Events):** Task state transitions stream over `EventBus` to UI DAG widgets.

---

## 17. VOICE RUNTIME INVARIANTS (PROTECTED)

> [!IMPORTANT]
> The following components and configurations are **LOCKED & PROTECTED**. No migration task may modify these without an explicit audio regression directive:
> 1. `voice_runtime/audio_runtime.py` — Hardware owner for physical Realtek speaker.
> 2. `voice_runtime/audio_output.py` — WASAPI output stream with `_resample_to_production_rate(target_rate=48000, channels=2)` via polyphase filtering.
> 3. `voice_runtime/tts_runtime.py` — Kokoro ONNX speech synthesis (`af_heart` voice).
> 4. Physical Audio Invariant: Output MUST remain **WASAPI 48 kHz stereo**.

---

## 18. WAKE-WORD CONTRACT

### Strict Wake-Gating Invariants
1. Only the confirmed phrase **`"hey sam"`** (`is_confirmed_wake_phrase` in [wakeword/engine.py](file:///c:/Users/kvred/projects/ai-assistant/wakeword/engine.py)) activates active command listening.
2. Passive VAD speech, background conversations, and transcripts containing only `"sam"` or fuzzy phonetics MUST BE DISCARDED at the wake engine boundary.
3. Passive speech MUST NEVER enter `UnifiedInputPipeline`, `TaskScheduler`, `AI Gateway`, or `MemoryManager`.

---

## 19. MEMORY CONTRACT

### Layer Hierarchy & Non-Blocking Rules
- **L1 (Working Context):** Thread-safe in-memory key-value state. Read/Write sub-millisecond.
- **L2 (SQLite WAL `database/memory.db`):** Contacts, preferences, shortcuts, command logs. Writes are dispatched asynchronously via worker thread.
- **L3 (Episodic & Vector Memory):** Embedding calculations (e.g. sentence transformers) MUST NOT execute synchronously on the user interaction path.

---

## 20. EVENT CONTRACT

### Canonical Event Schema

```python
@dataclass
class SystemEvent:
    event_id: str = field(default_factory=lambda: f"evt_{uuid.uuid4().hex[:10]}")
    timestamp: float = field(default_factory=time.time)
    event_type: str = ""  # TASK_STARTED | TASK_COMPLETED | TOOL_CALL | PERMISSION_REQUIRED | STATE_CHANGE
    session_id: str = "default_session"
    turn_id: Optional[str] = None
    task_id: Optional[str] = None
    source: str = "CORE"  # CORE | SCHEDULER | TOOL | UI | VOICE
    payload: Dict[str, Any] = field(default_factory=dict)
    correlation_id: str = ""
```

---

## 21. ERROR AND RECOVERY CONTRACT

| Failure Category | Immediate Action | Scheduler Policy | Replan Permitted? |
| :--- | :--- | :--- | :--- |
| **Transient Tool Timeout** | Retry with backoff (max 1) | Retry task node | Yes |
| **Resource Contention Timeout** | Yield and re-queue in READY | Defer dispatch | No |
| **Permission Denied** | Halt task node | Mark `REJECTED` | No |
| **User Confirmation Rejected** | Cancel task node | Mark `CANCELLED` | No |
| **Ambiguous Contact / Input** | Pause and prompt user | Set `AMBIGUOUS` / `WAITING` | No (Wait for user) |
| **Verification Unavailable** | Accept execution result | Mark `COMPLETED` | **NO (NEVER REPLAN)** |
| **Verification Failed** | Check recoverable flag | Replan or Fail | Yes (If recoverable) |
| **Unrecoverable Crash** | Terminate node | Mark `FAILED` | No |

---

## 22. ANTIGRAVITY INTEGRATION CONTRACT

### Established Environment Facts
- **Process Identity:** Electron/Chromium IDE application.
- **CLI Interface:** `agy` CLI binary discoverable via Windows PATH or user configuration directory (`C:\Users\kvred\.gemini\config`).
- **Workspace Location:** `.agents/` directory in active project root.
- **Contract Boundary:** `tools/antigravity/` will wrap `agy` CLI subcommands (e.g., `agy status`, `agy task`) and filesystem inspection of `.agents/`. No imaginary HTTP REST API will be constructed.

---

## 23. AUTOMATION CONTRACT

### 5-Tier Automation Hierarchy

```text
Tier 1: Native Win32 / Direct API (Priority 100)
        ├── Ctypes process spawn, Windows API, Shell execution
        ▼
Tier 2: Application Protocol / Dedicated Drivers (Priority 80)
        ├── Chrome DevTools / WhatsApp URL scheme / Media Transport
        ▼
Tier 3: Windows UI Automation (Priority 70)
        ├── Pywinauto UIA tree element search (Timeout: 3.0s max)
        ▼
Tier 4: Visual Model UI Grounding (Priority 40)
        ├── LocalModelEngine (Qwen2.5-VL-7B) bounding box analysis
        ▼
Tier 5: Absolute Coordinates Fallback (Priority 10)
        └── Last-resort PyAutoGUI click with verification
```

---

## 24. EXISTING COMPONENT MIGRATION MATRIX

| Component | Current Location | Current Role | Target Role | Classification | Migration Method & Adapter | Risk | Regression Test Suites |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **AudioRuntime** | `voice_runtime/audio_runtime.py` | WASAPI Hardware Manager | Same (Protected) | **KEEP** | No change | Zero | `test_p0_5_process_lifetime_and_audio.py` |
| **TTSRuntime** | `voice_runtime/tts_runtime.py` | Kokoro TTS Manager | Same (Protected) | **KEEP** | No change | Zero | `test_kokoro_tts.py`, `test_tts_continuity.py` |
| **WakeWordSupervisor** | `wakeword/supervisor.py` | Wake Detection Thread | Same (Protected) | **KEEP** | No change | Zero | `test_sam_wakeword.py`, `test_p0_26_wake_gating.py` |
| **WhatsAppResolver** | `services/automation/whatsapp_contact_resolver.py` | Contact resolution & fuzzy search | Sub-module of WhatsApp Tool | **KEEP** | Wrapped in `tools/whatsapp/` | Low | `test_whatsapp_contact_resolver.py`, `test_whatsapp_risk_policy.py` |
| **ChromeEngine** | `services/browser/chrome/` | Chrome window/tab controller | Sub-module of Browser Tool | **KEEP** | Wrapped in `tools/browser/` | Low | `test_chrome_automation_phase2.py`, `test_browser_engine.py` |
| **TerminalSafety** | `actions/terminal_actions.py` | Terminal risk evaluator | Sub-module of Terminal Tool | **KEEP** | Wrapped in `tools/terminal/` | Low | `test_automation.py` |
| **MemoryManager** | `memory/memory_manager.py` | SQLite DB CRUD & history | Same (L2 Memory) | **KEEP** | Async caller adapter | Low | `test_memory_manager.py`, `test_episodic_memory.py` |
| **LocalModelEngine** | `core/local_model_engine.py` | 1.7B & 7B local runtimes | Subordinate to ModelResourceManager | **ADAPT** | ModelResourceManager wraps inference calls | Low | `test_fast_local_model.py`, `test_local_model_cascade.py` |
| **PermissionManager** | `security/permission_manager.py` | Risk evaluation | Central Permission Engine | **ADAPT** | Connect to `ToolCallingLayer` | Low | `test_permission_manager.py` |
| **ConfirmationManager** | `core/confirmation_manager.py` | Confirmation prompt/answer | Central Confirmation Manager | **ADAPT** | Connect to Scheduler task waiting state | Low | `test_p0_2_confirmation_freeze.py`, `test_runtime_e2e_confirmation_flow.py` |
| **ActionExecutor** | `services/action_executor.py` | Monolithic intent execution | Deprecated in favor of ToolCallingLayer | **ADAPT** | Forward calls to `ToolRegistry` via adapter | Medium | `test_p0_1_action_execution_regression.py` |
| **DesktopContextManager**| `core/desktop_context_manager.py` | Window title polling | Context provider for session & tools | **ADAPT** | Read-only context provider | Low | `test_desktop_context.py` |
| **UIEventBridge** | `ui/event_bridge.py` | EventBus to Qt Signals | Expanded Qt Bridge | **ADAPT** | Add DAG node & streaming signals | Low | `test_desktop_gui.py` |
| **ExecutiveAgent** | `core/executive_agent.py` | Monolithic planning/exec | Replaced by Coordinator + DAG + Workers | **REPLACE** | Phased transition via Coordinator adapter | High | `test_executive_agent.py`, `test_executive_agent_recovery.py` |
| **TaskScheduler** | `core/task_scheduler.py` | Worker queue | Replaced by Deterministic DAG Scheduler | **REPLACE** | Replaced by `core/scheduler/` | Medium | `test_workflow_engine.py` |
| **WorkflowEngine** | `core/workflow_engine.py` | Linear step chain exec | Replaced by DAG Scheduler | **REPLACE** | DAG engine executes dependencies | Medium | `test_workflow_engine.py`, `test_workflow_planner.py` |
| **FastRouter** | `core/fast_router.py` | Regex intent matching | Hybrid Fast Router (Regex + Qwen3-1.7B) | **ADAPT** | Combine regex fast path with 1.7B batching | Low | `test_intent_router.py` |
| **AssistantManager** | `services/assistant_manager.py` | Central lifecycle manager | Continuous Session Manager delegate | **ADAPT** | Clean ingestion handoff to Coordinator | Medium | `test_sam_unified_pipeline.py` |

---

## 25. BACKWARD COMPATIBILITY CONTRACT

1. **No Big-Bang Rewrite:** Existing capabilities in `services/browser/`, `services/automation/whatsapp_automation.py`, `actions/app_actions.py`, and `actions/terminal_actions.py` will be imported and wrapped as tool adapters rather than rewritten.
2. **`ActionResult` Contract Guarantee:** All new tools and adapters MUST return `ActionResult` objects so existing tests and verification assertions remain green.
3. **Legacy Execution Adapter:** During migration, `ExecutiveAgent` will implement a compatibility shim that translates calls into Task Graph dispatches until full cutover in Phase 6.

---

## 26. TEST CONTRACT

### Mandatory Automated Test Gates
Before any phase is marked complete, all **70 existing test suites** in `tests/` MUST pass.

### New Architecture Validation Tests
Every new subsystem requires dedicated unit/integration tests:
- `tests/test_v2_task_graph.py` — Graph validation, topological sort, cycle detection, failure propagation.
- `tests/test_v2_deterministic_scheduler.py` — Concurrency evaluation, priority sorting, worker dispatch.
- `tests/test_v2_resource_manager.py` — Alphabetical lock acquisition, deadlock prevention, timeout release.
- `tests/test_v2_model_resource_manager.py` — Priority queueing, fast vs heavy co-existence.
- `tests/test_v2_tool_calling_layer.py` — Schema validation, permission gating, idempotency check.
- `tests/test_v2_continuous_session.py` — Interruption handling, non-blocking conversational turns.
- `tests/test_v2_parallel_execution.py` — Real multi-task concurrency measurements:
  - `sequential_total_ms`
  - `parallel_total_ms`
  - `speedup_ratio`
  - `resource_wait_ms`

---

## 27. PERFORMANCE CONTRACT

### Measurable Metric Targets

| Metric | Target Window | Enforcement Mechanism |
| :--- | :--- | :--- |
| **Input Ingestion & Request ID** | $< 10\text{ ms}$ | Non-blocking `UserInputQueue` / `UnifiedInputPipeline` |
| **Fast Router Intent Classification** | $< 50\text{ ms}$ (Regex) / $< 250\text{ ms}$ (1.7B) | `FastLocalRuntime` OpenVINO inference |
| **Task Graph DAG Compilation** | $< 15\text{ ms}$ | Pure Python deterministic compilation |
| **Resource Lock Grant** | $< 5\text{ ms}$ (Uncontended) | In-memory `threading.RLock` |
| **Time to First Spoken Token (Fast Chat)** | $< 350\text{ ms}$ | Fast Model streaming to Kokoro TTS |
| **Parallel Task Speedup Ratio** | $\text{Speedup} > 1.6\times$ (for 2 independent tasks) | Concurrent thread worker pool |

---

## 28. OBSERVABILITY CONTRACT

### Structured Correlation Hierarchy
Every log entry and trace span MUST include structured identifiers:
```text
[SESSION: <session_id>] [TURN: <turn_id>] [DAG: <graph_id>] [TASK: <task_id>] [TOOL: <tool_name>] [CORR: <correlation_id>]
```

### Traceability Guarantee
Every action taken by Sam V2 MUST be traceable to answer:
1. *What user request created this task?* (`request_id` / `turn_id`)
2. *Why was this tool selected?* (`RoutingDecision` / `TaskNode.goal`)
3. *What resource lock was held?* (`ResourceGrant.resource_id`)
4. *Did execution succeed before verification?* (`ActionResult.success` vs `ActionResult.verified`)

---

## 29. SECURITY AND SAFETY INVARIANTS

1. **Zero Unmediated OS Control:** No model may invoke OS commands, click coordinates, or mutate files without passing through a registered `BaseTool`.
2. **Permission Inviolability:** `ToolCallingLayer` MUST reject any tool invocation where permissions are denied.
3. **Ambiguous Contact Protection:** Ambiguous contact searches MUST pause for user clarification; automated guessing is strictly forbidden.
4. **WhatsApp Send Confirmation:** Confirmed policy-required sends MUST block until user confirmation is granted.
5. **Terminal Command Sandboxing:** All shell commands MUST pass denylist, compound operator, and shell escape filters.
6. **Credential Protection:** API keys, passwords, and sensitive credentials MUST NOT be logged or echoed in prompt context.

---

## 30. ARCHITECTURAL ANTI-PATTERNS (FORBIDDEN)

> [!CAUTION]
> The following patterns are **EXPLICITLY FORBIDDEN** in Sam V2:
> 1. **DO NOT** allow LLM agents to talk freely to each other in unconstrained natural language.
> 2. **DO NOT** let an LLM act as the task scheduler or thread manager.
> 3. **DO NOT** create a permanent, always-running agent per application (e.g. "WhatsApp Agent", "Spotify Agent").
> 4. **DO NOT** route basic commands (e.g. "open calculator") to the 7B heavy planner model.
> 5. **DO NOT** block conversational input processing while background tasks or speech synthesis are active.
> 6. **DO NOT** perform synchronous embedding generations on the user interactive path.
> 7. **DO NOT** acquire resource locks out of alphabetical order.
> 8. **DO NOT** modify the protected P0.24 production audio WASAPI 48 kHz pipeline.
> 9. **DO NOT** re-introduce fuzzy wake word activations; `"hey sam"` is the sole wake phrase.
> 10. **DO NOT** treat `VERIFICATION_UNAVAILABLE` as an execution failure.
> 11. **DO NOT** trigger automated replanning on non-recoverable errors (user cancellations, ambiguous contacts, permission rejections).

---

## 31. CANONICAL DATA FLOW

```text
USER (Voice / Text)
  │
  ▼
[User Interaction Layer]
  │ Emits UserInputEvent
  ▼
[Continuous Session Manager] ──(Barge-in check: if interrupt -> halt speech & cancel active DAG)
  │
  ▼
[Fast Router (Regex + Qwen3-1.7B)]
  │
  ├──► Simple Conversational Query ──► Fast Streamer ──► Kokoro TTS ──► AudioRuntime (WASAPI)
  │
  └──► Action / Compound Command
         │
         ▼
       [Coordinator Agent] (Synthesizes Task Graph DAG)
         │ (Optional: invokes Planner Agent Qwen2.5-VL-7B if complex)
         ▼
       [Task Graph / DAG Engine]
         │ Topologically sorted ready nodes
         ▼
       [Deterministic Python Scheduler]
         │ Evaluates ready nodes & priorities
         ▼
       [Resource Manager]
         │ Acquires named locks in alphabetical order
         ▼
       [Execution Agent (Worker Thread)]
         │ Prepares tool call
         ▼
       [Tool Calling Layer]
         ├── PermissionEngine (SAFE | CONFIRMATION | DANGEROUS)
         └── Idempotency & duplicate check
         │
         ▼
       [Tool Implementation (tools/<domain>/)]
         │ Executes automation (Tier 1 Native → Tier 2 App → Tier 3 UIA → Tier 4 Vision)
         ▼
       [Verifier Agent]
         │ Deterministic state verification
         ▼
       [ActionResult]
         │ Emitted to EventBus
         ▼
       [Scheduler & Coordinator]
         │ Aggregates completed node results, unblocks dependents
         ▼
       [Streaming Response Synthesizer]
         │
         ▼
       [TTSRuntime -> AudioRuntime -> Physical Speaker (48 kHz stereo)]
```

---

## 32. PHASE BOUNDARIES & MIGRATION PLAN

```text
PHASE 0: Architecture Contract & Freeze (THIS DOCUMENT)
   │
   ▼
PHASE 1: Foundation Skeleton
   ├── core/task_graph/       (TaskNode, TaskGraph, CycleDetector)
   ├── core/resources/        (ResourceManager, NamedLocks)
   ├── core/models/           (Canonical ActionResult, Task models)
   ├── core/cancellation/     (CancellationToken tree)
   └── models/resource_manager/ (ModelResourceManager queue)
   │
   ▼
PHASE 2: Tool Registry & Adapters
   ├── tools/registry/        (ToolRegistry, BaseTool schema)
   ├── tools/whatsapp/        (Adapter wrapping whatsapp_automation & resolver)
   ├── tools/browser/         (Adapter wrapping Chrome controller & capabilities)
   ├── tools/spotify/         (Adapter for Spotify media/window controller)
   ├── tools/files/           (Adapter for native filesystem operations)
   ├── tools/vscode/          (Adapter for VS Code workspace/project tools)
   ├── tools/terminal/        (Adapter wrapping terminal safety & execution)
   └── tools/antigravity/     (Adapter wrapping agy CLI & workspace inspection)
   │
   ▼
PHASE 3: Deterministic DAG Scheduler
   ├── core/scheduler/        (DeterministicScheduler, WorkerPool)
   ├── core/permissions/      (Integrated PermissionEngine gate)
   └── tests/test_v2_*.py     (DAG compilation, parallel execution tests)
   │
   ▼
PHASE 4: Model Arbitration & Fast Router
   ├── models/model_router/   (Hybrid Fast Router with Qwen3-1.7B batching)
   └── agents/planner_agent/  (Heavy Planner Qwen2.5-VL-7B integration)
   │
   ▼
PHASE 5: Continuous Session & Interruption
   ├── core/session/          (ContinuousSessionManager)
   ├── core/coordinator/      (CoordinatorAgent DAG synthesis)
   └── agents/verifier/       (Deterministic Verifier Engine)
   │
   ▼
PHASE 6: Cutover & ExecutiveAgent Deprecation
   ├── services/assistant_manager.py (Route ingestion to ContinuousSessionManager)
   ├── Deprecate monolithic ExecutiveAgent & legacy WorkflowEngine
   └── Run full 70+ test regression suite
   │
   ▼
PHASE 7: Observability & Performance Optimization
   ├── observability/         (Latency metrics, trace spans)
   └── Performance benchmarking & parallel speedup verification
```

---

## 33. PHASE 1 IMPLEMENTATION BOUNDARY

### Explicit Phase 1 Scope
Phase 1 implements ONLY the non-invasive data structures and foundation contracts:
1. `core/task_graph/` (`task.py`, `task_graph.py`, `dag_validator.py`).
2. `core/resources/` (`resource_manager.py`, `resource_lock.py`).
3. `core/cancellation/` (`cancellation_token.py`).
4. `models/resource_manager/` (`model_resource_manager.py`).
5. Unit tests validating DAG creation, topological sorting, and resource locking.

### Phase 1 Exclusions (MUST NOT TOUCH)
- MUST NOT modify `voice_runtime/` or any audio code.
- MUST NOT modify `wakeword/` engine or supervisor.
- MUST NOT modify `ExecutiveAgent`, `AssistantManager`, or `ActionExecutor`.
- MUST NOT alter existing browser or WhatsApp automation.
- MUST NOT alter existing GUI or terminal UI loops.

---

## 34. FILE & MODULE OWNERSHIP

```
ai-assistant/
├── core/                     # Owner: Core Orchestration Team
│   ├── task_graph/           # Allowed: standard library, typing, core.models
│   ├── scheduler/            # Allowed: core.task_graph, core.resources, core.events
│   ├── resources/            # Allowed: threading, core.cancellation
│   ├── session/              # Allowed: core.context, core.cancellation, core.events
│   ├── context/              # Allowed: core.models
│   ├── permissions/          # Allowed: security.permission_manager
│   ├── cancellation/         # Allowed: threading
│   └── events/               # Allowed: threading, logging
│
├── agents/                   # Owner: Agent Roles Team
│   ├── coordinator_agent/    # Allowed: core.task_graph, core.events, models.resource_manager
│   ├── planner_agent/        # Allowed: models.heavy, core.task_graph
│   ├── execution_agent/      # Allowed: tools.registry, core.context
│   └── verifier/             # Allowed: core.models, read-only system APIs
│
├── models/                   # Owner: Local AI Inference Team
│   ├── fast/                 # Allowed: openvino_genai, core.exceptions
│   ├── heavy/                # Allowed: openvino_genai, torch, transformers
│   ├── model_router/         # Allowed: models.fast, core.task_graph
│   └── resource_manager/     # Allowed: threading, queue, models.fast, models.heavy
│
├── tools/                    # Owner: Tool & Capability Team
│   ├── registry/             # Allowed: core.models, tools.schemas
│   ├── whatsapp/             # Allowed: services.automation.whatsapp_*
│   ├── browser/              # Allowed: services.browser.*
│   ├── spotify/              # Allowed: core.desktop_context_manager, actions.app_actions
│   ├── files/                # Allowed: automation.native_capabilities
│   ├── vscode/               # Allowed: actions.app_actions, services.project_tracker
│   ├── terminal/             # Allowed: actions.terminal_actions
│   └── antigravity/          # Allowed: subprocess, os, json
│
├── voice_runtime/            # PROTECTED OWNER: Audio Hardware Team (LOCKED)
└── ui/                       # Owner: GUI Team (Allowed: PySide6, ui.event_bridge)
```

**Circular Dependency Ban:** Downstream layers (`automation/`, `tools/`) MUST NEVER import upstream orchestrators (`core/scheduler/`, `agents/coordinator_agent/`).

---

## 35. ARCHITECTURE DECISION RECORDS (ADRS)

### ADR-001: Deterministic Python Scheduler
- **Context:** Previous design allowed LLMs to decide execution order and sleep times, causing unpredictability.
- **Decision:** Python code strictly owns scheduling, dependency evaluation, and concurrency. LLMs only propose graphs.
- **Consequence:** 100% deterministic, reproducible, testable scheduling behavior.

### ADR-002: TaskGraph / DAG over Serialized Goal Queue
- **Context:** ExecutiveAgent executed one monolithic goal at a time, forcing independent commands to wait.
- **Decision:** All compound and concurrent commands compile into a Task DAG where independent branches run in parallel.
- **Consequence:** Substantial latency reduction for multi-intent user commands.

### ADR-003: Mandatory Tool Calling Boundary
- **Context:** LLM reasoning directly invoked automation scripts and shell calls in legacy code.
- **Decision:** All side effects must pass through `ToolCallingLayer` with schema validation, permission checks, and idempotency keys.
- **Consequence:** Complete safety enforcement and auditability.

### ADR-004: Canonical Resource Locking Model
- **Context:** Duplicate and competing lock managers existed between `TaskScheduler` and `ExecutiveAgent`.
- **Decision:** Centralize all named resource locks under `ResourceManager` with alphabetical acquisition ordering.
- **Consequence:** Elimination of resource races and deadlock vulnerabilities.

### ADR-005: Fast + Heavy Local Model Coexistence
- **Context:** Routing every task to 7B heavy VL model created high latency and GPU contention.
- **Decision:** Use Qwen3-1.7B-int4-ov for fast intent extraction/streaming, and reserve Qwen2.5-VL-7B for complex visual planning.
- **Consequence:** Sub-100ms interactive routing with deep visual reasoning available when needed.

### ADR-006: Continuous Session Independent of Tasks
- **Context:** Spoken user interactions were blocked while tasks executed or while TTS was playing.
- **Decision:** Decouple conversation stream from task execution worker threads.
- **Consequence:** Users can ask questions, follow up, or cancel tasks mid-flight.

### ADR-007: Protected Production Voice/Audio Runtime
- **Context:** Production audio was previously stabilized to WASAPI 48 kHz stereo with Kokoro TTS (P0.24).
- **Decision:** Lock and protect `voice_runtime/audio_runtime.py` and `audio_output.py` against architectural edits.
- **Consequence:** Zero audio regressions during multi-agent migration.

### ADR-008: Incremental Phased Migration
- **Context:** A "big bang" rewrite risks breaking existing production capabilities.
- **Decision:** Implement new core packages alongside legacy code and wrap working capabilities in tool adapters.
- **Consequence:** Full backward compatibility and continuous test greenness throughout migration.

---

## 36. ARCHITECTURE FREEZE CHECKLIST

- [x] **Scheduler ownership defined:** Exactly one `DeterministicScheduler` in `core/scheduler/`.
- [x] **Resource ownership defined:** Central `ResourceManager` with canonical named locks.
- [x] **Task lifecycle defined:** Canonical `Task` dataclass with single scheduler state transition owner.
- [x] **DAG semantics defined:** Acyclic, dependency-resolved, parallel-ready `TaskGraph`.
- [x] **Agent responsibilities defined:** Coordinator, Planner, Execution Agent, Verifier boundaries ratified.
- [x] **Tool boundary defined:** Mandatory `ToolCallingLayer` gating all side effects.
- [x] **Permission boundary defined:** `SAFE`, `CONFIRMATION_REQUIRED`, `DANGEROUS` enforced prior to execution.
- [x] **Verification semantics defined:** `VERIFICATION_UNAVAILABLE` != `EXECUTION_FAILED`; non-replan errors enforced.
- [x] **Model routing defined:** Fast (1.7B) vs Heavy (7B) vs Cloud fallback roles explicit.
- [x] **Model resource management defined:** `ModelResourceManager` with priority queueing.
- [x] **Continuous session defined:** Global vs Task vs Reasoning context separation.
- [x] **Interruption defined:** Barge-in cancellation pipeline propagating from Session to Tools.
- [x] **Batch command behavior defined:** Multi-intent extraction to concurrent DAG branches.
- [x] **Streaming defined:** Decoupled text and audio streaming queues.
- [x] **Memory isolation defined:** L1 working, L2 SQLite WAL, L3 async episodic embeddings.
- [x] **Event schema defined:** Standardized `SystemEvent` dispatched over `EventBus`.
- [x] **Error/recovery behavior defined:** Deterministic recovery categorization matrix.
- [x] **Automation hierarchy preserved:** 5-tier deterministic hierarchy intact.
- [x] **Voice runtime protected:** P0.24 WASAPI 48 kHz stereo and Kokoro pipeline locked.
- [x] **Wake-word contract preserved:** Strict `"hey sam"` wake-gating enforced.
- [x] **WhatsApp safety preserved:** Ambiguous contact disambiguation & confirmation required.
- [x] **Browser automation preserved:** Multi-tier strategy registry & session verifier intact.
- [x] **Migration matrix defined:** All 23 major components categorized (KEEP/ADAPT/REPLACE/DEPRECATE).
- [x] **Test contract defined:** Mandatory 70 existing test gates + new architecture test suites.
- [x] **Performance measurement defined:** Concrete latency, throughput, and speedup metrics.
- [x] **Observability defined:** End-to-end structured correlation identifiers.
- [x] **Phase boundaries defined:** Phase 0 to Phase 7 detailed with entrance/exit criteria.
- [x] **Phase 1 scope bounded:** Strict foundation skeleton without touching production runtime.
- [x] **Rollback strategy defined:** Per-phase rollback and compatibility adapters.

---
**ARCHITECTURAL CONTRACT RATIFIED & FROZEN.**
