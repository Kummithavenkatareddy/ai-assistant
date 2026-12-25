# Phase P0-B — Architectural Compliance and Security Review

**Phase:** P0-B (`Continuous Local Visual Perception Foundation`)  
**Repository:** `c:\Users\kvred\projects\ai-assistant` (`automation/browser`, HEAD `fc3ad1916176f6bbadcd81349e77446cf91909e0`)  

## 1. Architectural Governance Compliance (`AGENTS.md`)

1. **Four-Agent Architecture Preserved:** Zero additional agents introduced (`MainAgent`, `PlannerAgent`, `PydanticAIExecutionAgent`, `VerifierAgent`, `Orchestrator`, `DeterministicScheduler` unchanged). `PerceptionService` is owned solely by `AppRuntime` ([bootstrap/composition.py](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/composition.py)) and stopped deterministically by [bootstrap/lifecycle.py](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/lifecycle.py).
2. **Contract Layer Purity (`AGENTS.md` §3.5):** [contracts/perception.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/perception.py) imports only Python stdlib + `typing` and uses `@dataclass(frozen=True)` with scalar/tuple fields. Verified by both `test_dependency_direction_contracts_are_runtime_neutral` and `test_contracts_perception_purity_and_immutability`.
3. **One-Way Dependency Acyclicity:** Enforced by `test_dependency_direction_perception_boundaries` and `test_dependency_cycle_scc_baseline_does_not_grow` in [tests/architecture/test_architecture_rules.py](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py) (`18/18 PASSED`):
   - `perception/` does **not** import `core.vision_manager`, `core.desktop_context_manager`, `bootstrap`, `providers`, `server`, `agents`, or `orchestration`.
   - `VisionManager` imports `perception.service` one-way; `AppRuntime` subscribes `DesktopContextManager` to `perception_service.on_desktop_context_update`.
4. **No Competing Model Gateways or Duplicate Local Weights:** All explicit local visual queries route through `VisionManager.analyze_recent_observation()` -> `providers/llm/gateway.py:generate_vision()`, targeting external Profile B OVMS (`127.0.0.1:8101/v1`).

## 2. Security & Privacy Verification Evidence

- **Startup / Passive Default Verification:**
  - `SAM_ENABLE_CONTINUOUS_PERCEPTION=0` by default (`test_perception_config_defaults_disabled_and_strict_offline`).
  - Even with `enabled=True`, startup enters `PAUSED` with `has_consent=False` and executes `0` grabs until explicit `ObservationConsent` is granted (`test_startup_disabled_and_flag_alone_never_captures`).
  - `test_isolated_app_runtimes_do_not_share_perception_state` confirms multiple isolated `AppRuntime` instances own independent `PerceptionService` instances and cleanly reach `STOPPED` on shutdown.
- **Race-Condition & TOCTOU Tests (`tests/perception/test_perception_service_and_vision.py`):**
  - `test_race_consent_revoked_and_sensitive_switch_mid_grab_fail_closed`: consent revocation mid-grab prevents retention; mid-grab switch to `1password.exe` immediately transitions to `PRIVACY_BLOCKED` and purges ring (`0` frames retained).
  - `test_concurrent_reader_vs_revocation_and_shutdown_during_capture`: reader racing revocation never receives revoked frame bytes; shutdown during active grab joins cleanly and terminates backend (`STOPPED`).
  - `test_frame_ring_waiter_wakes_on_generation_invalidation_and_shutdown`: sleepers abort cleanly with `STALE_GENERATION` / `DISABLED`.
- **Trusted Endpoint Gate (`test_trusted_diagnostic_endpoints_and_no_unrestricted_tool_exposure`):**
  - Perception routes in [server/router.py](file:///c:/Users/kvred/projects/ai-assistant/server/router.py#L1189-L1308) require `Depends(verify_token)`.
  - `ToolRegistry` contains no unrestricted screen-capture/perception-activation tools (`start_perception`, `capture_screen_continuous` absent).
- **Telemetry / EventBus Scrubbing (`test_lifecycle_consent_purge_and_sanitized_events_never_leak_raw_bytes`):**
  - Zero raw image bytes (`rgb_bytes`, `encoded_image_bytes`, `JFIF`), window titles, or browser URLs observed in EventBus payloads or `TelemetryCollector`.
  - `_SENSITIVE_KEYS` in [events/telemetry.py](file:///c:/Users/kvred/projects/ai-assistant/events/telemetry.py#L25-L38) scrubs perception image byte/title keys automatically.
- **Real OS Auto-Lock Verification During Sustained Run (`task-1602`):**
  - When Windows workstation auto-lock engaged ~12 minutes into the initial unattended run, `ObservationPrivacyPolicy` transitioned to `PRIVACY_BLOCKED` across `466 + 91 + 177` ticks with `0` frames captured/retained and `0` model requests.

## 3. Executed Regression Gates & Honest Scope Disclosures

### A. Focused P0-B Perception, Architecture, Runtime, Security & Server Gate (`task-1662` + `task-1556`)
- **`tests/perception/` + `tests/architecture/test_architecture_rules.py` + `tests/runtime/` + `tests/security/` + `tests/server/` + `tests/providers/` (`TESTING=1`, `-m "not hardware and not live_app and not live_llm and not benchmark"`):** **`338 passed, 3 failed, 1 skipped in 442.69s`**.
  - `tests/perception/`: **`17 passed`** (`test_live_ovms_profile_b_vision_manager_query` skipped cleanly offline when port `8101` is off).
  - `tests/architecture/test_architecture_rules.py`: **`18/18 passed`**.
  - `tests/runtime/`, `tests/security/`, `tests/server/`: **100% passed (`0` failures)**.
  - Only the 3 pre-existing failover tests in `tests/providers/test_llm_gateway_failover.py` (`test_cloud_mode_excludes_local_models_for_chat_and_vision`, `test_immediate_failover_without_retry_or_sleep`, `test_cooldown_does_not_block_fallback`) failed due to existing gateway test/mock configuration unrelated to P0-B (`test_phase_p_env_integration.py` passed).
- **Live OVMS + Real Win32 Window Integration (`task-1556`):** Starting Profile B OVMS (`8101/v1`) and running `tests/perception/test_perception_windows_integration.py` yielded **`2 passed in 7.92s`** (`0` skipped), confirming real `WDA_EXCLUDEFROMCAPTURE` virtual cursor exclusion and live `Qwen3-VL-4B-Instruct` window inspection.

### B. Full Impact-Selected `T3` Run (`task-1618` — 222 Backend Modules)
- Because P0-B extended `bootstrap/composition.py`, `bootstrap/lifecycle.py`, and `contracts/__init__.py`, `scripts/select_tests.py --changed --tier T3 --run` escalated across `222` modules: **`2,155 passed, 10 failed, 1 skipped, 2 deselected in 3,255.40s`**.
- Re-running all 10 failed cases directly in `task-1654`: 3 passed in isolation (`test_phase12_agent_acceptance`, `test_phase12_wp0_gate`, `test_phase14_integrated_acceptance`); the remaining 7 failed on pre-existing non-perception fixtures (`scheduler.py:1199` missing canonical identity in `test_coordinator_and_delegation.py`, older voice/barge-in session mocks in `test_phase1a_canonical_session.py` / `test_phase3_barge_in.py` / `test_phase10rc_continuous_listening.py` / `test_stt_large_v3.py`, `speech_gate` score `0.65` in `test_runtime_hardening.py`, and `BrowserTaskManager` `availability_search` goal name in `test_bus_search_authoritative.py`). **Zero** failures implicated P0-B perception modules.
- **Note:** Historical `1,944 passed` baseline (`scratch/pytest_9f_final.xml`) remains archival only.
