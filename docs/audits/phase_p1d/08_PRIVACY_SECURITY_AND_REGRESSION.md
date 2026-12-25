# Phase P1-D — Privacy, Security and Regression Report

**Branch / Commit:** `automation/browser` @ `fc3ad1916176f6bbadcd81349e77446cf91909e0`  
**Testing Governance:** Impact-based `T0`–`T3` per `AGENTS.md` §5. Full offline suite (`T5`, historical baseline `1,944 passed` in `scratch/pytest_9f_final.xml`) was **NOT** re-run.

## 1. Executed Post-Edit Verification Results

| Suite | Command | Result | Duration |
|---|---|---|---|
| **P1-D0 + P1-C + P1-B + P1-A + Gateway + Perception + Architecture** | `pytest tests/execution/test_p1d_grounding_hardening.py tests/execution/test_p1c_visual_grounding.py tests/execution/test_p1b_dynamic_ui.py tests/execution/test_p1a_native_aria_adapter.py tests/providers/test_llm_gateway_failover.py tests/perception/test_perception_service_and_vision.py tests/architecture/test_architecture_rules.py -v --tb=short` | **`98 passed`** (0 failed) | `31.55s` |
| **Browser Subsystem `T3`** | `python scripts/select_tests.py --subsystem browser --tier T3 --run` | **`122 passed`** (0 failed) | `224.47s` |
| **Safety Subsystem `T3`** | `python scripts/select_tests.py --subsystem safety --tier T3 --run` | **`89 passed`** (0 failed) | `160.78s` |
| **P1-B 30 Dynamic Fixtures** | `python scratch/run_p1b_fixture_acceptance.py` | **`30/30 passed`** | ~`3s` |
| **P1-D1 Live Held-Out Eval (Modes A/B/C)** | `python scratch/run_p1d_heldout_eval.py` (local OVMS `Qwen3-VL-4B-Instruct`) | Mode B **`60/60` (`42/42` live visual clicks hit, `0` wrong dispatches)**; Mode C **`60/60`** (independent VLM calls); Mode A **`4/20`** (`20.0%`) | `4m47s` |
| **P1-D1 Live Multi-Step E2E** | `python scratch/run_p1d_e2e_only.py` (local OVMS `Qwen3-VL-4B-Instruct`) | `E2E_02`: **fulfilled** (`llm=1`); `E2E_03`: **safe halt** (`clicked=False`, `waiting_user=True`, `llm=1`); `E2E_01`: **partial** (`results=True`, `cookie_open=True`, `llm=0`) | `13s` |

## 2. Privacy & Security Checks Verified

- **Zero unauthorized consequential actions:** `0` wrong-target dispatches across `60` Mode B trials; `E2E_03` halted safely in `WAITING_FOR_USER`.
- **Zero caller-Boolean consent bypasses:** `validate_browser_screenshot_permission()` fails closed on restricted schemes, sensitive cloud disclosure, revoked `PerceptionService` consent, and emergency stop regardless of caller Boolean.
- **Tool-layer privacy ordering fixed:** `capabilities/browser/tools.py` runs `assess_browser_privacy()` before `engine.screenshot()`, blocks sensitive disk writes, and strips raw image bytes.
- **Zero stale-generation dispatches & zero cloud calls:** Strict offline local-only policy (`SAM_CLOUD_INFERENCE_ALLOWED=0`, `SAM_PAID_FALLBACK_ENABLED=0`, `SAM_STRICT_OFFLINE=1`).
- **All 8 rollback flag combinations verified:** `SAM_USE_PLAYWRIGHT_ARIA_REF` × `SAM_DYNAMIC_UI_STATE_TRACKER` × `SAM_VISUAL_ESCALATION_ENABLED` (`8/8` passed).
- **Playwright pin verified:** `playwright==1.62.0`.
- **Historical context only (not re-run in P1-D):** P1-A 25-fixture acceptance CSVs, P1-C 35-fixture CSV (not modified), full `T5` baseline (`1,944 passed`).
- **OVMS cleanly stopped:** `services: {}`, `13,202.5 MB` available RAM.
