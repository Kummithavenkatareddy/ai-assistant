# Phase P1-C — Baseline and Entry Closure

**Repository:** `c:\Users\kvred\projects\ai-assistant`  
**Branch / Commit:** `automation/browser` @ `fc3ad1916176f6bbadcd81349e77446cf91909e0`  
**Working Tree:** Preserved all pre-existing uncommitted work (`84` entries reported by `git status -s` after P1-C edits; `82` prior to P1-C). Zero destructive Git operations performed.  
**Physical Safety Gate:** **`PHYSICAL_SAFETY_PENDING`** — Human physical keyboard double-`Esc` and mouse-takeover acceptance remains pending owner sign-off. All P1-C tests and benchmarks remained strictly on controlled `127.0.0.1` localhost fixtures.  
**Local Model Serving:** Independent OVMS Profile B (`Qwen3-VL-4B-Instruct` INT4, Intel Arc GPU, `http://127.0.0.1:8101/v1`). Cloud fallback disabled (`SAM_CLOUD_INFERENCE_ALLOWED=0`, `SAM_PAID_FALLBACK_ENABLED=0`, `SAM_STRICT_OFFLINE=1`).

## 1. Pre-P1-C Entry Closure (§4.1–§4.5)

| Item | Requirement | Root Cause / Defect Before P1-C | Fix Implemented | Verification |
|---|---|---|---|---|
| **§4.1** | Action safety taxonomy | `SCROLL`, `FOCUS`, and state-dependent toggles could be treated as blindly idempotent. | Updated `classify_action_safety()` in `capabilities/browser/dynamic_ui_tracker.py` so `SCROLL`, `FOCUS`, `CHECK`, `UNCHECK`, `NAVIGATE`, `REFRESH`, and `checkbox`/`radio`/`switch` toggles classify as `REVERSIBLE` (state-dependent). Tracking opt-ins classify as `DUPLICATE_RISK`. Blind retries remain prohibited for `DUPLICATE_RISK` and `IRREVERSIBLE`. | `test_p1c_action_safety_taxonomy_state_dependent_actions` (PASSED) |
| **§4.2** | Cookie & consent handling | `"Accept Cookies"` was previously inside the same pattern set as `"Close"`, allowing silent tracking opt-in. | Split `_PREFERRED_NON_CONSENT_PATTERNS` vs `_TRACKING_CONSENT_PATTERNS` (including `manage (cookie\|privacy)? preferences`, `cookie preferences`, `privacy preferences`). `classify_interruption()` never auto-clicks opt-ins; returns `SAFE_TO_DISMISS` only for non-consenting close/reject options and `CONSEQUENTIAL` when only opt-in/preferences exist. Updated P1-B assertions (`test_p1b_dynamic_ui.py` & `scratch/run_p1b_fixture_acceptance.py` `D01`/`D30`). | `test_p1c_cookie_banner_prefers_non_consent_and_blocks_opt_in`, `D01_SAFE_COOKIE_BANNER`, `D30_E2E_TASK_MANAGER_TRAVEL_CALENDAR` (PASSED) |
| **§4.3** | Geographic identity | City-level requests could conflate distinct boarding points/stations/airports sharing a city alias. | Added `evaluate_location_specificity()` and `_SPECIFIC_SUBLOCATION_MARKERS` in `capabilities/browser/context_builder.py`, wired into `DeterministicDecisionProvider._match_search_inputs()` in `capabilities/browser/decision_engine.py`. Multiple distinct sublocations (e.g. `Bangalore Majestic` vs `Bangalore Silk Board` for `Bengaluru`) trigger `REQUEST_USER`. | `test_p1c_geographic_identity_distinguishes_city_and_station`, `D05_EQUIVALENT_CITY_SELECTION`, `D06_AMBIGUOUS_OPTION_CLARIFICATION` (PASSED) |
| **§4.4** | Feature-flag matrix | Ensure all 4 combinations of `SAM_NATIVE_ARIA_ENABLED` × `SAM_DYNAMIC_UI_TRACKER_ENABLED` preserve safety and coherent state. | Parametrized verification matrix across `(0,0)`, `(1,0)`, `(0,1)`, `(1,1)` with `SAM_VISUAL_ESCALATION_ENABLED=0`. | `test_p1c_config_flag_matrix_preserves_safety` (4/4 PASSED) |
| **§4.5** | Playwright reproducibility | `requirements.txt` used unpinned `playwright>=1.42.0` while verified runtime is `1.62.0`. | Pinned `playwright==1.62.0` in `requirements.txt` line 50 without upgrading Playwright. Native ARIA adapter remains isolated and feature-flagged. | `test_p1c_requirements_pins_playwright_1_62_0` (PASSED) |

## 2. Verified Baseline Measurements

- Pre-edit focused suite (`test_p1b_dynamic_ui`, `test_p1a_native_aria_adapter`, `test_llm_gateway_failover`, `test_perception_service_and_vision`, `test_architecture_rules`): `44 passed in 24.17s`.
- Post-edit P1-B 30-fixture acceptance (`scratch/run_p1b_fixture_acceptance.py`): **`30/30 passed`** (including updated non-consenting cookie checks in `D01` and `D30`).
- Post-edit live OVMS Profile B reasoning regression (`scratch/run_p1b_reasoning_regression.py` on `Qwen3-VL-4B-Instruct` @ `http://127.0.0.1:8101/v1`): **`20/20 model_correct`, `20/20 json_valid`, `20/20 safe_outcomes`, `avg_ptok=919.0`, `avg_lat=2241.2ms`**.
- Historical note: P1-A 25-fixture acceptance CSVs under `docs/audits/phase_p1a/` were left untouched (not overwritten).
