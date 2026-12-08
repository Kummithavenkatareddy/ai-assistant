# SAM — Phase 9R-A Duplication and Legacy Register
## Audit Date: 2026-11-25

---

## 1. Duplicate Implementation Groups

### GROUP 1: Competing Orchestrators

**Severity: CRITICAL**

| File | LOC | Role | Status |
|---|---|---|---|
| `core/orchestrator.py` | 2,700 | Central Orchestrator V2 | **CANONICAL** |
| `core/executive_agent.py` | 3,012 | ExecutiveAgent (old goal scheduler) | **LEGACY** |
| `core/coordinator/coordinator.py` | 436 | V2 Coordinator | ACTIVE (partial role) |

**Shared responsibility**: Task admission, goal scheduling, execution delegation  
**Behavioral differences**: 
- `Orchestrator` uses durable TaskStateStore, PlannerAgent, DeterministicScheduler, ApprovalManager
- `ExecutiveAgent` has its own Goal objects, GoalStatus, event bus integration, visual target tracking, and planner cache — it is a complete parallel execution system
- `coordinator/coordinator.py` appears to be an intermediate V2 step that may now be superseded by `Orchestrator`

**Production reachability of ExecutiveAgent**:
- `services/action_executor.py` imports `ExecutiveAgent` → **LEGACY PATH IS REACHABLE**
- `services/assistant_manager.py` uses `self.executor = ActionExecutor(...)` on line 25

**Recommendation**: 
- Verify whether `ActionExecutor` → `ExecutiveAgent` path is exercised during normal operation
- If not exercised, delete `core/executive_agent.py` after confirming zero production references
- If still exercised (legacy path), establish a migration gate

---

### GROUP 2: Competing Schedulers

**Severity: HIGH**

| File | LOC | Role | Status |
|---|---|---|---|
| `core/scheduler/scheduler.py` (DeterministicScheduler) | 1,601 | V2 DAG scheduler | **CANONICAL** |
| `core/task_scheduler.py` (TaskScheduler) | 1,772 | V1 resource-aware scheduler | **LEGACY** |

**Shared responsibility**: Task queueing, resource locking, concurrent execution  
**Behavioral differences**:
- `DeterministicScheduler`: IScheduler interface, DAG dependencies, integrated with `Orchestrator`, `ExecutionAgent`, `VerifierAgent`
- `TaskScheduler`: Has its own `Task` dataclass (conflicts with `core/task_graph/task.py`), `TaskStatus` enum (conflicts with `core/task_graph/states.py`), `GoalScheduler` inner class

**Duplicate data models** (TaskScheduler defines its own):
- `core/task_scheduler.py:Task` ↔ `core/task_graph/task.py:Task`
- `core/task_scheduler.py:TaskStatus` ↔ `core/task_graph/states.py:TaskStatus`
- `core/task_scheduler.py:TaskPriority` ↔ `core/task_graph/states.py:TaskPriority`

**Recommendation**: `core/task_scheduler.py` is DELETE_CANDIDATE after confirming `DeterministicScheduler` is exclusively used in production

---

### GROUP 3: Competing Harnesses

**Severity: HIGH**

| File | LOC | Role | Status |
|---|---|---|---|
| `core/agent_harness.py` (AgentHarness) | 1,189 | V2 execution harness | **CANONICAL** |
| `core/harness/harness.py` (SamHarness) | 284 | V1 execution harness | **LEGACY** |

**Shared responsibility**: Execution lifecycle management  
**Behavioral differences**:
- `AgentHarness`: Full OBSERVE→CONTEXT→DECIDE→VALIDATE→ACT→VERIFY loop, integrated with TaskStateStore, ApprovalManager
- `SamHarness`: Simpler 6-stage lifecycle (Context→Intent→Plan→Execute→Verify→Respond), imports from legacy TaskScheduler

**Recommendation**: `core/harness/harness.py` is DELETE_CANDIDATE

---

### GROUP 4: Duplicate Task State Models

**Severity: MEDIUM**

| File | Symbol | Used By | Status |
|---|---|---|---|
| `core/task_graph/states.py:TaskStatus` | V2 task states | DeterministicScheduler, Orchestrator | **CANONICAL** |
| `core/task_scheduler.py:TaskStatus` | V1 task states | Legacy TaskScheduler | **LEGACY** |
| `core/task_graph/task.py:Task` | V2 task | DeterministicScheduler | **CANONICAL** |
| `core/task_scheduler.py:Task` | V1 task | Legacy TaskScheduler | **LEGACY** |

**Recommendation**: Remove duplicates when `core/task_scheduler.py` is deleted

---

### GROUP 5: Dual Event Systems

**Severity: MEDIUM**

| System | File | Pattern | Usage |
|---|---|---|---|
| `emit_event()` | `core/events.py` | Function + global state dict | Used by: 30+ modules throughout codebase |
| `EventBus.publish()` | `core/event_bus.py` | Subscriber pattern | Used by: AssistantManager, ws.py, scheduler |

**Problem**: Both systems route events to the WebSocket. `ws.py` subscribes to `EventBus`. `AssistantManager` subscribes to `EventBus`. But `emit_event()` also updates global state and fires directly. The relationship between these two is unclear — potential for duplicate events or missed events.

**Recommendation**: Unify into a single event system. `EventBus` with subscriber pattern is the better abstraction. `emit_event()` should be a thin wrapper.

---

### GROUP 6: Fragmented Browser Capability

**Severity: MEDIUM**

Browser-related logic is spread across 4 directories:

| Directory | Purpose | Files |
|---|---|---|
| `capabilities/browser/` | High-level browser intelligence, decision engine | ~25 files |
| `execution/adapters/browser.py` | BaseTool adapter for browser | 1 file |
| `execution/drivers/browser/` | Chrome CDP driver | ~15 files |
| `execution/drivers/browser/chrome/` | Chrome-specific controllers | 6 files |
| `workflows/browser/workflow.py` | Legacy browser workflow | 1 file |

**Recommendation**: Consolidate into a cohesive `capabilities/browser/` module with sub-directories for driver, adapter, and intelligence. The `execution/adapters/browser.py` and `execution/drivers/browser/` could be sub-modules of `capabilities/browser/`.

---

### GROUP 7: Fragmented WhatsApp Capability

**Severity: MEDIUM**

| Directory | Purpose |
|---|---|
| `capabilities/whatsapp/` | High-level capability (thin) |
| `execution/adapters/whatsapp.py` | BaseTool adapter |
| `execution/drivers/whatsapp/` | WhatsApp driver |
| `execution/drivers/desktop/whatsapp.py` | Desktop-specific WhatsApp actions |
| `workflows/whatsapp/workflow.py` | V2 workflow |
| `workflows/whatsapp/langgraph_workflow.py` | LangGraph-based workflow (possibly obsolete) |

**Recommendation**: Consolidate into `capabilities/whatsapp/`

---

### GROUP 8: Multiple Context Assemblies

**Severity: MEDIUM**

| File | Purpose |
|---|---|
| `core/context_assembler.py` | Context assembly for agents |
| `core/context/manager.py` | Context manager |
| `core/task_context.py` | Task-scoped context |
| `core/session/context.py` | Session-scoped context (TaskContext) |
| `core/request_context.py` | Request-scoped context |
| `core/prompt_builder.py` | Prompt construction |

These are related but potentially overlapping. The relationship between `TaskContext` (session/context.py) and `task_context.py` needs clarification.

---

## 2. Legacy and Obsolete Component Analysis

### `core/executive_agent.py` — 3,012 LOC LEGACY

**Why introduced**: Original orchestrator for SAM before V2 architecture  
**When superseded**: Phase 4 (Orchestrator Modernization) → `core/orchestrator.py` and `core/coordinator/`  
**Current production references**:
- `services/action_executor.py` imports `ExecutiveAgent`
- `services/assistant_manager.py` creates `ActionExecutor` → may reach ExecutiveAgent

**Unique functionality that must be preserved**:
- Goal replay logic (if still used)
- Visual target tracking (if still used)
- Planner plugin interface (GoalPlannerPlugin in `core/vision_interfaces.py`)

**Test references**: `tests/architecture/test_executive_agent_boundary.py`  
**Classification**: POSSIBLY_OBSOLETE (pending production path verification)  
**Prerequisites for deletion**: Verify ActionExecutor is not on production path; migrate any unique functionality

---

### `core/task_scheduler.py` — 1,772 LOC LEGACY

**Why introduced**: Original resource-aware scheduler  
**When superseded**: Phase 4 → `core/scheduler/scheduler.py` (DeterministicScheduler)  
**Current production references**:
- `core/harness/harness.py` imports `get_task_scheduler()`
- `core/orchestrator.py` imports `TaskStatus` from task_scheduler — VERIFY this is not pulling from here

**Classification**: POSSIBLY_OBSOLETE  
**Test references**: `tests/core/test_task_scheduler.py`

> [!NOTE] The test `tests/core/test_task_scheduler.py` tests the legacy TaskScheduler. If deleted, these tests become obsolete too — but the behavioral requirements should be migrated to DeterministicScheduler tests.

---

### `core/harness/harness.py` — 284 LOC LEGACY

**Why introduced**: Original SamHarness execution lifecycle  
**When superseded**: `core/agent_harness.py` (AgentHarness)  
**Current production references**: Unknown — `core/harness/` exists as a directory suggesting it may be reachable via import  
**Classification**: POSSIBLY_OBSOLETE  
**Prerequisites**: Verify zero imports from production code

---

### `workflows/whatsapp/langgraph_workflow.py` — POSSIBLY OBSOLETE

**Why introduced**: LangGraph-based WhatsApp workflow automation  
**Current status**: SAM uses PydanticAI, not LangGraph. The `langgraph_workflow.py` name suggests it uses a different framework.  
**Classification**: REVIEW_REQUIRED — if LangGraph is not in requirements.txt, this file cannot function

---

### `services/action_executor.py` — REVIEW_REQUIRED

**Why introduced**: Legacy action execution coordinator  
**Current references**: `services/assistant_manager.py` creates `ActionExecutor`  
**Current behavior**: May route to `ExecutiveAgent` for some actions  
**Classification**: REVIEW_REQUIRED — may be on legacy production path

---

## 3. God Files Analysis

| File | LOC | Responsibilities | Action |
|---|---|---|---|
| `core/executive_agent.py` | 3,012 | Goal scheduling, planning, visual target, event routing, resource management | DELETE_CANDIDATE (verify first) |
| `core/orchestrator.py` | 2,700 | Input routing, planning, scheduling delegation, recovery, approval resumption, workflow state | REFACTOR (split into focused files) |
| `core/task_state_store.py` | 2,390 | Task state, plans, lifecycle events, execution attempts, schema migration | REFACTOR (extract schema migration) |
| `core/task_scheduler.py` | 1,772 | Scheduling, resource management, goal execution (legacy) | DELETE_CANDIDATE |
| `core/scheduler/scheduler.py` | 1,601 | DAG scheduling, resource locking, workers, cancellation | KEEP (inherently complex) |
| `execution/agents/verifier_agent.py` | 1,032 | Verification logic for all capability types | KEEP (acceptable complexity) |
| `execution/agents/execution_agent.py` | 1,016 | Step execution, context building, decision loop | KEEP (inherently complex) |
| `core/agent_harness.py` | 1,189 | Execution lifecycle, checkpoint, recovery | KEEP (inherently complex) |
| `services/assistant_manager.py` | 907 | Wake word loop, audio state, voice, greeting, event routing, ProactiveEngine | **SPLIT** — separate concerns |
| `frontend/src/App.tsx` | 905 | Root component, state management, audio, WebSocket, tabs, tasks, approvals | **SPLIT** — separate audio and task state |
| `security/approval_manager.py` | 1,350 | Approval lifecycle, attempt binding, crash recovery, schema | KEEP (security boundary) |
| `execution/tools/calling_layer.py` | 1,258 | Tool boundary, schema validation, permissions, locking | KEEP (security boundary) |

---

## 4. Test Infrastructure Issues

### Test-Detection in Production Code

`core/executive_agent.py:50-51`:
```python
if hasattr(pse, "ask_ai_general") and type(pse.ask_ai_general).__name__ in ("MagicMock", "Mock"):
    return pse.ask_ai_general(prompt)
```

This checks whether a function is a MagicMock at runtime — test detection in production. This must be removed.

### Duplicate Utility Functions

`is_valid_contact_name()` appears in BOTH:
- `core/orchestrator.py:175-213`
- `core/harness/harness.py:41-77`

This is an **exact function duplication** between two files. The canonical copy should be in a utility module.

### Duplicate App Display Name Dictionary

`APP_DISPLAY_NAMES` dictionary appears in:
- `core/harness/harness.py:17-29`

This should be in `config/apps.json` (which exists) rather than hardcoded in Python files.
