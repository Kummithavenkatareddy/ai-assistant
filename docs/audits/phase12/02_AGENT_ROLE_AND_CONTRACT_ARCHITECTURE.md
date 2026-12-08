# Phase 12 — Agent Role & Contract Architecture

**Phase:** 12  
**Canonical Execution Flow:** `UnifiedInputPipeline` -> `MainAgent` -> `Orchestrator` -> `PlannerAgent` -> `TaskStateStore` -> `DeterministicScheduler` -> `PydanticAIExecutionAgent` -> `AgentHarness` -> `ToolCallingLayer` -> `VerifierAgent`

---

## 1. Strict Role Boundaries Across the 4 Canonical Agents

| Canonical Component | Class / Module | RoutingRole & Policy | Authority & Prohibitions |
| :--- | :--- | :--- | :--- |
| **Triage & Intent Agent** | `MainAgent` (`agents/main_agent.py`) | `RoutingRole.INTENT_ROUTING` -> `RoutingPolicy.CONVERSATIONAL` | Classifies incoming turn (`CHAT`, `ACTIONABLE_TASK`, `TASK_CONTROL`, `TASK_MODIFICATION`, `CLARIFICATION_REQUIRED`, `IGNORE`). Never executes tools, plans DAGs, or grants approvals. |
| **Planning Agent** | `PydanticAIPlannerAgent` (`agents/planner_agent.py`) + `Planner` (`orchestration/planning/planner.py`) | `RoutingRole.TASK_PLANNING` -> `RoutingPolicy.CLOUD_AGENT` (or `CONVERSATIONAL` when `privacy_sensitive=True`) | Proposes typed `PlanProposalContract` (`plan_version`, `steps`, `dependencies`, `preconditions`, `expected_outputs`, `expected_postconditions`, `recovery_eligible`, `constraints_preserved`, `required_inputs`, `unresolved_ambiguities`, `iteration_budget`, `termination_criteria`). Unprivileged proposal-only; must pass `PlanValidator`. |
| **Execution Worker** | `PydanticAIExecutionAgent` (`agents/execution_agent.py`) -> `AgentHarness` -> `ToolCallingLayer` | `RoutingRole.EXECUTION_STEP` -> `RoutingPolicy.CLOUD_AGENT` (local/conversational under privacy) | Executes single scheduler-assigned steps after verifying task/plan identity, dependency completion, and deadline. Tool selection (`ToolSelectionProposal`) recursively rejects forbidden caller flags (`_FORBIDDEN_CALLER_FLAGS`). Propagates explicit `error_type` and `retryable` metadata via `StepExecutionReport`. |
| **Independent Verifier** | `VerifierAgent` (`agents/verifier_agent.py`) | `RoutingRole.VERIFICATION` -> `RoutingPolicy.CLOUD_AGENT` (optional bounded LLM fallback only when `model` is set and deterministic check is inconclusive) | Pure read-only verification against `VerificationRegistry` domain verifiers. Distinguishes `VERIFIED`, `FAILED`, `INCONCLUSIVE`, and `OUTCOME_UNKNOWN`. Rejects hallucinated `evidence_id` references; deduplicates probe calls via per-evidence probe caching; supports read-only `OUTCOME_UNKNOWN` reconciliation without replaying uncertain side effects. |

---

## 2. Deterministic Control & Trust Boundaries

1. **Admission, Validation & State Authority (`Orchestrator` + `PlanValidator` + `TaskStateStore`):**
   - `PlanValidator.validate()` rejects unregistered tools, invalid types (`type` / `type_name`), disallowed enum values, missing required parameters without defaults (preserving `{{step.key}}` dependency templates), dependency cycles, and forged authorization/verification keys before graph scheduling.
   - `Orchestrator` forwards `constraints`, `variables`, and `reasoning_context` into planning; exposes read-only `reconcile_outcome_unknown(task_id)` and bounded closed-loop replanning (`max_replans <= 2`, default `1`) that preserves previously verified steps without re-executing `OUTCOME_UNKNOWN` or pending-approval steps.
2. **Dispatch & Retry Determinism (`DeterministicScheduler` + `ToolCallingLayer`):**
   - Injects verified dependency outputs (`prerequisite_outputs`, `verified_observations`) and `assigned_step` into `ExecutorContext` only after predecessor verification completes.
   - Halts immediately on non-retryable errors (`InvalidArgumentsError`, `CapabilityUnavailableError`, `SecurityPermissionDenied`, `MissingInputError`, or `retryable=False`).
   - Resolves the runtime-scoped `ApprovalManager` (`isinstance(..., ApprovalManager)`) from `tool_calling_layer._get_approval_manager()` to isolate multi-runtime approval bindings.
3. **Persistence Rehydration (`approval_resumption.py` & `durable_recovery.py`):**
   - Uses shared `rehydrate_step_from_reports()` to match `(child.task_id, report.attempt_id)` against persisted `VERIFICATION_REPORT` events, skipping redundant re-verification while still enforcing identity checks.
4. **Provider Privacy & Gateway Discipline (`SamGatewayModel` + `gateway.py`):**
   - `SamGatewayModel.resolve_policy()` selects gateway policy explicitly per `RoutingRole` and `privacy_sensitive`.
   - `providers/llm/gateway.py` blocks ALL cloud fallback queues on private/secret/background payloads even when no local provider is available (`status="blocked"` / `to_provider="NONE"`).
