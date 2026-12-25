# Physical User Takeover & Deterministic Emergency Stop Semantics

## 1. Distinction of Safety Events

SAM distinguishes four independent interruption classes cleanly without overloading voice barge-in as an emergency stop or letting benign background speech cancel active GUI tasks unless intended:

1. **Voice Barge-In / Conversational Turn Interruption (`VOICE_BARGE_IN`):** Handled by `interaction/voice/` and `agents/main_agent.py`; stops TTS playback and handles conversational turns cleanly. Does not latch global execution.
2. **Scoped Task Cancellation (`USER_COMMAND`):** Explicit user cancellation of a specific task via voice, chat, or UI (`Orchestrator.cancel_task_detailed`, `Scheduler.cancel_task`).
3. **Physical User Takeover (`USER_TAKEOVER` / `FOREIGN_INPUT_REVALIDATION`):**
   - Triggered when physical keyboard (`KEY_DOWN`), mouse click (`MOUSE_DOWN`), mouse wheel (`MOUSE_WHEEL`), sustained pointer motion above jitter filter (`pointer_jitter_threshold_px = 18.0 px` over `3+` samples inside `0.25s`), or unrecognized foreign injected input (`dwExtraInfo != 0x53414D01`) occurs while a foreground GUI execution lease is active (`has_active_foreground_lease()`).
   - Yields **only** foreground GUI/native execution (`TAKEOVER_PAUSED`); cancels/yields affected foreground GUI tasks, invalidates their pending approvals, hides the virtual cursor overlay, releases SAM-held keys/buttons, and waits for executor quiescence before releasing foreground `ResourceManager` locks.
   - **Background Non-GUI Preservation:** Verified in `test_user_takeover_jitter_filter_vs_real_interaction_and_background_preservation` and `test_basetool_calling_layer_and_harness_block_on_stop_and_takeover` — background non-GUI tools (e.g., `filesystem.read`) continue unblocked during mouse/keyboard takeover unless Emergency Stop is engaged.
   - Never auto-resumes merely because mouse movement stops.
4. **Global Emergency Stop (`EMERGENCY_STOP` / `SafetyState.EMERGENCY_STOP_LATCHED`):**
   - Triggered by two distinct physical non-repeat non-SAM `Esc` key-downs within `1.0s` (`DoubleEscapeKillSwitch`), trusted UI/REST `POST /api/safety/emergency-stop`, or input-hook failure while active native GUI automation owns the desktop (`HOOK_FAILURE_FAIL_SAFE`).
   - Atomically latches `SafetyState.EMERGENCY_STOP_LATCHED`, advances `safety_generation`, blocks **all** task admission, scheduling, retries, browser loop steps, tool execution, and native `SendInput`, cancels active graphs/tasks, revokes all active approvals, revokes perception consent & purges `FrameRing`, hides virtual cursor visualization, releases SAM-held keys/buttons, and awaits executor quiescence before releasing locks.

## 2. Quiescence & Lock-Ordering Guarantee

In `SafetyController`:
- Active tool executions bracket adapter calls with `enter_in_flight(task_id)` / `exit_in_flight(task_id)` in `ToolCallingLayer` and `DeterministicScheduler`.
- Calling `release_execution_lease(lease_id)` while `in_flight_actions[owner_task_id] > 0` transitions the lease to `ExecutionLeaseState.QUIESCING` and returns `(False, "quiescing_deferred:in_flight=...")`, keeping conflicting `ResourceManager` locks held until the in-flight executor returns and calls `exit_in_flight()` + `mark_executor_quiesced(lease_id, pending_operations=0)`.
- Only after `executor_quiesced == True` are `ResourceManager` locks released and `EXECUTION_QUIESCED` emitted.

## 3. Reset & Restart Semantics

- **Model/Web Reset Rejection:** `SafetyController.reset()` and `/api/safety/reset` reject requests originating from LLMs, planners, executors, verifiers, agents, tools, or web content (`403 Forbidden` on REST, `(False, ...)` in controller).
- **Zero Resurrection Guarantee:** Explicit human reset transitions `SafetyController` back to `SafetyState.NORMAL` (or `HOOK_UNAVAILABLE_SUSPENDED` if required OS hooks remain failed) and increments `safety_generation`. Cancelled tasks stay `CANCELLED`/`OUTCOME_UNKNOWN`, revoked approvals stay `REVOKED`, and revoked perception consent/frames remain cleared.
- **Process Restart Semantics:** Because cancelled tasks and revoked approvals are persisted durably in SQLite (`TaskStateStore` + `ApprovalManager`), and `ObservationConsent` is non-persistent across shutdown (`PerceptionService`), restarting SAM after an emergency stop never resumes cancelled execution or screen observation.
