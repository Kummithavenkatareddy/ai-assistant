# SAM — Phase 9A: Refined Implementation Roadmap (Stage I: Phases 9–14)

**Audit Date:** 2026-11-25  
**Repository Baseline:** Branch `agents-hardening`, Commit `356c5321192bb27d82ffa37c46baff514750006b`  
**Governing Priority:** **FOUNDATION FIRST, CAPABILITIES SECOND.**  
No application-specific Stage II–V capability expansion (autonomous browser workflows, WhatsApp messaging, terminal features, Spotify playback) may precede completion of Stage I exit gates.

---

## Stage I Sequence & Dependency Graph

```mermaid
flowchart LR
    P9["Phase 9B: Orchestration Convergence"] --> P10["Phase 10: Continuous Voice Interaction"]
    P9 --> P11["Phase 11: Intelligence, Context & Intent Routing"]
    P9 --> P12["Phase 12: Agent Roles, Contracts & Planning"]
    P11 --> P12
    P12 --> P13["Phase 13: Trusted Execution & Modular Tool Framework"]
    P10 --> P14["Phase 14: UI Integration, Packaging & Core Validation"]
    P13 --> P14
    P14 --> GATE{"Stage I Exit Gate -> Stage II Web Automation"}
```

---

## Phase 9 (9B+): Production Orchestration Convergence

**Current Reality:** Commit `356c532` already delivered parent lifecycle tracking (`_plan_and_schedule`, `_schedule_parent`, `_finalize_parent`), startup crash/queue recovery in `server/app.py`, and fixed `OUTCOME_TO_TASK_STATE_MAP`. Remaining bypasses and bugs keep convergence incomplete.

### Objectives
1. **Eliminate Legacy Cancellation & Telemetry Bypasses**:
   - Migrate `POST /api/tasks/{task_id}/cancel` (`server/router.py:651-668`) and `WS CANCEL_TASK` (`server/ws.py:416-427`) from `get_task_scheduler().cancel_task()` to `get_orchestrator().cancel_task()` so `DeterministicScheduler` graphs are cancelled and `INVOKING`/`OUTCOME_UNKNOWN` guards (`core/orchestrator.py:596-602`) are enforced.
   - Migrate `GET /api/system/telemetry` (`server/router.py:254-257`), `Orchestrator.get_agents_panel_state()` (`core/orchestrator.py:787-792`), and `Orchestrator.execute_task_graph()` (`core/orchestrator.py:740-747`, currently calling non-existent `schedule_graph` instead of `submit_graph`) off legacy `TaskScheduler`.
2. **Retire `UnifiedInputPipeline` Legacy Fallthroughs**:
   - Remove dead/unsafe Branches 2 (`L262-337`), 3.5 (`L501-543`), and 4 (`L605-925`) in `core/unified_input_pipeline.py` where `self._scheduler = None` (`L28`) causes `AttributeError` at `L875-884`, and `ExecutiveAgent` / `ConversationTaskRouter` still run.
3. **Make Live Task Modification (`modify_task`) Atomic & Scheduler-Safe**:
   - Serialize `Orchestrator.modify_task()` (`core/orchestrator.py:635-704`) against in-flight `_execute_task_worker` execution, cancel or cleanly supersede the running `TaskGraph` in `DeterministicScheduler`, and re-submit the versioned `plan_vN` graph.
4. **Prevent Unbounded Scheduler Memory Growth**:
   - Add bounded retention / eviction of terminal graphs in `DeterministicScheduler` (`core/scheduler/scheduler.py:160-166`: `_graphs`, `_tasks`, `_graph_to_tasks`, `_task_to_graph`, `_graph_results`).
5. **Close Contract & Import Defects**:
   - Add `PARTIALLY_COMPLETED` and `OUTCOME_UNKNOWN` mappings to `CANONICAL_TO_GRAPH_STATUS_MAP` in `contracts/task_state.py:175-189` (currently failing `test_canonical_to_graph_mapping_completeness`).
   - Consolidate duplicate `CancellationToken` in `core/agent_harness.py:169-185` onto `core/cancellation/token.py`.
   - Break the `memory/__init__.py` -> `memory/layered_memory_manager.py` -> `core/task_state_store.py` -> `core/__init__.py` -> `core/context_assembler.py` circular import causing collection failure in `tests/database/test_database_isolation.py`.
6. **Test Alignment & Mixed Concurrency Validation**:
   - Update legacy Phase 7 test fixtures (`tests/execution/test_orchestrator_phase7.py`, `tests/execution/test_production_browser_routing.py`, `tests/workflows/test_orchestration_reliability.py`) that still mock `scheduler.tool_calling_layer`, omit durable admission records, or read removed `TaskGraph.tasks`.
   - Add mixed-workload concurrency stress tests (simultaneous chat + multi-step task + cancellation + approval wait).

### Exit Criteria
- Zero production references in `server/`, `core/unified_input_pipeline.py`, or `services/assistant_manager.py` to legacy `get_task_scheduler()` or `get_executive_agent()`.
- 100% pass across all orchestration, contract, and concurrency tests without circular import errors.

---

## Phase 10: Continuous Voice Interaction

**Current Reality:** Frontend-owned Web Audio (`AudioInputManager.ts` + `AudioPlaybackManager.ts` over `SAM1`/`SAM2` binary WS) works in tests, with browser `echoCancellation: true` enabled. Backend voice concurrency, interruption decoupling, and streaming pipelines remain incomplete.

### Objectives
1. **Non-Blocking Audio Frame Path**:
   - Refactor `ConversationSession._process_turn_async()` (`services/voice/conversation_session.py:632`) so `self._lock` is NOT held across `IntentionalSpeechGate`, `Layer1IntentRouter`, or `UnifiedInputPipeline.submit()` / `MainAgent` / `generate_chat`. Audio frames must continue flowing during LLM, planner, scheduler, and tool calls.
2. **Fix & Differentiate 5 Interruption Semantics**:
   - Fix missing `import threading` in `services/interrupt_router.py:39` (currently raises `NameError` swallowed by `except Exception` at `L42`).
   - Decouple `_handle_barge_in()` (`services/voice/conversation_session.py:596-608`) from `ExecutiveAgent.cancel_active_goal()`.
   - Implement explicit behavior matrix distinguishing:
     1. Speech playback interruption (`cancel_tts_audio_sync` only)
     2. Conversational LLM turn abort (`SessionContext` generation invalidation)
     3. Active background task cancellation (`Orchestrator.cancel_task`)
     4. Active task modification (`Orchestrator.modify_task`)
     5. Concurrent new task submission alongside active background tasks
3. **Incremental Streaming STT & Low-TTFA TTS**:
   - Evaluate promoting `pipelines/voice/streaming_stt_session.py` (`StreamingSTTEngine`) into `ConversationSession` with strict invariant: `PARTIAL_TRANSCRIPT` UI-only, `FINAL_TRANSCRIPT` agent-only.
   - Stream/chunk sentence synthesis cleanly over `SAM2` (`TTSRuntime`) without daemon-thread exit log errors (`ValueError: I/O operation on closed file` seen in `task-209`).
4. **Hardware Disconnect, Echo & Self-Speech Hardening**:
   - Handle `AudioInputManager` `STREAM_INTERRUPTED` auto-recovery UX and verify barge-in false-positive suppression during loud speaker playback.

### Exit Criteria
- Verified non-blocking voice responsiveness (`on_audio_frame` latency unaffected while simulated slow LLM/task runs).
- Speech barge-in stops audio without cancelling unrelated running background tasks.

---

## Phase 11: Intelligence, Context & Intent Routing

**Current Reality:** `MainAgent` handles primary classification, but caller-supplied metadata overrides are trusted, raw text is logged, and legacy `ConversationTaskRouter` / `Layer1IntentRouter` / `FastRouter` overlap.

### Objectives
1. **Remove Trust-Boundary Bypass & PII Logging**:
   - Reject/ignore untrusted external `metadata["intent_decision"]` injection in `core/unified_input_pipeline.py:158-167` (or restrict to internal signed contract type).
   - Redact raw user utterances/document payloads from default info logs (`core/unified_input_pipeline.py:72-78,150,199`).
2. **Consolidate Context & Memory Boundaries**:
   - Ensure `SessionContext` rolling history, `TurnContext`, `TaskContext`, and `MemoryContextBundle` (`memory/layered_memory_manager.py`) connect cleanly without circular imports.
   - Retire `ConversationTaskRouter` state mutations (`core/conversation_task_router.py:818,860,940`) so routers are strictly pure functions (`STATE_OWNERSHIP_MATRIX` compliance).
3. **Clarification & Multi-Turn Follow-Up Convergence**:
   - Replace `PendingInteraction` + `ExecutiveAgent` follow-up path with canonical `TaskStateStore` `WAITING_FOR_USER` resolution routed cleanly through `Orchestrator`.

### Exit Criteria
- Single pure routing pipeline (`Layer 0 deterministic -> MainAgent`) with zero side-effect DB writes during classification.
- Full isolation of conversation turn context from multi-step background task state.

---

## Phase 12: Agent Roles, Contracts & Planning

**Current Reality:** Four typed agent roles exist (`MainAgent`, `PlannerAgent`, `ExecutionAgent`, `VerifierAgent`), but offline/heuristic replanning throws `PlanValidationError` on non-heuristic goals (seen in `test_task_modification_updates_parameters_and_triggers_replanning`), and `DeterministicScheduler` keeps a non-`parent_task_id` legacy branch (`L615`).

### Objectives
1. **Decommission Legacy Scheduler Execution Fallback**:
   - Require `parent_task_id` + `ExecutionAgent` -> `AgentHarness` for all `DeterministicScheduler` nodes (`core/scheduler/scheduler.py:589-615`).
2. **Resilient Planning & Replanning Contracts**:
   - Unify `TaskGraph` / `PlannerOutput` / `PlanProposalContract` field names (`nodes` vs legacy `tasks`).
   - Add deterministic clarification/degradation handling when `PlannerAgent` fails due to offline/provider rate limits (`429`/`401`) rather than crashing `modify_task`.
3. **LLM Provider Connection & Health Resilience**:
   - Pool HTTP sessions across provider instances (`providers/llm/factory.py`) instead of constructing per-call clients (`SAM_ORCHESTRATION_PHASE_8_INTEGRATION_AUDIT.md:47`).

### Exit Criteria
- Every executable step flows through `PlannerAgent -> PlanValidator -> DeterministicScheduler -> ExecutionAgent -> AgentHarness -> ToolCallingLayer -> VerifierAgent`.

---

## Phase 13: Trusted Execution & Modular Tool Framework

**Current Reality:** HMAC capabilities, `trusted_approvals`, `execution_attempts`, hash-chained `approval_audit_log`, `PathSanitizer`, and `ScopedFileSystemPolicy` are strong primitives, but interactive human approval suspend/resume is broken end-to-end and 4 registries fragment tool onboarding.

### Objectives
1. **Repair End-to-End Human Approval Suspend & Resume**:
   - Preserve `ExecutionStatus.WAITING_FOR_CONFIRMATION` in `ExecutionAgent.execute_step()` (`execution/agents/execution_agent.py:788-872`) instead of mapping it to `ExecutionOutcome.FAILED`.
   - Store both parent `task_id` and child `step_task_id` in `trusted_approvals` / `calling_layer.py:615`.
   - Wire `POST /api/approvals/resolve` (`server/router.py`) and `WS RESOLVE_APPROVAL` (`server/ws.py`) to notify `Orchestrator` -> `DeterministicScheduler.confirm_task(child_task_id)` -> atomic resume from `WAITING_FOR_USER` -> `RUNNING`.
2. **Eliminate Fail-Open Capability Exception Handling**:
   - Remove silent `except Exception` fallback (`cap=None`) in `execution/tools/calling_layer.py:677-680` for sensitive operations; fail closed and record audit failure.
3. **Unified Modular Capability Framework**:
   - Merge `ToolRegistry`, `CapabilityRegistry`, `SkillRegistry`, and `VerificationRegistry` metadata registration behind one canonical Capability registration contract (populating `capabilities/` beyond empty `__all__ = []` scaffolding) with built-in dynamic risk, policy rule, and independent verifier declaration.
4. **Windows Handle TOCTOU Hardening**:
   - Validate handle-based / opened-FD verification (`O_NOFOLLOW` / final-path handle comparison) where critical file writes/deletes occur.

### Exit Criteria
- Demonstrated end-to-end pause (`WAITING_FOR_CONFIRMATION`) -> UI/WS `RESOLVE_APPROVAL` -> HMAC claim -> single execution -> independent verification -> `COMPLETED` (and `REJECTED` -> `CANCELLED`/`FAILED` without execution).
- Adding a new capability (`ReferenceCapability` model) requires a single cohesive registration module without editing core orchestrator/router conditionals.

---

## Phase 14: UI Integration, Packaging & Core Framework Validation

**Current Reality:** Frontend React + Vite + Vitest build passes (`52/52` tests, `thinking-orbs@0.3.2` integrated), while `cargo check --manifest-path src-tauri/Cargo.toml --offline` fails when `binaries/sam-backend` sidecar binary is absent.

### Objectives
1. **Desktop Bundling & Tauri Dev/Release Parity**:
   - Resolve `src-tauri/tauri.conf.json` `binaries/sam-backend` check so both developer `cargo check` and packaged release sidecar builds succeed cleanly.
2. **Full UI <-> Canonical Backend Parity**:
   - Verify `TaskList`, `TaskDetailModal`, `ApprovalCard`, `AgentsView`, `SystemDiagnostics`, `OperationalOrb`, and `AudioInputManager`/`AudioPlaybackManager` strictly reflect `Orchestrator`/`TaskStateStore` state over REST + WebSocket (`CANCEL_TASK`, `RESOLVE_APPROVAL`, `/api/tasks`, `/api/system/telemetry`).
3. **Stage I Final Validation Suite**:
   - Clean zero-failure isolated run of core, contract, routing, planning, security, voice, server, E2E, and frontend suites plus Tauri desktop smoke test and multi-hour soak/recovery benchmark.

### Stage I Exit Gate
**All Stage I Phases (9–14) verified green before starting Stage II (Phase 15: Browser Infrastructure).**
