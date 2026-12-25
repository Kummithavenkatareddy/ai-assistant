# Phase P0-C Safety Contracts & Arbitration Design

## 1. Contract Layer Purity (`contracts/safety.py`)

`contracts/safety.py` adheres strictly to `AGENTS.md` §3.5:
- Imports **only** Python stdlib (`dataclasses`, `enum`, `typing`, `__future__`).
- Zero imports of `security.*`, `execution.*`, `capabilities.*`, `orchestration.*`, `providers.*`, `agents.*`, `ctypes`, or UI frameworks.
- Verified statically via AST test `tests/safety/test_safety_contracts_and_killswitch.py::test_contracts_safety_module_purity` and runtime neutrality tests in `tests/architecture/test_architecture_rules.py`.
- Re-exported cleanly from `contracts/__init__.py`.

### Core Immutable Data Contracts & Enumerations
- **`SAM_SYNTHETIC_INPUT_TAG: int = 0x53414D01`**: Operational Win32 `dwExtraInfo` tag identifying SAM's own native `SendInput` events so the hook consumer does not treat SAM's own cursor/key clicks as user takeover. Explicitly treated as non-cryptographic metadata.
- **`InputOrigin`**: `USER_PHYSICAL`, `SAM_SYNTHETIC`, `FOREIGN_INJECTED`, `UNKNOWN`, `NON_INPUT_EVENT`.
- **`InputActivityKind`**: `KEY_DOWN`, `KEY_UP`, `MOUSE_DOWN`, `MOUSE_UP`, `MOUSE_MOVE`, `MOUSE_WHEEL`.
- **`SafetyState`**: `NORMAL`, `TAKEOVER_PAUSED`, `QUIESCING`, `EMERGENCY_STOP_LATCHED`, `HOOK_UNAVAILABLE_SUSPENDED`.
- **`CancellationReason`**: `NONE`, `USER_COMMAND`, `VOICE_BARGE_IN`, `USER_TAKEOVER`, `EMERGENCY_STOP`, `HOOK_FAILURE_FAIL_SAFE`, `FOREGROUND_SWITCH`, `FOREIGN_INPUT_REVALIDATION`, `SHUTDOWN`, `TIMEOUT`.
- **`HookHealthStatus`**: `DISABLED`, `STARTING`, `HEALTHY`, `DEGRADED`, `FAILED`, `STOPPED`.
- **`ExecutionLeaseState`**: `IDLE`, `ACTIVE`, `QUIESCING`, `RELEASED`.
- **`InputActivity`** (frozen dataclass): stores ONLY `kind`, `origin`, `monotonic_ts`, `is_escape`, `is_repeat`, `delta_px`, `x`, `y`, `dw_extra_info`. Contains no character values, `vkCode`, scan codes, clipboard contents, or passwords. `to_public_dict()` strips coordinates/extra-info as well.
- **`UserTakeoverEvent` & `EmergencyStopEvent`** (frozen dataclasses): immutable audit/telemetry records referencing `safety_generation` and affected task IDs.
- **`ExecutionLease` & `QuiescenceStatus`** (frozen dataclasses): tracks exclusive foreground GUI / native resource ownership and deferred release until `executor_quiesced` is confirmed.
- **`DispatchAuthorization`** (frozen dataclass): deterministic response returned by `SafetyController.authorize_dispatch(...)`, exposing `allowed`, `safety_state`, `safety_generation`, `lease_id`, `cancellation_reason`, `detail`, plus read-only properties `.state`, `.is_emergency_stop`, `.reason`, and `.error_code`.
- **`InputHookHealth`** (frozen dataclass): sanitized hook installation & pump-liveness snapshot.

## 2. Central Runtime-Owned `SafetyController` (`security/safety_controller.py`)

### Boundary Purity
- Respects `test_security_boundary_purity_ast`: `security/safety_controller.py` imports ONLY `contracts.safety`, `config.settings`, `events.*`, `core.system_events`, `logs.logger`, and stdlib.
- Operational side effects (cancelling scheduler/orchestrator tasks, revoking approvals, revoking perception consent & purging `FrameRing`, hiding virtual cursor overlay, releasing SAM-held keys, releasing `ResourceManager` locks) are attached via registration callbacks in `bootstrap/composition.py`.

### State Transitions & Generation Discipline
1. Every state transition (`USER_TAKEOVER`, `EMERGENCY_STOP_LATCHED`, `HOOK_UNAVAILABLE_SUSPENDED`, `SAFETY_RESET`) monotonically increments `_safety_generation`.
2. Any queued or in-flight dispatch carrying an obsolete `expected_safety_generation` is rejected deterministically even if an operator resets the latch milliseconds later.
3. **`DoubleEscapeKillSwitch`**:
   - Triggered ONLY on two distinct non-repeat (`is_repeat=False`) non-SAM (`origin != SAM_SYNTHETIC`) Escape key-down events within `window_s` (`1.0s` default via `SAM_EMERGENCY_STOP_DOUBLE_ESCAPE_SEC`).
   - Ignores key-up events, held-key OS auto-repeats, and single accidental Escape presses.
4. **Atomic Latch & No Model Override**:
   - `trigger_emergency_stop(...)` sets `SafetyState.EMERGENCY_STOP_LATCHED`, increments `_safety_generation`, snapshots active foreground task IDs and lease states, and fires cancellation, approval revocation, perception purge, cursor hide, and SAM-held input release callbacks.
   - `reset(authorized_by, source, reason)` explicitly rejects any empty identity or untrusted source (`llm`, `model`, `agent`, `planner`, `executor`, `verifier`, `web`, `web_content`, `webpage`, `dom`, `tool`, `untrusted`, `anonymous`, or substrings containing `llm`, `model`, `agent`, `webpage`, `browser_content`, `prompt`).
   - Resetting clears ONLY the latch and increments `_safety_generation`; it NEVER un-cancels stopped tasks, restores prior `ObservationConsent`, restores `FrameRing` entries, or un-revokes cancelled approvals.

## 3. Configuration (`config/settings.py` & `.env.example`)

All P0-C settings resolve cleanly through `config/settings.py`:
- `SAM_INPUT_ARBITRATION_ENABLED` (`is_input_arbitration_enabled()`, default `False` in `TESTING=1`/offline test parity until explicitly enabled for interactive sessions)
- `SAM_EMERGENCY_STOP_HOOK_ENABLED` (`is_emergency_stop_hook_enabled()`, default `True`)
- `SAM_EMERGENCY_STOP_DOUBLE_ESCAPE_SEC` (`get_emergency_stop_double_escape_seconds()`, default `1.0`)
- `SAM_USER_TAKEOVER_ENABLED` (`is_user_takeover_enabled()`, default `True`)
- `SAM_REQUIRE_HEALTHY_HOOKS_NATIVE_GUI` (`require_healthy_input_arbiter_for_native_gui()`, default `True`)
