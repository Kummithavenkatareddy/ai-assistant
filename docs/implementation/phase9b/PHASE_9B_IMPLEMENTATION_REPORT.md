# SAM — Phase 9B Implementation Report

**Phase:** Phase 9B — Critical Security, State Contracts & Core Dependency Stabilization  
**Branch:** `agents-hardening`  
**Base Commit:** `356c5321192bb27d82ffa37c46baff514750006b`  
**Strategy:** FOUNDATION FIRST, CAPABILITIES SECOND  

---

## 1. Scope Implemented

Phase 9B resolved five bounded prerequisite defects identified during the Phase 9A architecture audit before Phase 9C (Single Production Execution Authority) and Phase 9D–14+:

1. **WP1 (`GAP-04`)**: Eliminate fail-open behavior during sensitive capability issuance and enforce fail-closed sensitive tool execution.
2. **WP2 (`GAP-05`)**: Complete canonical and task-graph state mappings (`PARTIALLY_COMPLETED`, `OUTCOME_UNKNOWN`) without losing outcome semantics.
3. **WP3 (`GAP-07`)**: Resolve the `memory` / `core` circular import across arbitrary import orders.
4. **WP4 (`GAP-11`)**: Close untrusted caller-supplied `intent_decision` and control-metadata bypasses and remove default plaintext logging of user text and secrets.
5. **WP5 (`GAP-14`)**: Restore runtime-neutral `contracts` imports in `contracts/agents/intent.py` and `contracts/agents/execution.py`.

Out-of-scope Phase 9C+ work packages (such as removing the legacy execution route/scheduler, full human approval suspend/resume orchestration UI wiring, live plan modification/supersession, Tauri sidecar packaging, voice runtime lock/barge-in, and capability registry unification) were intentionally deferred.

---

## 2. Work Package Implementation Details

### 2.1 WP1 (`GAP-04`) — Fail-Closed Sensitive Execution & Capability Issuance

- **[security/capability.py](file:///c:/Users/kvred/projects/ai-assistant/security/capability.py)**:
  - Hardened capability verification so `_consumed_capability_ids` is always checked under lock before returning, even when `consume=False`.
- **[contracts/tool.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/tool.py)**:
  - Hardened `BaseTool.execute()` so sensitive tools always require `capability is not None` and verify the capability via `signer.verify_capability(..., consume=(not subclass_handles_capability))`, regardless of subclass signature.
  - Added single-use enforcement in a `finally:` block to mark `capability_id` consumed even when custom tool subclasses inspect or accept the `capability` parameter themselves.
- **[execution/tools/calling_layer.py](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/calling_layer.py)**:
  - In `execute_call`: validates caller security (`validate_caller_security`) prior to any cache lookup and bypasses `_idempotency_cache` / `_request_cache` reads and writes for sensitive operations.
  - In `execute_action`: eliminated the fail-open `except Exception` pass-through (`cap=None`). Missing `approval_id`, missing/`None` `audit_ledger`, capability verification failure, or `ApprovalManager` claim/storage/audit/signer errors now fail closed before invoking the tool adapter.
  - Verifies signed `cap` (`consume=False`) prior to `record_capability_issued` and `record_invoking_boundary`, entering `tool.execute` only when `invoking_persisted == True` and `cap is not None`.
  - Preserves `OUTCOME_UNKNOWN` on exceptions or uncertain outcomes raised after the `INVOKING` boundary rather than collapsing to `FAILED`.

### 2.2 WP2 (`GAP-05`) — Lossless Canonical & Graph State Mappings

- **[contracts/task_state.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/task_state.py)**:
  - Added `PARTIALLY_COMPLETED` and `OUTCOME_UNKNOWN` to both `CANONICAL_TO_GRAPH_STATUS_MAP` and `GRAPH_TO_CANONICAL_STATUS_MAP`.
  - Added `OUTCOME_UNKNOWN` to `CANONICAL_TO_ATTEMPT_STATUS_MAP`.
- **[core/task_graph/states.py](file:///c:/Users/kvred/projects/ai-assistant/core/task_graph/states.py)**:
  - Added `PARTIALLY_COMPLETED` (terminal) and `OUTCOME_UNKNOWN` (non-terminal uncertain) plus `is_settled` property to `TaskStatus` and updated `LEGAL_TASK_TRANSITIONS`.
- **[contracts/task_graph.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/task_graph.py)**:
  - Added `PARTIALLY_COMPLETED` (terminal) and `OUTCOME_UNKNOWN` (non-terminal) to contract `TaskStatus` and `LEGAL_TASK_TRANSITIONS`.
- **[core/task_graph/task_graph.py](file:///c:/Users/kvred/projects/ai-assistant/core/task_graph/task_graph.py)**:
  - Updated `get_ready_tasks()` to skip tasks where `task.status.is_settled` is true so `OUTCOME_UNKNOWN` steps are never automatically re-queued or retried.
- **[core/scheduler/scheduler.py](file:///c:/Users/kvred/projects/ai-assistant/core/scheduler/scheduler.py)**:
  - Updated settled checks, child uncertain transitions (`task.transition_to(TaskStatus.OUTCOME_UNKNOWN, ...)` without collapsing to `FAILED` / `TASK_FAILED`), dependency checks (`dep.status != TaskStatus.OUTCOME_UNKNOWN`), and parent finalization (`all((t.is_terminal or t.status == TaskStatus.OUTCOME_UNKNOWN) for t in tasks)`) so parent tasks finalize as `OUTCOME_UNKNOWN` rather than losing uncertainty semantics.

### 2.3 WP3 (`GAP-07`) — Resolve `memory` / `core` Circular Import

- **[core/context_assembler.py](file:///c:/Users/kvred/projects/ai-assistant/core/context_assembler.py)** & **[core/agent_harness.py](file:///c:/Users/kvred/projects/ai-assistant/core/agent_harness.py)**:
  - Moved `from memory.layered_memory_manager import MemoryContextBundle` under `if TYPE_CHECKING:`.
- **[memory/layered_memory_manager.py](file:///c:/Users/kvred/projects/ai-assistant/memory/layered_memory_manager.py)**:
  - Moved `TaskStateStore` import under `if TYPE_CHECKING:` and deferred `from core.task_state_store import get_task_state_store` inside `LayeredMemoryManager.__init__`.

### 2.4 WP4 (`GAP-11`) — Input Ingress Trust Boundary & Privacy Hygiene

- **[core/unified_input_pipeline.py](file:///c:/Users/kvred/projects/ai-assistant/core/unified_input_pipeline.py)**:
  - Added `_UNTRUSTED_CONTROL_METADATA_KEYS` sanitization on public `submit()` to strip caller-supplied control keys (`intent_decision`, `intent_type`, `interaction_decision`, `interaction_type`, `confirmation_resolved`, `task_id`, `parent_task_id`, `attempt_id`, `approval_id`, `capability`, `confirmed`, `bypass_approval`, etc.).
  - Removed the metadata `intent_decision` trust bypass from `submit()` so `MainAgent.classify_sync` always runs on untrusted input.
  - Added an internal typed entry point `_submit_preclassified(source, text, intent_decision: IntentDecisionContract, metadata)`.
  - Extracted `_dispatch_classified_submission` with explicit allowlist validation failing closed (`INPUT_REJECTED`) on malformed or unsupported decisions rather than falling through to legacy branches; disabled legacy Branch 2 (`if False`).
  - Removed raw user utterance text from default logs and `emit_event` telemetry payloads, gating full content logging behind opt-in `SAM_DIAGNOSTIC_LOG_CONTENT=1`.
- **[execution/agents/main_agent.py](file:///c:/Users/kvred/projects/ai-assistant/execution/agents/main_agent.py)** & **[services/voice/conversation_session.py](file:///c:/Users/kvred/projects/ai-assistant/services/voice/conversation_session.py)**:
  - Replaced raw `user_text` / `submission_text` logging in INFO logs with character length metadata.

### 2.5 WP5 (`GAP-14`) — Runtime-Neutral Agent Contracts

- **[contracts/decision_routing.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/decision_routing.py)** & **[core/interaction/types.py](file:///c:/Users/kvred/projects/ai-assistant/core/interaction/types.py)**:
  - Moved canonical `InteractionType` and `InteractionDecision` definitions to `contracts/decision_routing.py` and replaced the `core/interaction/types.py` copies with backward-compatible re-exports.
- **[contracts/agents/intent.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/agents/intent.py)**:
  - Updated import from `core.interaction.types` to `contracts.decision_routing`.
- **[contracts/action_schema.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/action_schema.py)** & **[execution/tools/request.py](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/request.py)**:
  - Moved canonical `ToolCallRequest` (with `TYPE_CHECKING` guard for `CancellationToken`) and `ExecutionRequest = ToolCallRequest` alias to `contracts/action_schema.py`, exporting them via `__all__`.
  - Converted `execution/tools/request.py` to re-export `ToolCallRequest` (and `CancellationToken` for compatibility).
- **[contracts/agents/execution.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/agents/execution.py)**:
  - Updated import from `execution.tools.request` to `contracts.action_schema`.

---

## 3. Modified & Added Files Inventory

- **Tracked files modified:** 20 files (`+729 / -396` lines per `git diff --stat`), zero staged changes, zero whitespace issues (`git diff --check` clean), zero changes to `database/memory.db`, SQLite WAL/SHM files, or manifests.
- **New Phase 9B test suites added (4 files):**
  - [tests/security/test_phase9b_fail_closed_execution.py](file:///c:/Users/kvred/projects/ai-assistant/tests/security/test_phase9b_fail_closed_execution.py)
  - [tests/security/test_phase9b_input_trust_and_privacy.py](file:///c:/Users/kvred/projects/ai-assistant/tests/security/test_phase9b_input_trust_and_privacy.py)
  - [tests/contracts/test_phase9b_state_contracts.py](file:///c:/Users/kvred/projects/ai-assistant/tests/contracts/test_phase9b_state_contracts.py)
  - [tests/contracts/test_phase9b_dependencies_and_contracts.py](file:///c:/Users/kvred/projects/ai-assistant/tests/contracts/test_phase9b_dependencies_and_contracts.py)
