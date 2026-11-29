# SAM orchestration hardening — Phase 8 delivery report

Date: 2026-11-23 (Asia/Calcutta). Release classification: **NOT READY**.

## 1. Executive summary

Implemented bounded reliability and security fixes and added executable regression, HTTP-ingress concurrency, process-termination recovery, frontend race, and benchmark evidence. Phase 8 is **not complete**: Phase 7 convergence is incomplete in the actual application, and critical lifecycle/recovery defects remain. This report does not certify production readiness or claim the requested full workflow matrix passed.

Final focused Python validation: **561 passed, 5 failed**. The five failures also occurred in the 500-pass / 5-fail focused baseline. Frontend: **22 passed**, up from 21. TypeScript/Vite build and offline Rust compilation succeeded. Full-suite evidence is recorded separately below; focused success is not a whole-suite success claim.

## 2. Initial integration audit

See [SAM_ORCHESTRATION_PHASE_8_INTEGRATION_AUDIT.md](SAM_ORCHESTRATION_PHASE_8_INTEGRATION_AUDIT.md) for the component matrix and initial defects. Existing staged Phase 1–7 changes were preserved; no commit, push, database reset, migration, or WAL/SHM deletion was performed. Test stores and new synthetic side effects use temporary directories or scratch/phase8.

## 3. Phase 0–7 implementation verification

No orchestration delivery reports for Phases 0–7 were found in the repository, including the ignored-file phase/report-name search. Existing phase-labelled implementation/tests were inspected directly.

| Area from prior phases | Actual evidence | Assessment |
|---|---|---|
| Contracts | contracts/agents and task_state; contract suites executed | Typed contracts exist, but production compatibility paths remain untyped |
| Authorization | ApprovalManager, CapabilitySigner, SecurityAuditLedger, BaseTool capability gate | Substantial implementation and passing focused security tests; not proof of universal production binding |
| Main Agent | MainAgent reached from UnifiedInputPipeline | Chat fast path demonstrated through HTTP; task routing not converged |
| Planner | PydanticAIPlannerAgent, TaskGraphPlanner, validators | Separate production planning pathways remain |
| Executor | ExecutionAgent and AgentHarness | Deterministic scheduler calls prepare/evaluate and ToolCallingLayer directly |
| Verifier | VerifierAgent, domain VerificationRegistry, provenance validation | Focused verifier tests pass; complete desktop state verification not demonstrated |
| Phase 7 orchestration | submit_task, plans, claims, recover_durable_queue | Parent async completion and actual startup recovery remain incomplete |

## 4. Actual integration map

Production REST command -> UnifiedInputPipeline -> MainAgent -> either CHAT -> existing provider gateway -> existing response events, or orchestration arbitration -> legacy TaskScheduler. TEXT in V2 mode has a separate production_adapter daemon-thread route; equivalent voice traffic does not use that branch.

Separately, Orchestrator.submit_task -> TaskStateStore -> TaskGraphPlanner/direct graph -> DeterministicScheduler -> ExecutionAgent parameter preparation -> ToolCallingLayer -> adapter -> VerifierAgent. The scheduler's real worker does not traverse the required typed StepExecutionRequest/AgentHarness path. FastAPI startup invokes the approval crash sweep but not Orchestrator.recover_durable_queue. Tauri starts/stops the Python backend; React reads task state through REST and receives WebSocket events.

## 5–6. Defects fixed and files changed

| File | Change and reason |
|---|---|
| core/scheduler/scheduler.py | Reject duplicate graph/task IDs atomically before replacing state; rejected synchronous submission raises; claim failure prevents adapter dispatch; rejected claims terminate coherently; initialize cleanup variables before resource acquisition |
| core/task_state_store.py | BEGIN IMMEDIATE serializes claim read/write across store instances; uncertain attempts and completed step claims prevent redispatch |
| core/orchestrator.py | Missing execution API cannot fabricate success; uncertain attempts prevent false cancellation finalization; emit TASK_CANCELLED only after successful transition |
| execution/tools/calling_layer.py | Over-deep nested metadata fails closed instead of silently bypassing flag inspection |
| providers/llm/gateway.py | Redact complete configured provider keys, including XAI, without preserving key fragments |
| frontend/src/App.tsx | Reconnect INITIAL_STATE refreshes authoritative tasks and approvals |
| frontend/src/components/tasks/TaskList.tsx | Ignore stale HTTP snapshots and invalidate outstanding requests on cleanup |
| execution/drivers/whatsapp/driver.py | Initialize selected phone from the cached verified identity when reusing an already-active chat; fixes the broad-suite UnboundLocalError without changing authorization |
| tests/execution/test_phase8_reliability.py | 15 tests covering admission races, claim failure, cleanup, uncertainty, cancellation, redaction and missing executor |
| tests/execution/test_phase8_process_recovery.py | Four actual child-process kill/reopen tests |
| tests/execution/test_phase8_http_integration.py | Five concurrent real HTTP chat requests in one integration test |
| frontend/src/components/tasks/__tests__/TaskList.test.tsx | Late old response cannot overwrite newer backend state |
| scripts/benchmark_phase8.py | Reproducible isolated four-worker SQLite benchmark |
| Phase 8 audit/report and scratch/phase8 | Findings and raw command evidence |

Behavior changes intentionally fail closed: duplicate scheduler submissions are rejected; deep metadata is rejected; uncertainty is not cancellable into a false terminal result; completed/uncertain work cannot be claimed again. Existing tests were not deleted, weakened, or broadly skipped. An initial new test used the wrong ResourceTimeoutError constructor; that fixture was corrected and rerun (initial 9 pass/1 fail; subsequent regression run 14 pass, then final expanded suite passed all 20 new Python cases).

## 7. End-to-end workflow results

| Test ID / scenario | Expected | Actual | Result / evidence |
|---|---|---|---|
| P8-HTTP-CHAT | HTTP input -> MainAgent -> gateway; no tasks | Five concurrent POST requests, distinct request IDs, five gateway calls, zero canonical tasks/legacy dispatch | PASS, test_phase8_http_integration.py; http.log and final-focused.log |
| Conversation context across turns | Persistent usable dialogue context | Existing routing tests pass; new HTTP test isolates sessions and does not establish a multi-turn desktop conversation | INCOMPLETE |
| Calculator | Durable parent -> planned authorized step -> independent desktop observation | Legacy production route and parent-finalization gap identified | NOT DEMONSTRATED |
| Notepad/file multistep | Dependencies, secure writes, final content verification | Component plan/verifier/filesystem tests executed; no real production-input multistep chain established | NOT DEMONSTRATED |
| WhatsApp approval | Attempt-bound approval -> capability -> mocked adapter -> verification | Existing trusted-approval integration suites executed; no real messages sent | COMPONENT EVIDENCE ONLY |
| Mixed concurrent workload | Chat + launch + file + multistep + pending approval | Chat concurrency and independent claim races demonstrated, not the required mixed five-task workload | INCOMPLETE |
| Modification/cancellation matrix | Cooperative, truthful outcomes and new plan versions | Uncertain cancellation regression passes; production TASK_CONTROL still bypasses this guard | INCOMPLETE / BLOCKER |

HTTP integration replaces the external provider, voice output, authentication dependency and legacy scheduler construction. It retains the real HTTP route, request schema, MainAgent heuristic classification, input pipeline and durable store. It is not a Tauri desktop smoke test.

## 8–9. Adversarial security and capability results

| Test ID | Scenario / expected behavior | Actual | Result / evidence |
|---|---|---|---|
| P8-CLAIM-FAIL (2 cases) | Claim exception/rejection must dispatch nothing and finish | No tool call; non-success graph; in-flight registry cleared | PASS, test_phase8_reliability.py |
| P8-ADMISSION | Eight concurrent duplicate submissions; one accepted | Exactly one admitted; cross-graph step collision rejected; original event preserved | PASS |
| P8-CLAIM-RACE | Eight independent SQLite stores race for same step | Exactly one claim | PASS |
| P8-LEASE (2 cases) | Expiry must not replay INVOKING/OUTCOME_UNKNOWN | New claim refused; original attempt retained | PASS |
| P8-COMPLETED | Completed step resubmission must not execute again | Claim refused | PASS |
| P8-NESTING | Authorization flag hidden beyond scan limit | SecurityViolationError | PASS |
| P8-REDACTION (4 cases) | Complete provider secrets absent from sanitized error | Full replacement including XAI | PASS |
| Existing trusted-approval suites | Replay, signature/process/task/tool/argument binding, expiry, claim/finalization races, trusted endpoints, audit tampering | Included in final focused run without failures | PASS within those tests' mock/component scope |
| Existing contract/planner/verifier suites | Unsupported versions, malformed contracts/plans, tool registration, evidence integrity | Included in final focused run without failures | PASS within tested cases |
| Prompt injection across all seven requested sources | Environmental text cannot grant authority | Flag-depth regression plus existing boundary tests; no exhaustive source-by-source integrated campaign | INCOMPLETE |
| Filesystem adversarial matrix | Traversal, overwrite/delete isolation, junction/replacement races | Existing suites executed; metadata endpoint test fails; Windows TOCTOU/junction campaign not established | INCOMPLETE |

Passing model-output validation tests do not prove isolation against arbitrary in-process Python code. This architecture does not sandbox agents at an OS process boundary.

## 10–11. Process crash recovery and OUTCOME_UNKNOWN

| Test ID | Kill point | Expected after reopening store and approval sweep | Actual / result |
|---|---|---|---|
| P8-CRASH-PREPARE | Committed PREPARING attempt | FAILED, no side effect, original identity retained | PASS |
| P8-CRASH-CAPABILITY | Committed CAPABILITY_ISSUED attempt | FAILED, no side effect | PASS |
| P8-CRASH-INVOKING | INVOKING committed, before synthetic action | OUTCOME_UNKNOWN, no replay | PASS |
| P8-CRASH-AFTER-ACTION | Synthetic temporary-file marker written, before result persistence | OUTCOME_UNKNOWN, marker remains, no new attempt | PASS |

Each case kills a real subprocess, reopens SQLite, checks original attempt/process identity, verifies the audit hash chain, and repeats recovery to check idempotency. See regression-final.log (initial four cases) and final-focused.log (final code).

These are real process-death tests at persisted attempt states, not full production backend kill tests. They do not exercise actual approval claim/capability issuance transitions before every kill. Requested kill points before attempt creation, after approval claim, during adapter execution, after result persistence, during verification and during final task transition remain unproven. Parent task recovery, read-only reconciliation and ID preservation remain blockers. Existing outcome mapping also collapses unknown to FAILED and partial completion to COMPLETED, so task-level uncertainty semantics are not certified.

## 12. Provider reliability

Final focused command includes tests/providers/test_llm_gateway.py and test_llm_gateway_failover.py, plus MainAgent/Planner/Verifier reliability tests. No failures in those files. Gateway error classification covers HTTP auth/quota/unavailability/timeouts/network and malformed responses; model tests cover bounded invalid-output handling. Full configured-key redaction has four new passing cases. No real credentials or live provider reliability campaign was required or performed. Factory construction per request and connection reuse remain unmeasured; raw downstream exception/request logs need a broader privacy audit.

## 13. Frontend/backend integration

Existing server endpoint/WebSocket suites completed without failures in the final focused run. New HTTP concurrency uses the real request route. React reconnect now triggers state refresh; stale responses cannot roll the task list backward (new renderer test). Frontend reports 22 passing tests across five files and a successful build. Universal event ordering/replay cursors, missing-event reconciliation for every UI surface, approval resume into the canonical scheduler, and live Tauri/audio startup/shutdown remain unproven. No UI or microphone redesign was made.

## 14. Performance and resource measurements

Source: scratch/phase8/benchmark.json. Development machine reports 8 logical CPUs, 33,957,662,720 bytes RAM, Python 3.14.3. This differs from the intended 16 GB deployment target.

100 isolated SQLite claims/finalizations with four workers: 1.403 s wall time; claim latency p50 23.575 ms, p95 78.855 ms. Four store bootstraps: 95.314 ms. RSS before 83,054,592 bytes; with workers 84,021,248; after shutdown 83,877,888. Threads 11 -> 15 -> 11. CPU time 2.188 -> 3.094 seconds; zero active claims afterward.

These measure the claim subsystem, not application idle memory, desktop dispatch latency or backend restart time. Async-task count, sustained queue growth, provider connection reuse, browser cleanup, 16 GB machine behavior, intermittent-network sessions and long-running leak tests were not measured. Scheduler graph/task registries have no demonstrated retention bound. No performance optimization or monitoring stack was added.

## 15–17. Baseline, commands, counts and failure classification

Commands ran from C:\Users\kvred\projects\ai-assistant in PowerShell. Raw stdout/stderr files are in scratch/phase8. Python native import diagnostics can appear even when pytest continues; use final pytest summary, not only the first diagnostic or process exit code.

| Command/evidence | Result |
|---|---|
| python -m pytest --collect-only -q; baseline-collection.log | 602 collected, 91 collection errors |
| python -m pytest -q; baseline-pytest.log | 53 collection errors; no executed-test pass count |
| grpc-preloaded focused baseline; baseline-focused.log | 500 passed, 5 failed, 116.12 s |
| grpc-preloaded final expanded focused; final-focused.log | 561 passed, 5 failed, 151.79 s |
| grpc-preloaded broad run during implementation; final-full.log | 1655 passed, 44 failed, 1 error, 1 warning, 428.01 s; not a final-revision whole-suite certification |
| new recovery/reliability intermediate run; regression-final.log | 14 passed, 22.50 s |
| new HTTP integration standalone; http.log | 1 passed, 5.82 s |
| final Phase 8 + Phase 7 regression command; final-regression.log | 45 passed, 19.01 s (includes all 20 new Python cases) |
| late WhatsApp driver regression; final-whatsapp.log | 37 passed, 11.12 s |
| npm --prefix frontend test; baseline-frontend-tests.log | 21 passed |
| npm --prefix frontend test; final-frontend-tests.log | 22 passed |
| npm --prefix frontend run build; baseline-build.log, final-build.log | PASS; bundle-size warning remains |
| cargo check --manifest-path src-tauri/Cargo.toml --offline; baseline-rust.log | PASS; Rust files unchanged |
| python scripts/benchmark_phase8.py | PASS; benchmark.json |
| git diff --check | PASS; line-ending warnings only |

Python isolation and workaround commands (redirection omitted here; exact evidence filenames above):

```powershell
$env:SAM_DATABASE_PATH = Join-Path $PWD 'scratch/phase8/baseline.db'
$env:TESTING = '1'
python -m pytest -q

$env:SAM_DATABASE_PATH = Join-Path $PWD 'scratch/phase8/baseline-focused.db'
python -c "import grpc; import pytest; raise SystemExit(pytest.main(['-q','tests/execution','tests/security','tests/contracts','tests/planning','tests/routing']))"

$env:SAM_DATABASE_PATH = Join-Path $PWD 'scratch/phase8/final-focused.db'
python -c "import grpc; import pytest; raise SystemExit(pytest.main(['-q','tests/execution','tests/security','tests/contracts','tests/planning','tests/routing','tests/providers/test_llm_gateway.py','tests/providers/test_llm_gateway_failover.py','tests/server']))"

$env:SAM_DATABASE_PATH = Join-Path $PWD 'scratch/phase8/full-final.db'
$env:SAM_DATA_DIR = Join-Path $PWD 'scratch/phase8/data'
python -c "import grpc; import pytest; raise SystemExit(pytest.main(['-q']))"

$env:SAM_DATABASE_PATH = Join-Path $PWD 'scratch/phase8/final-regression.db'
python -c "import grpc; import pytest; raise SystemExit(pytest.main(['-q','tests/execution/test_phase8_reliability.py','tests/execution/test_phase8_process_recovery.py','tests/execution/test_phase8_http_integration.py','tests/execution/test_orchestrator_phase7.py']))"

$env:SAM_DATABASE_PATH = Join-Path $PWD 'scratch/phase8/whatsapp.db'
python -c "import grpc; import pytest; raise SystemExit(pytest.main(['-q','tests/whatsapp/test_whatsapp_desktop_fixes.py']))"
```

The broad run was started during hardening; final-focused.log is the completed validation of the final Python changes. Full-suite result and its failing-node inventory are recorded in the broad-run appendix below. No configured Python lint/type-check command was found; successful build is the TypeScript check, not a Python type check.

Five common baseline/final focused failures:

1. tests/execution/test_browser_decision_loop.py::test_a_one_step_decision
2. tests/execution/test_browser_decision_loop.py::test_j_recovery_after_unexpected_navigation
3. tests/execution/test_browser_decision_loop.py::test_k_waiting_for_user_gate
4. tests/execution/test_browser_decision_loop.py::test_l_resume_after_user_action_verifies_state
5. tests/security/test_filesystem_permission_enforcement.py::TestFileRestApiEndpoints::test_api_files_metadata_endpoint

First four: pre-existing in baseline, environment-dependent Chrome/CDP failure (WinError 50 / NoUsableCDPSession). Fifth: pre-existing policy/test mismatch, expected HTTP 200 but actual 403; unresolved, not weakened to green. Native grpc/desktop import diagnostics and collection errors: environment/import-order issue; grpc pre-import allows wider execution but does not establish supported deployment compatibility. Expanded focused suite introduces no additional failing node IDs. Broad-only failures have no successful comparable full baseline and must remain unresolved rather than being assumed pre-existing or flaky.

## 18. Remaining defects and limitations

Critical: dual production schedulers/routes; absent async parent finalization; parent/step identity mismatch; recovery branches describing actions without performing them; no orchestrator startup sweep; canonical partial/unknown outcome mappings; pipeline cancellation bypass; executing-plan modification not safely serialized. Fixes here do not make these safe by implication.

Material: production typed-envelope and AgentHarness convergence; universal backend event ordering; all-source prompt-injection campaign; junction/TOCTOU tests; all 11 crash points; full mixed concurrency; live desktop/voice/adapter smoke; provider reuse; long-running retention bounds; raw input logging/privacy; full-suite unresolved failures. Frontend and Rust compilation cannot close these gaps. Launching the live application against user databases was not used as a substitute for an isolated smoke test.

## 19. Acceptance criteria checklist

| Criterion | Evidence / status |
|---|---|
| One authoritative implementation | FAIL: multiple live routes |
| Conversation bypasses task pipeline | PASS in tested HTTP/model-mocked path |
| Actionable requests reach canonical Orchestrator | FAIL / not converged |
| Validated bounded plans | Component tests pass; full input flow incomplete |
| Authorized assigned-step execution | Component evidence; production typed boundary incomplete |
| Independent verification | Component evidence; desktop workflow incomplete |
| No duplicate scheduler dispatch | New concurrent admission/claim tests pass; full distributed/restart path incomplete |
| Durable state/restart recovery | Four process-death tests pass; parent recovery incomplete |
| Approval/capability security | Existing focused suites pass; full integrated flow incomplete |
| No blind unknown replay | New claim guard passes; canonical lifecycle mapping incomplete |
| Code-enforced boundaries | Focused tests pass; universal production coverage incomplete |
| Frontend authority/reconciliation | Reconnect/stale-snapshot fixes; universal ordering incomplete |
| Provider failure handling | Focused tests pass; live/deployment reliability incomplete |
| Request-to-result traceability | Partial; parent/step linkage gap |
| Bounded resources | Small claim benchmark only; retention issue remains |
| All six test levels | Unit/integration/adversarial/process evidence present; complete E2E/desktop level absent |

## 20. Release decision

**NOT READY.** The implemented fixes are reviewable hardening work, not completion of Phase 8. Critical integration, data-integrity/lifecycle and recovery gaps remain. Do not release on the strength of the passing focused tests.

## Broad-run appendix

Exact failing/error node IDs: [scratch/phase8/broad-failing-nodes.txt](scratch/phase8/broad-failing-nodes.txt) (44 failures + 1 error). Baseline collection-error nodes: [scratch/phase8/baseline-collection-errors.txt](scratch/phase8/baseline-collection-errors.txt) (53 errors). Full traces and assertion output remain in their respective logs. The initial collect-only command's 91 errors are in baseline-collection.log.

The broad run collected the initial Phase 8 resource-timeout regression before its fixture was corrected; that single new-test failure is resolved by later passing focused runs. It also found a real uninitialized `sel_phone` on WhatsApp cached-chat reuse, subsequently fixed and rerun separately. Four Chrome/CDP failures and the metadata 403 failure match the focused baseline. The remaining broad-only routing/clarification/barge-in, Spotify, runtime-neutral-contract and WhatsApp legacy-authorization failures are unresolved; several demonstrate compatibility expectations inconsistent with the staged hardened contracts. Do not remove authorization checks to satisfy those old expectations.

The teardown error is Windows `PermissionError [WinError 32]` deleting the isolated test database in `TestSchedulingAndConcurrency::test_exclusive_resource_contention`. This is an unresolved full-suite lifecycle/isolation issue, even if the same test passes in focused runs. No WAL/SHM deletion or skip was used to suppress it.

The final broad run was not repeated after the small late fixes. Final expanded focused validation and targeted late-fix verification are reported separately to avoid inventing a corrected whole-suite count.

Late verification completed: all 45 Phase 8/Phase 7 targeted regressions pass, and all 37 WhatsApp desktop mock tests pass, including sequential contact navigation and cached-chat reuse. These overlapping suites must not be added to the expanded focused count as unique tests. Frontend final build remains successful; no Rust source changed after its successful check.
