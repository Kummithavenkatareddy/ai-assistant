# Execution log · 27 December 2026

## Baseline and selection

Read AGENTS.md and docs/TESTING.md. Used the project virtual environment. No dependency installation, build, commit or full regression. The T2 preview flagged 171 files in the dependency graph. A focused selection from the affected areas was supplemented with specific case tests. The preview is not an execution log. T4 browser and model runs were explicitly requested and run outside offline pytest.

    agent\Scripts\python scripts/select_tests.py --files capabilities/filesystem/verification.py orchestration/orchestrator.py --tier T2 --preview
    agent\Scripts\python -m pytest -p no:cacheprovider -q --tb=short --junitxml="$env:SAM_DATA_DIR/base.xml" tests/orchestration/test_phase_c_orchestration.py::test_t_dependency_cycle tests/orchestration/test_phase9e_live_modification.py::test_s07_s08_obsolete_approval_revoked_and_unclaimable_after_modification tests/orchestration/test_phase9e_live_modification.py::test_s06_bengaluru_hyderabad_chennai_preserves_verified_leg_one tests/security/test_human_in_the_loop_approvals.py -k "not affirmative_confirmation_proceeds and not startup_crash_recovery_sweep and not harness_parks" tests/execution/test_verifier_agent_phase6.py::TestOutcomeUnknownReconciliation tests/events/test_phase9r_c6_event_architecture.py::test_ws_manager_isolation_timeouts_dedup_no_db_write_and_reconnect_snapshot tests/security/test_phase9r_c4_trusted_lifecycle.py::test_approval_resumption_cross_session_and_argument_tamper_rejected tests/hardening/test_oct13_defect_regressions.py::TestIssueBConfirmationHandlerResumption::test_group_confirmation_resumes_exact_original_recipient_and_message tests/hardening/test_oct13_defect_regressions.py::TestIssueAWhatsAppConfirmationPolicy::test_denial_or_cancellation_prevents_sending tests/services/test_phase12_agent_acceptance.py::test_wp7_s10_unknown_irreversible_outcome_not_replayed_and_reconciled_readonly

Console result was 12 passed, 3 deselected in 24.91 s. The temporary JUnit file is unavailable. traces/baseline.txt preserves the observed summary and reconstructed test IDs. Individual backend baseline timestamps and timings are unavailable. Exact selection follows.

- tests/orchestration/test_phase_c_orchestration.py::test_t_dependency_cycle
- tests/orchestration/test_phase9e_live_modification.py::test_s07_s08_obsolete_approval_revoked_and_unclaimable_after_modification
- tests/orchestration/test_phase9e_live_modification.py::test_s06_bengaluru_hyderabad_chennai_preserves_verified_leg_one
- tests/security/test_human_in_the_loop_approvals.py::TestCanonicalConfirmationResolution::test_negative_confirmation_cancels
- tests/execution/test_verifier_agent_phase6.py::TestOutcomeUnknownReconciliation::test_outcome_unknown_reconciled_to_verified_when_read_only_probe_confirms_state
- tests/execution/test_verifier_agent_phase6.py::TestOutcomeUnknownReconciliation::test_outcome_unknown_reconciled_to_failed_when_read_only_probe_proves_absence
- tests/execution/test_verifier_agent_phase6.py::TestOutcomeUnknownReconciliation::test_outcome_unknown_preserved_when_read_only_probe_is_inconclusive
- tests/events/test_phase9r_c6_event_architecture.py::test_ws_manager_isolation_timeouts_dedup_no_db_write_and_reconnect_snapshot
- tests/security/test_phase9r_c4_trusted_lifecycle.py::test_approval_resumption_cross_session_and_argument_tamper_rejected
- tests/hardening/test_oct13_defect_regressions.py::TestIssueBConfirmationHandlerResumption::test_group_confirmation_resumes_exact_original_recipient_and_message
- tests/hardening/test_oct13_defect_regressions.py::TestIssueAWhatsAppConfirmationPolicy::test_denial_or_cancellation_prevents_sending
- tests/services/test_phase12_agent_acceptance.py::test_wp7_s10_unknown_irreversible_outcome_not_replayed_and_reconciled_readonly

## Further commands and replay

Run from the repository root, with the evidence directory at docs/report_evaluation. Use a fresh copy to avoid overwriting captured trials. Dot-source traces/environment.ps1 before each process to initialize a new temporary root. Adjust the installed browser location for another host. The collection scripts are evaluation instruments. Do not place them on SAM's production import path.

    . docs/report_evaluation/traces/environment.ps1
    agent\Scripts\python docs/report_evaluation/traces/trials.py
    agent\Scripts\python docs/report_evaluation/traces/trials.py CHAT
    agent\Scripts\python docs/report_evaluation/traces/controls.py
    agent\Scripts\python docs/report_evaluation/traces/trials.py LIVE
    agent\Scripts\python docs/report_evaluation/traces/trials.py CHATFIX
    agent\Scripts\python docs/report_evaluation/traces/trials.py LOCALFIX
    agent\Scripts\python docs/report_evaluation/traces/trials.py CHATLIVE
    agent\Scripts\python docs/report_evaluation/traces/extras.py
    agent\Scripts\python docs/report_evaluation/traces/trials.py FREE
    agent\Scripts\python -m pytest -p no:cacheprovider -q tests/orchestration/test_phase_c_orchestration.py::test_t_dependency_cycle
    cd frontend
    node node_modules/vitest/vitest.mjs run src/hooks/useTaskActivity.test.tsx --reporter=json --outputFile="$env:SAM_DATA_DIR/ui.json"

The C2 command was executed three more times in separate processes, each passing. See C02_CONTROL_RUN01–03. Vitest passed the reconnect hook test (traces/vitest.json). No other frontend suites were run. The backend baseline and Vitest are separate from 06_DETAILED_TEST_RESULTS.csv. Their inventory is traces/test_inventory.csv.

## Chronology and scope

* The initial LOCAL process used a restricted network. C1 navigation failed at DNS three times. LIVE and CHATLIVE used authorized network access to the public article, with an isolated context for each attempt. The final version of trials.py includes the added arms. Successful retrieval supplied the first 5,000 visible characters and URL to the model. The model received a preselected source. See [Python (programming language)](https://en.wikipedia.org/wiki/Python_%28programming_language%29) and traces/C01_LIVE_RUN01.json. Screenshots support browser state and JSON preserves the returned answer.
* C9, C10, C13 and C14 used intercepted fixture.test pages. The action interpreter allowed at most two proposals, checked targets, and permitted a single fixed export filename. The C10 original root was protected by SAM policy. Both FIX arms were new matched runs in sibling export folders. Initial failures remain counted. C12 supplied Git outputs and source evidence to the model locally. No repository content was sent to OpenRouter.
* C3, C4, C6, C7 and C8 ran with fresh databases and the repository's scripted planner fixture. C6 simulated a commit followed by loss of acknowledgment. Its synthetic non-idempotent handler was registered with the fixture's READ_ONLY permission setting to isolate recovery. It wrote only disposable data. No production permission conclusion follows from C6. For C4 the planner fixture supplied the revised destination. Actual approval and plan lifecycle decisions were made by SAM. C5 used independent byte comparisons.
* C7 replay used the third backend snapshot with three new Chromium pages. The test mounted the actual useTaskActivity hook and ApprovalCard in a small React wrapper using the installed esbuild. A mocked subscription simulated offline and online transitions, with HTTP held pending. The test checks component restoration only. See server/ws.py:109–144,269–276, frontend/src/App.tsx:390–391 and frontend/src/hooks/useTaskActivity.ts:8–45. C11 used scripted confirmation and an in-memory WhatsApp tree with one synthetic recipient. No real send was attempted.
* FREE used the same C9 chat instructions, zero price caps and no fallback. After HTTP 429 the loop stopped. The first response and the rejection are both retained. No new requests were made to that service. Replaying FREE requires authorized access and an existing local credential. LIVE and CHATLIVE require network access. All other analysis can be done offline.

## Evidence conventions

Times in the JSON are UTC. Duration uses a monotonic counter except C2 process wall times. Collection jobs overlapped. Timings include page work and evidence capture where applicable, exclude model initialization and do not measure production end-to-end latency. C2 includes process startup. Model calls have no automatic retries. The extra blocks are separate trials. Same-process trials reused loaded weights, with fresh page contexts and file roots. Deterministic repeats do not provide independent statistical samples of model quality.

The component_calls column counts explicit page observations plus requested operations, including blocked attempts, or recorded controlled-handler invocations. It is not gateway tool telemetry. Navigation uses one call and C12 used externally supplied Git evidence. Empty cells indicate unavailable or inapplicable data. JSON is the source for raw status and answers. REVIEW means a text answer was later scored in assemble.py. C10 CHATFIX was classified as partial after byte inspection despite a failed exact check. The gold specification precedes the trials. Sample sizes and classifications refer to the CSV adjudications.
