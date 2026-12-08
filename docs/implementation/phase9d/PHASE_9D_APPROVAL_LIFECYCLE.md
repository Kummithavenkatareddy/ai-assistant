# SAM — Phase 9D Durable Human Approval Lifecycle

**Authoritative Coordination Layer:** `Orchestrator` ([core/orchestrator.py](file:///c:/Users/kvred/projects/ai-assistant/core/orchestrator.py))  
**Authoritative Execution Layer:** `DeterministicScheduler` ([core/scheduler/scheduler.py](file:///c:/Users/kvred/projects/ai-assistant/core/scheduler/scheduler.py))  
**Authoritative Durable Store:** `ApprovalManager` ([security/approval_manager.py](file:///c:/Users/kvred/projects/ai-assistant/security/approval_manager.py)) + `TaskStateStore` ([core/task_state_store.py](file:///c:/Users/kvred/projects/ai-assistant/core/task_state_store.py))

---

## 1. End-to-End State Machine

```
Canonical Parent Task:
  CREATED -> QUEUED -> PLANNING -> RUNNING
    |-- (all steps settled) ---------> VERIFYING -> COMPLETED | FAILED | PARTIALLY_COMPLETED | OUTCOME_UNKNOWN
    |-- (step needs confirmation) ---> WAITING_FOR_USER
          |-- (approved, Scenario A/B) -> RUNNING -> VERIFYING -> ...
          |-- (denied, Scenario A/B) ---> RUNNING -> VERIFYING -> FAILED | PARTIALLY_COMPLETED
          |-- (expired while parked) ---> EXPIRED
          |-- (cancelled by user) ------> CANCELLED
          |-- (crash during INVOKING) --> OUTCOME_UNKNOWN
```

Child step execution attempts map `EXECUTOR_APPROVAL_REQUIRED` / `ActionResult.requires_confirmation == True` into `ExecutionOutcome.WAITING_FOR_CONFIRMATION`.

---

## 2. Non-Blocking Suspension Flow (WP3)

1. `PydanticAIExecutionAgent.execute_step()` binds a unique `attempt_id` (`StepExecutionRequest`) and invokes `ToolCallingLayer`.
2. When a `DANGEROUS` tool is executed inside an orchestrated step (`caller_type == "agent_executor"` with canonical metadata) and lacks a matching valid `APPROVED` row:
   - `ToolCallingLayer._derive_canonical_resource_id()` computes the deterministic resource identifier from tool + normalized parameters.
   - If the tool raises confirmation requirement (no valid approved grant), `ToolCallingLayer` returns `ActionResult(success=False, error_code="APPROVAL_REQUIRED", requires_confirmation=True, confirmation_id=..., error_data={"approval_id": ..., ...})` after recording a deduplicated `PENDING` entry in `ApprovalManager` (`create_pending_approval`).
   - Worker threads NEVER block waiting on human input.
3. `PydanticAIExecutionAgent` preserves `ExecutionOutcome.WAITING_FOR_CONFIRMATION` cleanly in `StepExecutionReport`.
4. `DeterministicScheduler._execute_task_worker()`:
   - Recognizes `WAITING_FOR_CONFIRMATION`, stops retries, releases any acquired resource locks (`ResourceManager`), and finalizes the active dispatch claim with `SUSPENDED_WAITING_APPROVAL`.
   - Calls `_handle_task_outcome()` -> `_sync_parent_after_step_change()`, placing the child `Task` in `WAITING_FOR_USER` and syncing parent canonical state to `WAITING_FOR_USER` once no independent ready sibling steps remain (`Scenario` multi-step preservation).

---

## 3. Resolution Pathways & Resumption Scenarios (WP4–WP7)

Every external resolution vector converges on `Orchestrator.resolve_approval()`:

| Vector | Entrypoint | Session / Authorization Binding |
|---|---|---|
| HTTP REST | `POST /api/approvals/resolve` ([server/router.py](file:///c:/Users/kvred/projects/ai-assistant/server/router.py)) | Session-derived caller identity (`default_session` when single-user desktop mode; rejects spoofed mismatches) |
| WebSocket | `RESOLVE_APPROVAL` ([server/ws.py](file:///c:/Users/kvred/projects/ai-assistant/server/ws.py)) | Bound connection `session_id` |
| Conversational (Voice/Text) | `UnifiedInputPipeline._submit_preclassified()` ([core/unified_input_pipeline.py](file:///c:/Users/kvred/projects/ai-assistant/core/unified_input_pipeline.py)) | `TEXT` / `VOICE` trusted sources only (`IntentType.IGNORE` for untrusted sources) |
| Legacy Adapter | `ConfirmationManager.resolve_with_answer()` / `resolve_explicit()` ([core/confirmation_manager.py](file:///c:/Users/kvred/projects/ai-assistant/core/confirmation_manager.py)) | Delegates approval state & resolution cleanly |

### Scenario A — Same-Process Live Graph Suspension
- `Orchestrator.resolve_approval()` validates `session_id`, parent/step/plan/plan_version, and payload digest via `ApprovalManager.record_human_decision()`.
- Detects live `TaskGraph` in `DeterministicScheduler.inspect_graph(plan_id)`.
- On `APPROVED`: binds approval, transitions child step out of `WAITING_FOR_USER` and parent `WAITING_FOR_USER -> RUNNING`, wakes `scheduler.resume_task()` with a fresh execution attempt, re-enters `ToolCallingLayer` which verifies & consumes the durable approval inside `claim_approval_for_attempt()`, mints short-lived HMAC `ToolCapability`, and executes the sensitive tool + verifier.
- On `REJECTED`: marks the suspended child step failed (`APPROVAL_REJECTED`), checks remaining dependencies / sibling steps, and transitions parent cleanly through `_sync_parent_after_resumption()`.

### Scenario B — Post-Restart / Cold-Start Resumption (No Live Graph)
- When `inspect_graph(plan_id)` returns `None` (e.g., after server restart), `_resume_parked_parent_with_approval()` loads the persisted `task_plans` payload (`save_task_plan`), reconstructs the `TaskGraph` via `_contract_to_task_graph()`, preserves prior `COMPLETED` verified steps, re-queues only unfinished/approved work, and calls `scheduler.submit_graph()`.
