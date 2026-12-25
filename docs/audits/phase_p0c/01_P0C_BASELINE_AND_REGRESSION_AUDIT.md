# Phase P0-C Baseline & Entry Regression Audit

## 1. Repository & Working-Tree State

- **Workspace:** `c:\Users\kvred\projects\ai-assistant`
- **Branch:** `automation/browser`
- **HEAD Commit:** `fc3ad1916176f6bbadcd81349e77446cf91909e0`
- **Preceding Completed Phases:** `P-ENV`, `P0-A`, and `P0-B` (`docs/audits/phase_p0b/` preserved intact).
- **Independent Model Runtime Check (`sam-model-runtime\scripts\status.ps1 -Json`):** `"services": {}` (idle before and after safety validation; `system_total_ram_mb: 32384.6`, `system_available_ram_mb: 13154.2`).
- **Pre-existing Uncommitted Scope Preserved:** No resets, stashes, or discards were executed; all Phase `P0-C` additions and edits were layered cleanly onto the existing working tree.

### Key Files Added or Updated in Phase P0-C
- **Contracts & Events & Config:** `contracts/safety.py`, `contracts/__init__.py`, `core/system_events/event_types.py`, `config/settings.py`, `.env.example`
- **Safety Core & Non-Keylogging Win32 Hooks:** `security/safety_controller.py`, `security/input_arbiter.py`, `security/approval_manager.py` (`revoke_all_active_approvals`)
- **Tagged Native Input Dispatcher:** `execution/native_input.py`
- **Dispatch Boundary Enforcement:** `execution/tools/base.py`, `execution/tools/calling_layer.py`, `execution/harness.py`, `orchestration/orchestrator.py`, `orchestration/scheduling/scheduler.py`, `capabilities/browser/task_manager.py`, `capabilities/browser/generic_engine.py`, `core/vision_manager.py`
- **Native Callers Tagged:** `capabilities/desktop/mouse.py`, `capabilities/desktop/keyboard.py`, `capabilities/browser/drivers/deduplication.py`, `capabilities/browser/drivers/interaction_manager.py`, `capabilities/browser/drivers/navigation_manager.py`, `capabilities/whatsapp/driver.py`, `capabilities/whatsapp/sender.py`, `capabilities/spotify/controller.py`, `capabilities/spotify/shortcuts.py`
- **Composition, Server & UI Controls:** `bootstrap/composition.py`, `bootstrap/lifecycle.py`, `server/schemas.py`, `server/router.py`, `frontend/src/services/api.ts`, `frontend/src/components/common/Header.tsx`, `frontend/src/App.tsx`
- **Perception Instrumentation Corrections (§18):** `perception/service.py`, `scratch/run_p0b_perception_benchmark.py`, `docs/audits/phase_p0b/06_PERCEPTION_PERFORMANCE_BENCHMARK_CORRECTED.csv`
- **Test Selection & Safety Tests:** `scripts/select_tests.py`, `tests/safety/test_safety_contracts_and_killswitch.py`, `tests/safety/test_safety_concurrency_and_execution_gates.py`, `tests/safety/test_windows_input_arbiter_and_security.py`

## 2. Entry Regression Audit (P0-B `T3` Failures + Gateway Failover)

All 10 failures from the prior P0-B `T3` run and the 3 gateway failover failures were audited individually without relaxing legitimate security or production invariants:

### A. Fixed Test Fixture / API Contract Issues (Verified Passing in Isolation: `4 passed in 8.26s`)
1. `tests/core/test_coordinator_and_delegation.py::test_orchestrator_cancel_task_detailed_marks_cancelled`
   - **Root Cause:** Test stub omitted canonical step identity keys (`parent_task_id`, `step_id`, `plan_id`, `plan_version`) and used a `_slow_step(req)` signature incompatible with `**kwargs` forwarding in `Orchestrator`.
   - **Resolution:** Added canonical identity keys and `**kwargs` to `_slow_step` without altering cancellation logic.
2. `tests/core/test_phase1a_canonical_session.py::test_08_session_survives_multiple_voice_turns`
   - **Root Cause:** Outdated fixture instantiated `ConversationSession` without starting it (`session.start()`) and without mocked audio/wake dependencies under strict active-session gating.
   - **Resolution:** Passed `audio_input_runtime=MagicMock(), wake_detector=MagicMock()` and called `session.start()` before submitting voice turns.
3. `tests/services/test_phase10rc_continuous_listening.py::test_10rc_wp4_task_admission_returns_immediately_and_survives_task_finalization`
   - **Root Cause:** Same missing `session.start()` / mocked audio lifecycle setup.
   - **Resolution:** Updated test fixture cleanly; `_is_active` runtime check preserved.
4. `tests/services/test_stt_large_v3.py::test_11_12_continuous_active_session_and_return_to_listening`
   - **Root Cause:** Same missing `session.start()` fixture initialization.
   - **Resolution:** Updated fixture cleanly; preserves explicit wake-word / session lifecycle gating.

### B. Isolated-Pass Cross-Test Pollution (Classified)
5–7. `test_wp7_s15_role_aware_model_selection_privacy_and_provider_fallbacks`, `test_wp0_outbound_provider_payload_blocks_private_preference_clarification_and_credentials`, and `test_wp1_c_d_e_f_move_locks_evidence_levels_windows_fs_and_privacy_isolation`:
   - **Classification:** Passed cleanly when executed individually outside multi-module singleton pollution from 222 collected modules.

### C. Pre-Existing / Unrelated Defects Left Untouched & Documented (Honest Tracking)
8–10. `tests/providers/test_llm_gateway_failover.py` (`test_cloud_mode_excludes_local_models_for_chat_and_vision`, `test_immediate_failover_without_retry_or_sleep`, `test_cooldown_does_not_block_fallback`):
   - **Root Cause:** `config/settings.json` sets `"model_profile": "UNIFIED_MULTIMODAL"`, which `providers/llm/gateway.py` evaluates ahead of `elif profile == "CLOUD_ONLY" or llm_mode == "CLOUD":`, so tests setting `SAM_LLM_MODE=CLOUD` without overriding `SAM_MODEL_PROFILE=LEGACY` still retain `local_1`.
   - **Action Needed (Future/Gateway Cleanup):** Allow explicit `SAM_LLM_MODE=CLOUD` test/runtime override to take precedence or isolate test fixtures from repo `config/settings.json`.
11. `tests/core/test_phase3_barge_in.py::test_25_genuine_sustained_speech_triggers_barge_in`:
   - **Root Cause:** Synthetic constant `0.04` float array (`rms=0.03`) fails VAD detection and sits below the `0.035` RMS floor enforced in `interaction/voice/session.py:1371`.
12. `tests/execution/test_bus_search_authoritative.py::test_search_buses_delegates_to_browser_task_manager`:
   - **Root Cause:** Test expects `"search_bus"`, while refactored capability emits `"availability_search"`.
13. `tests/hardening/test_runtime_hardening.py::test_active_session_alone_does_not_force_acceptance`:
   - **Root Cause:** `"hmm yeah"` scores `0.65` in `IntentionalSpeechGate`, failing strict `< 0.65` boundary assertion.

## 3. Freefall Reference Provenance (MIT License)

Adapted finite-state kill-switch and Windows low-level hook concepts were reviewed solely as architectural references from `c:\Users\kvred\projects\freefall` without porting its full runtime:
- `LICENSE` SHA-256: `88609E5AF51D7179633B2F967375596B4D99DC9F3C58D713D3BE57B23BA9D9AD` (MIT)
- `clients/windows/src/hooks.rs` SHA-256: `191401C3988EAF6E01B9C004595BAEC79396948CA027C96245ADF4DE28BD05F6`
- `src/freefall/safety/killswitch.py` SHA-256: `ADC41A273FEA448BA63692782BC45564BC68ADA2C6C0289FD2D44FAA95260AA0`
- Full MIT copyright and provenance notice is preserved in `security/safety_controller.py` and `security/input_arbiter.py`.
