# Phase P0-C Test & Acceptance Summary

## 1. Execution Summary (Honest Separation by Suite & Timing)

Per `AGENTS.md` §5 and owner Phase P0-C testing governance:

### A. Final Post-Edit Safety `T3` Subsystem Gate (Latest Run, After All Code & Test Edits)
- **Command:** `$env:TESTING='1'; python scripts/select_tests.py --subsystem safety --tier T3 --run`
- **Targets (11 modules):**
  - `tests/architecture/test_architecture_rules.py`
  - `tests/capabilities/test_capability_registry.py`
  - `tests/contracts/test_task_state_invariants.py`
  - `tests/execution/test_phase9c_convergence_and_cancellation.py`
  - `tests/perception/test_perception_service_and_vision.py`
  - `tests/runtime/test_phase9r_c3_bootstrap.py`
  - `tests/safety/test_safety_concurrency_and_execution_gates.py`
  - `tests/safety/test_safety_contracts_and_killswitch.py`
  - `tests/safety/test_windows_input_arbiter_and_security.py`
  - `tests/security/test_phase9b_fail_closed_execution.py`
  - `tests/server/test_authoritative_endpoints.py`
- **Result:** **`85 passed in 99.85s`**, `returncode = 0`, 0 failures, 0 skipped.

### B. Final Post-Edit Cancellation & Executor Verification Run (After `scheduler.py` + `test_coordinator_and_delegation.py` Fix)
- **Command:** `$env:TESTING='1'; python -m pytest tests/core/test_coordinator_and_delegation.py tests/safety/ tests/execution/test_executor_agent.py -v --tb=short`
- **Result:** **`44 passed in 16.50s`**, 0 failures, 0 skipped.

### C. Frontend Build & Vitest Verification (After `frontend/` Edits, Unmodified Since)
- **Command:** `Set-Location frontend; npm run build; npx vitest run`
- **Result:**
  - `tsc && vite build`: **`✓ built in 4.32s`** (`returncode = 0`)
  - `vitest run`: **`13 passed (13)` test files, `81 passed (81)` tests**, 0 failed.

### D. Earlier Broad `T3` Changed-Files Fanout Run (`225` Modules — Preceded Final 2-File `scheduler.py`/`test_coordinator` Fix)
- **Command:** `$env:TESTING='1'; python scripts/select_tests.py --changed --tier T3 --run`
- **Result:** **`2,177 passed, 7 failed, 1 skipped, 2 deselected in 2985.38s`** + frontend `37 passed (2 files)` + `vite build`.
- **Disposition of the 7 Failures in That Run:**
  1. `test_orchestrator_cancel_task_detailed_marks_cancelled`: subsequently **fixed and re-verified passing** in Run B (`44 passed`).
  2–4. `test_wp7_s15_role_aware_model_selection_privacy_and_provider_fallbacks`, `test_wp0_outbound_provider_payload_blocks_private_preference_clarification_and_credentials`, `test_wp1_c_d_e_f_move_locks_evidence_levels_windows_fs_and_privacy_isolation`: previously classified cross-test singleton bleed (each passes cleanly in isolation; not re-run individually after Run D).
  5–7. Pre-existing unrelated baseline failures documented in Document 01 (`test_25_genuine_sustained_speech_triggers_barge_in`, `test_search_buses_delegates_to_browser_task_manager`, `test_active_session_alone_does_not_force_acceptance`).
- **Historical Context (Not Re-Run):** Phase `9F` historical baseline remains `1,944 passed` (`scratch/pytest_9f_final.xml`); full `T5` regression remains unauthorized unless explicitly requested.

## 2. Measured Latency Benchmark (`docs/audits/phase_p0c/06_SAFETY_PERFORMANCE_BENCHMARK.csv`)

Measured in isolated `AppRuntime` (`TESTING=1`, 30 stop/reset cycles + 10,000-call microbenchmarks + real Win32 `WH_KEYBOARD_LL`/`WH_MOUSE_LL` attach/detach):

| Metric | Mean | Median | P95 | Max | Unit | Method Notes |
| :--- | ---: | ---: | ---: | ---: | :---: | :--- |
| `hook_event_interpret_us` | 0.9655 | 0.9655 | 0.9655 | 0.9655 | µs | Non-keylogging conversion (`10,000` events) |
| `dispatch_gate_authorize_us` | 0.8755 | 0.8755 | 0.8755 | 0.8755 | µs | `SafetyController.authorize_dispatch()` overhead |
| `win32_ll_hook_attach_ms` | 0.960 | 0.960 | 0.960 | 0.960 | ms | Live OS `SetWindowsHookExW` attach + pump ready |
| `win32_ll_hook_detach_ms` | 0.488 | 0.488 | 0.488 | 0.488 | ms | `WM_QUIT` + `UnhookWindowsHookEx` teardown |
| `T0 -> T1` latch + gen bump | 0.0712 | 0.070 | 0.131 | 0.168 | ms | Trigger to atomic latch (`30` iterations) |
| `T0 -> T3` cancel/revoke/purge/hide | 1.9471 | 1.715 | 3.036 | 3.744 | ms | Cancel + approval revoke + FrameRing purge + viz hide |
| `T0 -> T4` held-input release | 2.3884 | 2.1694 | 3.555 | 4.1284 | ms | Includes `release_sam_held_inputs()` (mocked SendInput) |
| `T0 -> T5` quiesce + lease release | 2.5044 | 2.2809 | 3.6501 | 4.2249 | ms | Includes `mark_executor_quiesced` & lease release |
| `process_rss_delta_mb` | +5.418 | 208.15 | 213.57 | +2 thr | MB / Δthr | Process RSS `208.15 -> 213.57 MB`, threads `22 -> 24` |

## 3. Verification Classification Note (Synthetic vs. Physical Hardware Input)

- **Automated & OS Hook Lifecycle Verified:** Real Win32 `WH_KEYBOARD_LL` / `WH_MOUSE_LL` hook installation, pump readiness, clean unhook, duplicate-hook suppression, tagged `SendInput` struct construction (`dwExtraInfo = 0x53414D01`), and simulated event ingestion through `SafetyController` and all dispatch boundaries.
- **Physical Keyboard/Mouse Operator Acceptance (Requires Live Human Input):** Physically double-pressing the `Esc` key or moving/clicking the physical mouse during active live Chrome/Spotify automation was **not** emulated with fake physical OS driver injection. Document 10 provides the step-by-step live operator checklist.
