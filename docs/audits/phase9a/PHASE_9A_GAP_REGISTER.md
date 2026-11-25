# SAM — Phase 9A: Prioritized Engineering Gap Register (P0–P3)

**Audit Date:** 2026-11-25  
**Repository Baseline:** Branch `agents-hardening`, Commit `356c5321192bb27d82ffa37c46baff514750006b`  
**Severity Scale:**
- **P0 (Critical Blocker):** Production safety bypass, broken core invariant, silent control loss, or compilation/startup failure.
- **P1 (High Structural Gap):** Architectural convergence defect, voice/orchestration concurrency block, contract violation, or security gap.
- **P2 (Medium Hardening / Drift):** Operational debt, leaked registry state, observability/UX mismatch, or test-suite drift.
- **P3 (Low / Cleanup):** Dead code removal, minor warnings, or ergonomics.

---

## P0 — Critical Blockers

### GAP-01: REST & WebSocket Cancellation Bypasses `Orchestrator.cancel_task()`
- **Evidence:** `[SOURCE VERIFIED]` | `[PRODUCTION PATH VERIFIED]`
- **Files / Lines:** `server/router.py:651-668` (`cancel_task_endpoint`), `server/ws.py:416-427` (`CANCEL_TASK`), contrast `core/orchestrator.py:596-602` (`cancel_task`).
- **Root Cause:** Both UI/API cancellation entry points still call legacy `get_task_scheduler().cancel_task(task_id, reason=reason)` instead of `get_orchestrator().cancel_task(task_id, reason=reason)`. This leaves active `DeterministicScheduler` graphs running and bypasses the `INVOKING`/`OUTCOME_UNKNOWN` guard against unsafe blind cancellation.
- **Required Fix:** Route both endpoints directly to `get_orchestrator().cancel_task(...)` and add HTTP/WS integration tests confirming running `DeterministicScheduler` nodes abort and `INVOKING` attempts preserve `OUTCOME_UNKNOWN`.

### GAP-02: Human Approval Suspend & Resume Loop Broken End-to-End
- **Evidence:** `[SOURCE VERIFIED]` | `[PRODUCTION PATH VERIFIED]`
- **Files / Lines:** `execution/tools/calling_layer.py:517-532,615`, `execution/agents/execution_agent.py:788-872`, `contracts/agents/execution.py:165-194`, `core/scheduler/scheduler.py:861-863`, `server/router.py` (`/api/approvals/resolve`), `server/ws.py` (`RESOLVE_APPROVAL`).
- **Root Cause:** Three disconnected seams break human-in-the-loop pause/resume:
  1. `ToolCallingLayer.execute_action()` returns `ExecutionStatus.WAITING_FOR_CONFIRMATION`, but `PydanticAIExecutionAgent.execute_step()` inspects only `is_unknown` and `raw_result.success`, collapsing `WAITING_FOR_CONFIRMATION` into `ExecutionOutcome.FAILED`.
  2. `calling_layer.py:615` registers the pending approval against child `step_task_id` without linking parent `task_id` consistently.
  3. `/api/approvals/resolve` and `WS RESOLVE_APPROVAL` update `ApprovalManager` / `ConfirmationManager` / `PendingInteractionManager` but never notify `Orchestrator` or `DeterministicScheduler.confirm_task(child_task_id)`.
- **Required Fix:** Propagate explicit waiting status from `ExecutionAgent` -> `StepExecutionReport` -> `DeterministicScheduler` -> parent `WAITING_FOR_USER`, bind parent+step IDs, and resume `confirm_task` on `RESOLVE_APPROVAL`.

### GAP-03: Unsafe Modification of Live Executing Task Plans (`modify_task`)
- **Evidence:** `[SOURCE VERIFIED]` | `[TEST VERIFIED]`
- **Files / Lines:** `core/orchestrator.py:635-704` (`modify_task`, `replan_task`), `core/planner/planner.py:124-131`.
- **Root Cause:** `modify_task()` versions canonical variables and writes `plan_vN` to `task_plans`, but NEVER serializes against in-flight `_execute_task_worker` execution, NEVER cancels or reconciles the active `TaskGraph` in `DeterministicScheduler`, and NEVER schedules the replacement graph. Additionally, when cloud LLMs fail (`401`/`400`/`429`) and `_try_heuristic_plan()` returns `None` (observed in `test_task_modification_updates_parameters_and_triggers_replanning`), `replan_task()` raises `PlanValidationError`.
- **Required Fix:** Acquire per-task mutation lock, pause/cancel active `DeterministicScheduler` graph safely (respecting `INVOKING` attempts), persist replan or structured clarification fallback, and dispatch `plan_vN`.

### GAP-04: Fail-Open Exception Fallback in Sensitive Capability Issuance
- **Evidence:** `[SOURCE VERIFIED]`
- **Files / Lines:** `execution/tools/calling_layer.py:677-680`, `contracts/tool.py:124`.
- **Root Cause:** Inside sensitive tool execution, an `except Exception as auth_claim_err:` block around capability token issuance logs a warning and falls through to `tool.execute(..., cap=None)`. While `BaseTool.execute` rejects `cap=None` when `subclass_handles_capability=False`, custom subclasses or refactors could silently execute sensitive operations unauthorized.
- **Required Fix:** Fail closed (`ActionResult(success=False, ...)` + audit ledger entry) whenever capability issuance throws an exception on any sensitive tool.

### GAP-05: Missing State Mappings in `CANONICAL_TO_GRAPH_STATUS_MAP`
- **Evidence:** `[SOURCE VERIFIED]` | `[TEST VERIFIED]`
- **Files / Lines:** `contracts/task_state.py:175-189`, `tests/contracts/test_task_state_invariants.py:191`.
- **Root Cause:** `TaskStateEnum.PARTIALLY_COMPLETED` and `TaskStateEnum.OUTCOME_UNKNOWN` were added to `TaskStateEnum` and `OUTCOME_TO_TASK_STATE_MAP` (`contracts/agents/orchestration.py:56-63`), but omitted from `CANONICAL_TO_GRAPH_STATUS_MAP`, causing invariant test failure `Missing graph mapping for PARTIALLY_COMPLETED`.
- **Required Fix:** Define explicit canonical-to-graph mappings for both `PARTIALLY_COMPLETED` and `OUTCOME_UNKNOWN`.

### GAP-06: Tauri Desktop Offline Build Fails on Missing Sidecar Resource
- **Evidence:** `[TEST VERIFIED]` | `[SOURCE VERIFIED]`
- **Files / Lines:** `src-tauri/tauri.conf.json`, `src-tauri/src/backend.rs`.
- **Root Cause:** `cargo check --manifest-path src-tauri/Cargo.toml --offline` fails inside `tauri-build` with `resource path 'binaries\sam-backend' doesn't exist`, blocking native desktop compilation unless a pre-built PyInstaller binary is manually placed first.
- **Required Fix:** Separate dev/source resource bundling or generate a stub/build-profile gate so `cargo check` and `tauri dev` succeed cleanly out of the box.

### GAP-07: Circular Import Crashes `memory` / `core` Package Import Order
- **Evidence:** `[TEST VERIFIED]`
- **Files / Lines:** `memory/__init__.py:50`, `memory/layered_memory_manager.py:33`, `core/task_state_store.py`, `core/__init__.py:6`, `core/context_assembler.py:54`, `tests/database/test_database_isolation.py:11`.
- **Root Cause:** Importing `memory.memory_manager` triggers `memory/__init__.py` -> `memory.layered_memory_manager` -> `core.task_state_store` -> `core/__init__.py` -> `core.context_assembler` -> `from memory.layered_memory_manager import MemoryContextBundle`, raising `ImportError` on partially initialized module.
- **Required Fix:** Use lazy imports or relocate `MemoryContextBundle` into `contracts/context.py` and keep `core/__init__.py` / `memory/__init__.py` lightweight.

---

## P1 — High Structural & Architectural Gaps

### GAP-08: Voice Frame Capture Blocked During LLM Routing / Planning (`ConversationSession._lock`)
- **Evidence:** `[SOURCE VERIFIED]` | `[PRODUCTION PATH VERIFIED]`
- **Files / Lines:** `services/voice/conversation_session.py:632`.
- **Root Cause:** `_process_turn_async()` acquires `self._lock` after `provider.transcribe()` and retains `self._lock` across `IntentionalSpeechGate`, `Layer1IntentRouter`, and `UnifiedInputPipeline.submit("VOICE", ...)` (which runs synchronous `MainAgent.classify_sync()`, `generate_chat()`, or `Orchestrator.submit_task()`). Any incoming audio frames on `on_audio_frame()` contend on `self._lock`, blocking barge-in, VAD, and wake detection during network/LLM latency.
- **Required Fix:** Snapshot/update session turn state under short lock acquisitions and release `self._lock` before invoking `UnifiedInputPipeline.submit()`.

### GAP-09: Broken `InterruptRouter` + Barge-In Coupled to Legacy Goal Cancellation
- **Evidence:** `[SOURCE VERIFIED]` | `[PRODUCTION PATH VERIFIED]`
- **Files / Lines:** `services/interrupt_router.py:1-4,39`, `services/voice/conversation_session.py:596-608`.
- **Root Cause:**
  1. `services/interrupt_router.py:39` calls `threading.current_thread().name` without importing `threading`, raising `NameError` caught at line 42 before `interrupt_speech()` runs.
  2. `ConversationSession._handle_barge_in()` calls `interrupt_speech()` AND `get_executive_agent().cancel_active_goal(reason="Barge-in interrupt")`, conflating speech interruption with active task cancellation rather than separating the 5 required interruption semantics.
- **Required Fix:** Add missing import (or remove `InterruptRouter` duplication), stop coupling TTS barge-in to task cancellation, and wire explicit `Orchestrator.cancel_task` vs `cancel_tts_audio_sync` vs turn generation invalidation.

### GAP-10: Legacy Fallthroughs & Crash Hazard in `UnifiedInputPipeline`
- **Evidence:** `[SOURCE VERIFIED]`
- **Files / Lines:** `core/unified_input_pipeline.py:28,158-167,262-337,501-543,605-925`, `core/conversation_task_router.py:818,860,940`.
- **Root Cause:** `self._scheduler = None` (`L28`), yet fallthrough Branch 4 (`L875-884`) invokes `self._scheduler.create_task(...)` (guaranteed `AttributeError`) after `ConversationTaskRouter` mutates `CanonicalTaskState` directly; Branch 2 mutates canonical state to `CANCELLED` bypassing `Orchestrator`; Branch 3.5 resumes `ExecutiveAgent`.
- **Required Fix:** Remove legacy fallthrough Branches 2, 3.5, and 4 and route clarifications/confirmations purely through `Orchestrator`.

### GAP-11: Untrusted `metadata["intent_decision"]` Bypass & PII Plaintext Logging
- **Evidence:** `[SOURCE VERIFIED]` | `[TEST VERIFIED]` (seen in logs)
- **Files / Lines:** `core/unified_input_pipeline.py:72-78,150,158-167,199`.
- **Root Cause:** `submit()` blindly honors `metadata["intent_decision"]` passed by callers (allowing route bypass) and writes raw user utterances to `INFO` logs (`[REQUEST] User: ...`).
- **Required Fix:** Validate/forbid external `intent_decision` overrides on public ingress and hash/redact sensitive user text from default logs.

### GAP-12: Remaining Production `TaskScheduler` / `ExecutiveAgent` Dependencies
- **Evidence:** `[SOURCE VERIFIED]`
- **Files / Lines:** `server/router.py:254-257` (`/api/system/telemetry`), `core/orchestrator.py:740-747` (`execute_task_graph` calling nonexistent `schedule_graph`), `core/orchestrator.py:787-792` (`get_agents_panel_state` -> `/api/agents`), `services/assistant_manager.py:622-872`, `core/proactive_engine.py:104-105`, `core/conversation_manager.py:593-594`, `execution/drivers/desktop/vision.py:104-112`, `services/action_executor.py:299-301`.
- **Root Cause:** Telemetry, Agents UI state, proactive interruption gating, and legacy loops still inspect `TaskScheduler` or `ExecutiveAgent`, yielding stale metrics or broken `schedule_graph` fallback calls.
- **Required Fix:** Migrate telemetry & `/api/agents` to `Orchestrator` + `DeterministicScheduler` + `TaskStateStore` and remove legacy coordinator imports.

### GAP-13: Four-Way Fragmented Tool / Capability / Skill / Verifier Registration
- **Evidence:** `[SOURCE VERIFIED]`
- **Files / Lines:** `execution/tools/registry.py`, `core/capability_registry.py`, `core/skills/registry.py`, `execution/verification/registry.py`, `capabilities/__init__.py`.
- **Root Cause:** Onboarding one new capability requires touching 4 separate registries plus regex/keyword maps across `MainAgent`, `Layer1IntentRouter`, `FastRouter`, `Planner._try_heuristic_plan`, `ToolRegistry.ALIAS_MAP`, and `PermissionManager`. `capabilities/__init__.py` is an empty scaffold (`__all__ = []`), while `capabilities/browser/capability.py` still references `executor_delegate="ActionExecutor"`.
- **Required Fix:** Unify into a single declarative Capability contract and registration bootstrap in Phase 13.

### GAP-14: `contracts/agents/` Violates Runtime-Neutrality Dependency Rule
- **Evidence:** `[TEST VERIFIED]` | `[SOURCE VERIFIED]`
- **Files / Lines:** `contracts/agents/execution.py:25` (imports `execution.tools.request`), `contracts/agents/intent.py:19` (imports `core.interaction.types`), `tests/architecture/test_architecture_rules.py:100`.
- **Root Cause:** Top-level imports from `execution` and `core` violate SAM's layered dependency rule (`contracts/` must be dependency-free/neutral).
- **Required Fix:** Move shared request/intent enums into `contracts/`.

---

## P2 — Medium Hardening & Operational Debt

### GAP-15: Unbounded In-Memory Registries in `DeterministicScheduler`
- **Evidence:** `[SOURCE VERIFIED]`
- **Files / Lines:** `core/scheduler/scheduler.py:160-166` (`_graphs`, `_tasks`, `_graph_to_tasks`, `_task_to_graph`, `_graph_results`).
- **Root Cause:** Completed/cancelled graphs remain in memory indefinitely over server uptime, creating monotonic heap growth.
- **Required Fix:** Prune terminal graph state from memory cleanly after `on_complete` archival to `TaskStateStore`.

### GAP-16: Duplicate `CancellationToken` Definition in `AgentHarness`
- **Evidence:** `[SOURCE VERIFIED]`
- **Files / Lines:** `core/agent_harness.py:169-185` vs `core/cancellation/token.py:16-100`.
- **Root Cause:** `AgentHarness` defines a local `CancellationToken` without parent-child hierarchy, `can_be_cancelled`, or callbacks supported by `core/cancellation/token.py`.
- **Required Fix:** Remove duplicate class and standardize on `core.cancellation.token.CancellationToken`.

### GAP-17: Streaming STT Prototype Not Integrated Into Active `ConversationSession`
- **Evidence:** `[SOURCE VERIFIED]`
- **Files / Lines:** `pipelines/voice/streaming_stt_session.py`, `services/voice/conversation_session.py`.
- **Root Cause:** Voice path runs complete-utterance STT (`provider.transcribe`) after 800ms end-of-turn silence; incremental partial transcription in `StreamingSTTEngine` is only exercised in isolated tests.
- **Required Fix:** Evaluate and integrate streaming partial transcripts safely in Phase 10 while keeping `FINAL_TRANSCRIPT`-only agent admission invariant.

### GAP-18: Legacy Step Execution Fallback Branch in `DeterministicScheduler`
- **Evidence:** `[SOURCE VERIFIED]`
- **Files / Lines:** `core/scheduler/scheduler.py:589-615`.
- **Root Cause:** Nodes lacking `parent_task_id` still execute via legacy `scheduler.tool_calling_layer` fallback (`else` branch `L615`) rather than `ExecutionAgent -> AgentHarness`.
- **Required Fix:** Enforce `parent_task_id` / `ExecutionAgent` path universally in Phase 12.

### GAP-19: LLM Gateway / Provider Connection Reuse & Offline Planning Resilience
- **Evidence:** `[TEST VERIFIED]` | `[HISTORICALLY REPORTED]`
- **Files / Lines:** `providers/llm/gateway.py`, `providers/llm/factory.py`, `core/planner/planner.py:124-131`.
- **Root Cause:** Providers are instantiated without persistent HTTP client pooling; offline fallback raises `PlanValidationError` instead of bounded clarification/degrade when heuristic patterns miss.
- **Required Fix:** Pool HTTP clients in `providers/llm/` and improve planner fallback behavior in Phase 12.

### GAP-20: Windows Handle-Level Filesystem TOCTOU Not Guaranteed
- **Evidence:** `[HISTORICALLY REPORTED]` | `[SOURCE VERIFIED]`
- **Files / Lines:** `execution/security/path_sanitizer.py`, `security/filesystem_policy.py`.
- **Root Cause:** Path canonicalization checks occur prior to adapter open calls without reparse/handle verification after opening the OS descriptor.
- **Required Fix:** Harden file adapter I/O handle checks in Phase 13.

### GAP-21: Test Suite Drift Across 55 Failing Legacy Tests (`test_orchestrator_phase7.py`, `test_phase2c*`, `test_phase3*`, `test_hardening*`, `TaskGraph.tasks`)
- **Evidence:** `[TEST VERIFIED]`
- **Files / Lines:** `tests/execution/test_orchestrator_phase7.py` (`8` fail), `tests/core/` + `tests/orchestration/` + `tests/architecture/` (`35` fail), `tests/hardening/` + `tests/runtime/test_r1_runtime_smoke.py` (`8` fail), `tests/workflows/test_orchestration_reliability.py` (`2` fail), `tests/execution/test_production_browser_routing.py` (`1` fail).
- **Root Cause:** Tests assert removed `TaskGraph.tasks`, legacy `Orchestrator.process_turn`, `TaskScheduler.create_task`, `ExecutiveAgent`, or pre-Phase-9 permissive `recover_durable_queue` behavior.
- **Required Fix:** Migrate valid behavioral assertions onto Phase 9+ contracts and archive/remove obsolete pre-convergence mocks.

### GAP-22: 110 Historical Parked Records in Production DB Snapshot + Unused `conversation_sessions` Table
- **Evidence:** `[SOURCE VERIFIED]` (read-only DB inspection) | `[HISTORICALLY REPORTED]`
- **Files / Lines:** `database/memory.db` (`canonical_tasks`: `110` `WAITING_FOR_USER`, `1` `task_plans`, `0` `conversation_sessions`).
- **Root Cause:** Pre-Phase-9 `canonical_tasks` rows lacked durable `REQUEST_ACCEPTED` / `task_plans` rows and were parked to `WAITING_FOR_USER` on startup recovery. Conversation session persistence table exists but has 0 persisted rows.
- **Required Fix:** Provide safe operator cleanup/archival utility in Phase 14 (without silent deletion) and decide session persistence policy in Phase 11.

---

## P3 — Low / Cleanup

### GAP-23: Background `TTSRuntime` Daemon Logs to Closed Stream on Shutdown
- **Evidence:** `[TEST VERIFIED]` (`task-209`)
- **Files / Lines:** `pipelines/voice/tts_runtime.py:48,366`.
- **Root Cause:** Daemon worker thread emits `logger.info` during interpreter shutdown after pytest closes capture streams (`ValueError: I/O operation on closed file`).
- **Required Fix:** Wait cleanly or guard logging against shutdown flag on `TTSRuntime.stop()`.

### GAP-24: `laya` Checkpoint Calibration Warning
- **Evidence:** `[TEST VERIFIED]` (`task-209`, `task-233`)
- **Files / Lines:** `core/conversation_task_router.py` / `agent/Lib/site-packages/laya/agent.py:1668`.
- **Root Cause:** `laya` model emits `RuntimeWarning` for uncalibrated temperatures (`choice:11+`). Track when deprecating/replacing `ConversationTaskRouter` in Phase 11.
