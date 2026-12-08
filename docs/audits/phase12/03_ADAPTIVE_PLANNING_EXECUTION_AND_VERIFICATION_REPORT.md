# Phase 12 — Adaptive Planning, Execution & Verification Report

**Phase:** 12  
**Scope:** WP3–WP7 Technical Evidence & Before/After Delta  

---

## 1. Before / After Evidence on Targeted Mechanisms

1. **Forged Flag & Invalid Model Output Blocking:**
   - *Before:* `ToolSelectionProposal` checked only 5 top-level keys; `StepPlanContract` did not validate recursive forbidden keys; `PlanValidator.validate()` did not check schema parameter types or enums and looked up `.type` instead of `ToolParameter.type_name`.
   - *After:* Recursive `_scan_forbidden_plan_flags`, `_find_forbidden_key`, and `PlanValidator.validate()` reject unknown tools, bad enum values, mismatched parameter types, missing required inputs, and nested bypass flags before `DeterministicScheduler` sees the graph. Verified in S05, S12, and S13.
2. **Non-Retryable Failure Preservation (`StepExecutionReport` -> `ActionResult`):**
   - *Before:* During WP7 S08 testing, a tool returning `ActionResult(..., error_type="InvalidArgumentsError", retryable=False)` retried 3 times (`calls == [{}, {}, {}]`) because `StepExecutionReport.to_action_result()` omitted `error_type` and `retryable`.
   - *After:* `ExecutionAgent.execute_assigned_step` persists `error_type` and `retryable` into `StepExecutionReport.metadata` and `StepExecutionReport.to_action_result()` restores them onto `ActionResult`. Verified in S08: transient `TimeoutError` retried once (`2` total calls -> `COMPLETED`), while `InvalidArgumentsError` (`retryable=False`) stopped at `1` attempt.
3. **Read-Only `OUTCOME_UNKNOWN` Reconciliation & No-Replay Protection:**
   - *Before:* `VerifierAgent._reconcile_outcome_unknown` overwrote target parameters with `result_data`, risking false-negative/ungrounded probes, and `Orchestrator` lacked a top-level reconciliation helper. `OutcomeEvaluationService` treated `"UNAVAILABLE"` and `""` as verified-OK.
   - *After:* Original `request.metadata["parameters"]` remain intact, `"UNAVAILABLE"`/`""` no longer pass `evaluate_action_result`, `continue_task` blocks auto-continuation (`OUTCOME_UNKNOWN_BLOCKED`), `auto_replan` refuses to replay `OUTCOME_UNKNOWN`, and `Orchestrator.reconcile_outcome_unknown()` reconciles via read-only `VerifierAgent.verify()` without re-invoking the tool. Verified in S10 (`payment.send` called strictly `1` time).
4. **Closed-Loop Corrective Replanning & Approval Isolation:**
   - *Before:* Verified predecessor steps risked re-execution/re-verification on replan and approval resumption; `DeterministicScheduler._ensure_pending_approval_for_step()` queried the global `ApprovalManager` singleton, breaking isolated runtimes (`ProcessInstanceMismatchError`). Additionally, `_should_auto_replan` initially referenced non-existent `VerificationStatus.OUTCOME_UNKNOWN`.
   - *After:* Fixed `_should_auto_replan` string check, bound replacement graph closure cleanly (`active_graph=new_graph`), preserved verified completed steps (`t_prep` called strictly once in S09 across v1 -> v2), deduplicated double domain verifier probes (`v_t1.verify_calls == 1` in S12), and bound isolated approvals through `tool_calling_layer._get_approval_manager()`. Verified in S07, S09, and S12.
5. **Interactive Responsiveness & Live Non-Mocked Model Probe (`T4`):**
   - *Interactive Concurrency (S14):* While a blocking background step (`bg.work`) remained held on an event inside `DeterministicScheduler`, `UnifiedInputPipeline.submit("TEXT", "what is TCP?", ...)` completed in `< 1000 ms` without disturbing the running task, which completed cleanly once unblocked.
   - *Live `T4` Probe (`scratch/probe_12_live_model.py`, real `Qwen3-4B-Instruct-2507` on `GPU`):*
     - Gateway local JSON compliance test: `ok=True`, `provider="local_conversation"`, `model="local:Qwen3-4B-Instruct-2507"`, `latency_ms=7227.01` (including cold GPU compilation/load), output `{"status": "ok"}`.
     - `MainAgent` triage on `"What is the difference between TCP and UDP?"`: `CHAT`, `confidence=0.98`, `latency_ms=8.8`.
     - End-to-end `Orchestrator -> PlannerAgent (Qwen3-4B-Instruct-2507) -> PlanValidator -> DeterministicScheduler -> ExecutionAgent -> ToolCallingLayer -> VerifierAgent -> TaskStateStore` on `"Use probe.echo with message hello phase 12"`: produced valid `PlanProposalContract` targeting `probe.echo` with `message="hello phase 12"`, executed (`tool_calls=[{'message': 'hello phase 12'}]`), verified independently (`VERIFIER_VERIFICATION_PASSED`), and finalized `COMPLETED` (`planning_ms=24997.5`, `execution_and_verification_ms=132.28`, `total_ms=25191.67`).

---

## 2. Remaining Limitations & Carry-Forwards

- **Cloud Planner Latency & Quota:** Live unmocked probe verified local `Qwen3-4B-Instruct-2507` (`GPU`) end-to-end (`~25s` including cold model init). Live external cloud provider calls (Gemini / OpenRouter) remain opt-in and were not exercised against external APIs during Phase 12 to avoid credential/external dependencies.
- **Cold-Start Local Model Latency:** First GPU load of `Qwen3-4B-Instruct-2507` incurs OpenVINO compilation latency (`~7.2s–25s` first request); deterministic fast-paths keep simple routing/execution (`8.8ms` / `132ms`) fast on 16GB Windows hardware.
- **Voice Pre-Admission Test Outside Phase 12 Scope:** `tests/security/test_phase9r_c9_followups.py::test_voice_session_pre_admission_races_discard_stale_turns` (`1/8` in that file) mocks `Layer1IntentRouter.classify` which `_process_turn_async` bypasses after Phase 10/11 direct `UnifiedInputPipeline` intake; queued for test alignment in a subsequent cleanup without altering accepted voice behavior.
