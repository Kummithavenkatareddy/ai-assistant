# Phase 9 addendum: operational thinking orb

Implemented 24 November 2026. Existing staged and unstaged Phase 9 work was preserved. No user database reset or real desktop tool action was performed.

## Package and visual integration

Installed `thinking-orbs@0.3.2` in the React 19 frontend. Read the installed README, package metadata and TypeScript declarations before integration. The package supports React >=18 and uses Canvas 2D. One `ThinkingOrb` uses the documented 64px preset and dark theme; the surrounding 160px graphite stage supplies restrained ambient blue light. No canvas scaling, unsupported color prop, package modification or new WebGL dependency was introduced.

Removed the old WebGL `GlassOrb3D` and fallback canvas implementation. `VoiceOrb.tsx` now retains only the shared voice-state type used by the existing particle background. The legacy `VoiceStateLabel` is no longer mounted. The status panel includes primary status, agent, safe operational description, optional backend step ordinal/count, approval navigation, and an expandable list of other active tasks. Existing approval cards remain available on SAM and Tasks.

## Authoritative data flow

The existing canonical task summary and WebSocket contracts were extended with versions, parent/correlation identity, activity phase/summary, verification state and optional progress. Task lifecycle remains entirely backend-owned.

The scheduler persists per-step execution and verification activity in the existing canonical variables document. Concurrent steps are tracked separately and cleared when their results are recorded. This updates operational context without advancing lifecycle or changing the task version. Canonical lifecycle and activity updates notify the existing event bus; WebSocket messages carry safe projected snapshots. Terminal finalization continues through the existing final-result event.

Initial WebSocket state includes canonical snapshots. The frontend also reconciles through the existing task API on connection and every 1.5 seconds while visible. Active records are requested separately from recent history so recent completed tasks cannot crowd them out. If the active-page limit is reached, the UI reports unsynchronized status instead of asserting idle. Versions, context versions and timestamps reject stale snapshots, including delayed HTTP responses after reconnect.

No raw event content, goals, reasoning, arguments, evidence or tool results are used as orb activity text. Descriptions are allowlisted operational summaries. A completed status displays success only when the persisted Orchestrator aggregate records completed verified steps with no failed steps. Missing legacy verification evidence produces “Completion not verified.”

## Central mapping

`selectOrbPresentation` is the only frontend task/voice-to-animation mapping.

| Backend/client condition | Animation | Label |
|---|---|---|
| Idle | breathing | Ready |
| Client hardware listening | listening | Listening |
| Classification / transcription | solving | Understanding your request |
| Created / queued | breathing | Request received / Task queued |
| Planning | shaping | Planning your task |
| Retrieval operation | searching | Searching for information |
| Explicit connection operation | connecting | Connecting |
| Execution | working | Executing task |
| Concurrent steps / coordination | weaving | Coordinating task steps |
| Response preparation / actual playback | composing | Preparing your response / Speaking |
| Pending approval | breathing + gold solid border and diamond | Approval required |
| Waiting for user | breathing + warning | Input required |
| Waiting for resource / paused | breathing | Waiting for a resource / Task paused |
| Verification | solving | Verifying the result |
| Recovery / failure | breathing + rose border and exclamation | Recovering from a failure / Needs attention |
| Unknown outcome | breathing + dashed warning border and triangle | Outcome uncertain |
| Partial completion | breathing + warning | Partially completed |
| Verified completion | breathing | Completed and verified |
| Cancelled / expired | breathing | Task cancelled / Task expired |
| Disconnected / missing state | connecting + warning | Connection lost / Synchronizing task status |

Priority is approval and active attention, newest active root user task, foreground voice, background work, then latest terminal result or idle. Ties use stable task IDs. Background tasks remain listed. Microphone state is sourced from the client audio manager; server microphone messages no longer override hardware listening state. Audio level telemetry no longer triggers App updates solely for the removed orb.

Step N of M appears only when the active persisted step ID can be located in the persisted plan. Concurrent steps display coordination instead of a single misleading ordinal. No percentages or timer-driven completion are used.

## Files changed for this addendum

- Dependency: `frontend/package.json`, `frontend/package-lock.json`.
- Frontend integration: `frontend/src/App.tsx`, `frontend/src/styles/globals.css`, `frontend/src/types/events.ts`, `frontend/src/types/tasks.ts`.
- Presentation: `frontend/src/state/orbPresentation.ts`, `frontend/src/hooks/useTaskActivity.ts`, `frontend/src/components/voice/OperationalOrb.tsx`.
- Retired renderer: `frontend/src/components/voice/GlassOrb3D.tsx` deleted; `VoiceOrb.tsx` reduced to type declaration.
- Backend: `server/task_presentation.py`, `server/schemas.py`, `server/router.py`, `server/ws.py`, `core/task_state_store.py`, `core/scheduler/scheduler.py`.
- Tests: `frontend/src/state/orbPresentation.test.ts`, `frontend/src/hooks/useTaskActivity.test.tsx`, `frontend/src/components/voice/OperationalOrb.test.tsx`, `tests/execution/test_orb_projection.py`.
- Existing asynchronous integration-test waits strengthened in `tests/execution/test_phase9_execution_chain.py` and `tests/execution/test_phase9_lifecycle.py`: require both terminal state and the persisted final event before assertions, retaining all outcome/count assertions.

## Validation and performance observations

- Full frontend suite: **52 tests passed across 8 files**. Covers all canonical states, special indicators, verification gate, partial/unknown outcomes, voice/task independence, concurrency priority, mocked WebSocket reconnect, late snapshots, malformed input, meaningful progress, reduced motion and hidden-window pausing.
- Frontend production build: **passed** (`tsc && vite build`). Main JS output approximately **396.76 kB / 116.77 kB gzip**, CSS **25.58 kB / 5.41 kB gzip**. Existing particle background remains; the orb adds no WebGL renderer.
- Selected backend projection, Phase 9 execution-chain, lifecycle and routing checks: **18 passed**, clean process exit outside the restricted sandbox. Windows native imports required preloading `win32api`, `win32gui`, `grpc`, and `greenlet`; sandbox runs encountered DLL/teardown errors. No test assertions were skipped.
- Headless installed Edge smoke check of the production build at 1280×800 with reduced motion: **passed**, no JavaScript page errors. Screenshot: `scratch/phase9/orb-reduced-motion.png`. Verified readable offline warning and static orb rendering; this was not a connected production-backend session.
- One memoized Canvas 2D orb; package caps DPR at 2 and handles offscreen visibility. Wrapper explicitly pauses for hidden windows and reduced motion. Labels remain readable independently of animation. No animation completion callback changes task state.

Hardware frame-time/GPU measurements on an integrated-graphics 16 GB laptop and a packaged Tauri/WebView2 session were **not performed**. These acceptance checks remain open; the passing browser smoke/build checks must not be represented as hardware performance certification. Full backend recovery-suite execution was also outside this addendum's completed validation; selected lifecycle/routing/execution checks passed.

## Follow-up: server startup log fixes (24 November 2026)

The user's `(agent)` virtual environment differed from the system interpreter used for the original checks. It lacked `pydantic_ai`, and the project requirements omitted that runtime dependency. Installed `pydantic-ai-slim==2.66.0` into `agent` and declared it in `requirements.txt`; SAM uses its own gateway model, consistent with the upstream [slim-install documentation](https://github.com/pydantic/pydantic-ai/blob/main/docs/install.md). Also declared the existing FastAPI/Uvicorn dependencies explicitly. Installed and declared `pytest-asyncio`, which was missing from that environment and prevented existing async tests from running.

Fixed the missing `sys` import in `services/assistant_manager.py`. Supervisor startup exceptions now retain their traceback and propagate to the process entry point rather than being swallowed.

Replaced `server/lifecycle.py`'s fixed 0.3-second delay with a bounded readiness wait for Uvicorn's successful lifespan/socket startup. Early exits, bind/import exceptions and timeouts raise startup errors; shutdown also signals servers that have not reached readiness. `main.py` starts core services only after API readiness, cleans up partial startup, monitors server exit and returns exit code 1 on startup/runtime failure instead of advertising successful readiness or returning 0. API startup failures do not initialize audio services merely to shut them down.

A fresh-data startup check exposed an additional ordering defect: approval recovery queried `trusted_approvals` before TaskStateStore created it. `server/app.py` now initializes the canonical schema before recovery. No production database was reset or used for the startup smoke test.

Validation used `agent/Scripts/python.exe`: **42 tests passed**, including new readiness/timeout/failure-exit tests, a real loopback Uvicorn `/health` check with `execution_ready=true` against an isolated empty database, existing async planner/boundary checks and Phase 9 lifecycle outcomes. Windows native modules were preloaded and the final run was outside the sandbox, with a clean exit code 0. Full voice/hardware startup was not repeated. The user's old process must be stopped and restarted to load these fixes.

The supplied log also showed normal operations: successful NPU cache load (~10.44 seconds), successful OpenRouter completion (~4.73 seconds, ~4.31 seconds to first token), and a low-value episode being skipped by memory. These are not exceptions.

Separate existing environment conflicts remain from `agent -m pip check`: google-adk 2.3.0 requires OpenTelemetry API/SDK <=1.42.1 while 1.45.0 is installed; google-ai-generativelanguage 0.6.15 and grpcio-status 1.71.2 require protobuf <6, and google-api-core 2.25.2 requires protobuf <7, while protobuf 7.36.2 is installed. The dependency installs above did not change those packages. They were not downgraded as part of this startup fix.

## Follow-up: legacy recovery records blocking startup

The next supplied log exposed a data-dependent recovery failure that the empty-database smoke check did not cover: `OrchestrationRequest(goal='')` was constructed from a legacy queued row before entering recovery's error handling. Read-only aggregate inspection found 110 nonterminal records (52 CREATED with goals, 13 QUEUED with goals, 45 QUEUED with empty goals); none had a durable `REQUEST_ACCEPTED` event.

`core/orchestrator.py` now checks parked states before request validation and requires a valid persisted admission with matching task/session identity and a nonblank goal. It no longer invents admissions from legacy rows. Missing or malformed admissions are preserved for review: unstarted work becomes WAITING_FOR_USER, resource waits become PAUSED, and potentially executed work becomes OUTCOME_UNKNOWN. These transitions retain the original record, set a safe review question, disable automatic resumption and record RECOVERY_BLOCKED. Subsequent restarts skip these parked records, while valid admissions continue through normal recovery. Database/transition failures still fail startup rather than silently claiming recovery succeeded.

No production records were changed during diagnosis. These parking transitions will occur on the next normal startup. Regression validation in the `agent` interpreter: **47 tests passed**, including missing/malformed/mismatched admissions, all affected active states, idempotent parking, continuation of a valid request alongside an invalid one, and real API startup with seeded legacy records. Added `tests/execution/test_recovery_invalid_admission.py` and extended `tests/runtime/test_server_fresh_startup.py`.
