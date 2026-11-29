# Phase 8 integration audit

Date: 2026-11-23. Initial inspection of the actual working tree, including staged Phase 1–7 work. Those staged changes are preserved. No Phase 0–7 orchestration delivery reports were found in the repository (including ignored files searched by phase/report name); phase-labelled tests and implementation are evidence, not proof of completion.

| Component | Expected responsibility | Actual implementation | Integration status | Defects |
|---|---|---|---|---|
| Main Agent | Request classification | execution/agents/main_agent.py through UnifiedInputPipeline | Partial | Caller metadata can supply intent decision; production action branch still uses legacy scheduler |
| Planner | Plan generation | planner_agent.py plus TaskGraphPlanner and deterministic direct plans | Partial | Orchestrator.plan_task_graph uses TaskGraphPlanner; typed Planner getter does not establish production use |
| Executor | Assigned steps | ExecutionAgent; scheduler calls prepare_execution/evaluate_result and ToolCallingLayer | Partial | Scheduler bypasses typed step entry point and AgentHarness |
| Verifier | Independent verification | VerifierAgent and VerificationRegistry | Partial | Correct verifier implementation alone does not establish parent lifecycle convergence |
| Orchestrator | Lifecycle coordination | core/orchestrator.py | Incomplete | Async submit lacks parent finalization; recovery reports actions without performing them; fallback can report success without execution |
| Scheduler | Work dispatch | core/scheduler/scheduler.py and core/task_scheduler.py | Conflicting authorities | Production input still reaches legacy scheduler; duplicate graph overwrite; claim exception fails open |
| TaskStateStore | Durable state | core/task_state_store.py, canonical_tasks and legacy tasks | Partial | Claims use per-instance lock; read-before-write not protected by immediate transaction; lease expiry permits redispatch |
| ApprovalManager | Authorization | security/approval_manager.py; ConfirmationManager bridges legacy UI | Partial | Trusted capability architecture exists; full production task/step binding still needs validation |
| AgentHarness | Controlled execution | core/agent_harness.py, legacy scheduler | Partial | DeterministicScheduler directly invokes ToolCallingLayer |
| ToolCallingLayer | Tool security boundary | execution/tools/calling_layer.py | Partial | Caller flag scan silently stops at nesting limit |
| Frontend | User interaction | React App, TaskList, websocketService; Tauri sidecar; FastAPI router/ws | Partial | Reconnect INITIAL_STATE does not refresh tasks/approvals; snapshots and live events lack universal sequence reconciliation |
| PermissionManager | Deterministic policy | security/permission_manager.py | Present | Full adapter bypass audit still required |
| SecurityAuditLedger | Tamper-evident audit | security/audit_ledger.py | Present | Full crash/failure injection matrix still required |
| ExecutionCapability | Single-use process/attempt authorization | security/capability.py | Present | Concurrent consumption and cross-process invariants require execution evidence |
| Provider gateway | Provider routing | providers/llm/gateway.py and pydantic_ai_adapter.py | Partial | Error sanitizer omits XAI and reveals fragments of keys |
| Contracts | Versioned agent messages | contracts/agents/*.py | Partial | Production compatibility paths still pass dictionaries |
| Startup/recovery | Resume durable work safely | server/app.py runs ApprovalManager sweep | Incomplete | No call to Orchestrator.recover_durable_queue on startup |

## Production path findings

REST `/api/commands` -> UnifiedInputPipeline -> MainAgent -> CHAT fast path, or legacy orchestration arbitration -> TaskScheduler.create_task. TEXT in V2 mode instead starts a daemon thread into production_adapter; voice does not take that same branch. `Orchestrator.submit_task` is not the authoritative application input path. Merely wiring it in would strand async parent tasks and change working integrations before their lifecycle is sound.

`DeterministicScheduler` has an in-memory graph registry and durable dispatch claims, but the worker logs claim exceptions and proceeds. Resubmitting a graph overwrites event/result/cancellation registries. Early resource-acquisition failure can reach finally before timeout_timer/dispatch_claim are assigned. These are concrete defects suitable for bounded fixes.

Recovery currently recreates a PLANNING request with a new task ID; several other branches only append descriptions such as RESUMED_VERIFICATION. Startup approval sweep cannot substitute for parent lifecycle recovery. Lease expiry is not proof that an external operation did not happen.

## Baseline

Evidence is under scratch/phase8. Python 3.14 full collection and suite invocation encounter native grpc import exception 0xc0000008. Pre-importing grpc permits core scheduler import; focused validation is being attempted with that workaround. Frontend build passes (large bundle warning); offline cargo check passes; frontend baseline has 21 passing tests. No configured Python lint/type checker was found in pytest.ini, requirements.txt, or a pyproject.toml.

## Release gate

Initial classification: NOT READY. Phase 7 integration is not complete. Full-system acceptance cannot be claimed until the dual production routes, parent lifecycle finalization, recovery, and typed execution/harness convergence are resolved and tested. Bounded hardening must not disguise those remaining blockers.

## Follow-up implementation findings

The native exception diagnostics did not always terminate the test process: baseline collection eventually reported 602 collected / 91 collection errors; baseline full invocation reported 53 collection errors. The grpc pre-import workaround enabled the focused suite (500 pass / 5 fail initially). See delivery report for final commands and results.

Phase 8 fixes duplicate scheduler admission, claim fail-open and cleanup, cross-instance claim serialization, uncertain/completed-work claim rejection, uncertain cancellation reporting, absent-executor false success, over-deep security metadata acceptance, incomplete provider-secret redaction, reconnect refresh, and stale task snapshots. It does not replace the legacy production path or establish all acceptance criteria.

Additional remaining findings: PARTIALLY_COMPLETED maps to canonical COMPLETED and OUTCOME_UNKNOWN maps to FAILED in contracts/agents/orchestration.py; parent and step IDs are not consistently linked by graph conversion; pipeline TASK_CONTROL directly transitions cancellation outside Orchestrator.cancel_task; scheduler registries retain completed graphs indefinitely; provider factory constructs providers per call (connection reuse not proven). Raw request text is logged by UnifiedInputPipeline, so message/document privacy is not established. Filesystem path resolution and policy checks do not constitute a demonstrated Windows handle-based TOCTOU guarantee. These remain release blockers or material validation gaps, not passing findings.
