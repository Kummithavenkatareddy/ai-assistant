# Phase 12 — Implementation & Acceptance Report

**Phase:** 12 — Agent Roles, Responsibilities, Adaptive Planning & Execution Contracts  
**Status:** **ACCEPTED (Verification & T0–T3 + T4 Probe Complete)**  
**Date:** 2026-12-08  

---

## 1. WP0 Prerequisite Gate Summary (Phase 11 Closure, Privacy & Server Identity)

1. **Phase 11 Closure:** Updated [05_PHASE_11_EXECUTIVE_SUMMARY_AND_PHASE12_HANDOFF.md](file:///c:/Users/kvred/projects/ai-assistant/docs/audits/phase11/05_PHASE_11_EXECUTIVE_SUMMARY_AND_PHASE12_HANDOFF.md), [01_MEMORY_VALIDATION_CLOSURE.md](file:///c:/Users/kvred/projects/ai-assistant/docs/audits/phase11re/01_MEMORY_VALIDATION_CLOSURE.md), and [02_FOCUSED_ACCEPTANCE.csv](file:///c:/Users/kvred/projects/ai-assistant/docs/audits/phase11re/02_FOCUSED_ACCEPTANCE.csv) to `PASSED` (`5/5` owner live acceptance) while distinguishing the three evidentiary sources (the uploaded Dec 8 `18:12:19–18:15:30` trace in `logs/sam.log` / `logs/sam.log.1`, owner-reported typed Dart clarification, and automated WebSocket cross-modal test `S11RE-06`).
2. **Background Cloud Privacy Gate:** Live trace inspection confirmed `bg_8e12b923` triggered an unprompted OpenRouter summarization call at `18:15:06.109` on `[DesktopContextManager]`. Hardened `memory/episodic_memory.py` (window/URL/file sanitization, `contains_private_content` marker, episode metadata scanning) and `providers/llm/gateway.py` (`_is_private_or_secret_payload()` blocking ALL cloud fallback routes when `privacy_sensitive=True` or private/secret markers appear, fixing the empty `local_only=[]` fallthrough bug under `CLOUD_AGENT` as well as private `generate_embeddings` cloud calls).
3. **Server-Established Identity Binding:** Hardened `server/auth.py` (`resolve_server_user_id()`), `server/ws.py` (`_client_bound_users`, `SESSION_MISMATCH` enforcement on `RESOLVE_APPROVAL` and `CANCEL_TASK`), and `server/router.py` (overriding client-supplied `user_id` on `POST /api/commands` without mutating unrelated metadata).

---

## 2. Confirmed Source-Level Gaps Addressed in WP1–WP6

| Area | Gap Identified | Remediation Implemented |
| :--- | :--- | :--- |
| **Planner Contracts & Validation** | `StepPlanContract` lacked recursive forbidden-flag scanning and richer precondition/output/recovery metadata; `PlanValidator` skipped parameter type/enum checks, didn't honor `ToolParameter.type_name`, could propagate `MagicMock` attributes in test mocks, and trusted plan-supplied `permission_level` instead of `ToolRegistry`. | Hardened `contracts/agents/planning.py` (`_FORBIDDEN_PLAN_META_KEYS`, `preconditions`, `expected_outputs`, `recovery_eligible`, `plan_version`, `iteration_budget`, `termination_criteria`, full `from_planner_output` round-trip); updated `orchestration/planning/validator.py` (`validate()` forbidden scan, alias/type/enum validation preserving `{{...}}` dependency templates, authoritative `tool_obj.permission_level`, mock-safe type checks). |
| **Planner Grounding & Heuristics** | `PlannerAgent.build_tool_catalogue()` omitted typed schemas; `Planner.plan()` lacked direct `constraints`/`variables` acceptance and fell back too quickly on compound multi-clause requests; `Orchestrator.plan_task_graph` dropped request constraints. | Enriched `agents/planner_agent.py` with `parameter_schemas`, `CapabilityRegistry` lookup, and registry grounding; updated `orchestration/planning/planner.py` multi-clause heuristic DAG synthesis & validated `replan()`; wired constraints/variables through `orchestration/orchestrator.py`. |
| **Execution Context & Failure Taxonomy** | `DeterministicScheduler` didn't forward verified predecessor outputs/observations into `ExecutorContext`; `StepExecutionReport.to_action_result()` dropped `error_type` and `retryable=False`, allowing non-retryable `InvalidArgumentsError` steps to retry blindly; `ToolSelectionProposal` checked only top-level keys. | Populated `prerequisite_outputs`, `verified_observations`, `assigned_step`, and `deadline` in `orchestration/scheduling/scheduler.py`; preserved `error_type` and `retryable` across `agents/execution_agent.py` & `contracts/agents/execution.py`; upgraded `ToolSelectionProposal` to recursive `_find_forbidden_key` validation. |
| **Scheduler Isolated Approval Binding** | `DeterministicScheduler._ensure_pending_approval_for_step()` resolved global `get_approval_manager()` instead of `tool_calling_layer._get_approval_manager()`, causing `ProcessInstanceMismatchError` in isolated runtimes. | Updated `orchestration/scheduling/scheduler.py` to prefer the bound `tool_calling_layer._get_approval_manager()` when an `ApprovalManager` instance is attached. |
| **Verification & Closed-Loop Recovery** | `VerifierAgent._reconcile_outcome_unknown` clobbered target tool parameters with `result_data`; deterministic verification invoked domain verifiers twice per check; `OutcomeEvaluationService` treated `"UNAVAILABLE"`/`""` as verified; `approval_resumption.py` and `durable_recovery.py` re-verified already-verified steps; no `reconcile_outcome_unknown` or bounded closed-loop replanning existed. | Fixed parameter preservation and added `evidence_id`-keyed probe deduplication plus bounded `SamGatewayModel` LLM assessment support in `agents/verifier_agent.py`; removed `"UNAVAILABLE"`/`""` bypass in `orchestration/lifecycle/outcome_evaluator.py`; extracted `rehydrate_step_from_reports` for `approval_resumption.py` & `durable_recovery.py`; implemented `Orchestrator.reconcile_outcome_unknown()` and bounded (`max_replans <= 2`, default `1`) closed-loop replanning (`_should_auto_replan` / `_build_corrective_replan`). |
| **Role-Aware Model Selection** | `SamGatewayModel` ignored agent role and privacy flags when resolving `RoutingPolicy`, and lacked an inspectable `resolve_policy()` accessor. | Added `RoutingRole` -> `RoutingPolicy` resolution and `resolve_policy()` to `providers/llm/pydantic_ai_adapter.py`, wired across `MainAgent`, `PlannerAgent`, `ExecutionAgent` (exposed via `.model`), and `VerifierAgent`. |

---

## 3. Modified & Added Files

- **Contracts:** `contracts/agents/planning.py`, `contracts/agents/execution.py`
- **Agents:** `agents/main_agent.py`, `agents/planner_agent.py`, `agents/execution_agent.py`, `agents/verifier_agent.py`
- **Orchestration & Scheduling:** `orchestration/orchestrator.py`, `orchestration/planning/planner.py`, `orchestration/planning/validator.py`, `orchestration/scheduling/scheduler.py`, `orchestration/lifecycle/approval_resumption.py`, `orchestration/lifecycle/outcome_evaluator.py`, `orchestration/recovery/durable_recovery.py`
- **Providers, Memory & Server:** `providers/llm/gateway.py`, `providers/llm/pydantic_ai_adapter.py`, `memory/episodic_memory.py`, `server/auth.py`, `server/ws.py`, `server/router.py`
- **Tests & Docs:** `tests/services/test_phase12_wp0_gate.py`, `tests/services/test_phase12_agent_acceptance.py`, `docs/audits/phase11/05_PHASE_11_EXECUTIVE_SUMMARY_AND_PHASE12_HANDOFF.md`, `docs/audits/phase11re/01_MEMORY_VALIDATION_CLOSURE.md`, `docs/audits/phase11re/02_FOCUSED_ACCEPTANCE.csv`, `docs/audits/phase12/*`

---

## 4. Verification Summary

- **WP0 Prerequisite Gate (`tests/services/test_phase12_wp0_gate.py`, `test_fastapi_server.py`, `test_websocket_bridge.py`, `test_phase11re_memory_validation.py`):** Verified (`31 passed`).
- **WP7 Targeted Acceptance (`tests/services/test_phase12_agent_acceptance.py`):** **16/16 passed** (`S01`–`S16`) in `13.02s`.
- **Non-Mocked Live Model Probe (`T4`, `scratch/probe_12_live_model.py`):** Executed end-to-end against real `Qwen3-4B-Instruct-2507` on `GPU` (`LOCAL_CONVERSATION`) with isolated temp SQLite and controlled read-only tool `probe.echo`: exited `0`, `outcome=COMPLETED`, `completed_steps=['task_probe_t4:v1:step_1']`, `tool_calls=[{'message': 'hello phase 12'}]`.
- **Impacted T1–T3 Suites (Post-Final-Edit):** **`300 passed in 169.51s`** (`tests/services/test_phase12_wp0_gate.py`, `tests/services/test_phase12_agent_acceptance.py`, `tests/execution/test_orchestrator_phase7.py`, `tests/contracts/`, `tests/agents/`, `tests/orchestration/`, `tests/server/test_fastapi_server.py`, `tests/server/test_websocket_bridge.py`, `tests/security/test_phase9r_c5_security_boundary.py`, `tests/architecture/test_architecture_rules.py`, `tests/architecture/test_contract_integrity.py`, `tests/architecture/test_agent_harness.py`, `tests/architecture/test_unified_execution_authority.py`, `tests/services/test_phase11re_memory_validation.py`); `T5` full regression was intentionally NOT run per [AGENTS.md](file:///c:/Users/kvred/projects/ai-assistant/AGENTS.md) §5 (historical `1,944 passed` baseline in `scratch/pytest_9f_final.xml` remains strictly historical).
- **Pre-Existing Out-of-Scope Observation:** `tests/security/test_phase9r_c9_followups.py::test_voice_session_pre_admission_races_discard_stale_turns` failed (7/8 passed in that file) because `_process_turn_async` routes directly to `UnifiedInputPipeline` (Phase 10/11 voice update) without invoking the mocked `Layer1IntentRouter.classify`; untouched per Phase 12 non-interference rules.
