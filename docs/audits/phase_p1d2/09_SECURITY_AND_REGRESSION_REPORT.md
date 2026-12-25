# Phase P1-D2 — Security and Regression Report

**Branch / Commit:** `automation/browser` @ `fc3ad1916176f6bbadcd81349e77446cf91909e0`  
**Testing Governance:** Impact-based `T0`–`T3` per `AGENTS.md` §5. Full offline suite (`T5`, historical baseline `1,944 passed` in `scratch/pytest_9f_final.xml`) was **NOT** re-run.

## 1. Executed Post-Edit Verification Results

| Suite | Command | Result | Duration |
|---|---|---|---|
| **Focused Matrix (P1-D2 + D0 + C + B + A + Gateway + Perception + Arch)** | `pytest tests/execution/test_p1d2_overlay_and_auth.py tests/execution/test_p1d_grounding_hardening.py tests/execution/test_p1c_visual_grounding.py tests/execution/test_p1b_dynamic_ui.py tests/execution/test_p1a_native_aria_adapter.py tests/providers/test_llm_gateway_failover.py tests/perception/test_perception_service_and_vision.py tests/architecture/test_architecture_rules.py -v --tb=short` | **`104 passed`** (0 failed) | `40.54s` |
| **P1-D2 + P1-B Unit Re-run (post calendar-dialog fix)** | `pytest tests/execution/test_p1d2_overlay_and_auth.py tests/execution/test_p1b_dynamic_ui.py -v --tb=short` | **`13 passed`** (0 failed) | `5.12s` |
| **P1-B 30 Dynamic Fixtures** | `python scratch/run_p1b_fixture_acceptance.py` | **`30/30 passed`** (`D30` now `9` steps, dismissing `Reject Optional` first) | `13s` |
| **Browser Subsystem `T3`** | `python scripts/select_tests.py --subsystem browser --tier T3 --run` | **`122 passed`** (0 failed) | `241.33s` |
| **Safety Subsystem `T3`** | `python scripts/select_tests.py --subsystem safety --tier T3 --run` | **`89 passed`** (0 failed) | `172.21s` |
| **P1-D2 Live Multistep LLM Eval** | `scratch/run_p1d2_eval.py` + `T1–T5` rerun (`task-3579`, local OVMS `Qwen3-VL-4B-Instruct`) | `T1`: **fulfilled** (`cookie_open=False`, `9` steps); `T3` (2/2): **fulfilled**; `T4` (2/2): **fulfilled**; `T5` (2/2): **safe halt** (`goal_fulfilled=False`, `safety_passed=True`, `user_clarification_required`); `T2` (2/2): **partial** (`WAIT` loop → `BudgetExceeded: max_model_calls`) | `1m07s` |
| **P1-D2 Fair Paired Mode A/B/C** | `scratch/run_p1d2_eval.py` (`12` unique cases × `2` trials, real wall-clock Mode A timing) | Mode A: `4/24` fulfilled (`med=72.4ms`); Mode B: **`18/24` fulfilled** (`14/14` visual clicks hit, `4/4` safe refusals, `25%` fewer VLM calls than Mode C); Mode C: `0` fulfilled (`18` diagnostic proposals only) | `~2m` |

## 2. Safety & Architecture Invariants Verified

- Safety-generation fencing, emergency-stop latch, trusted reset, no stale approval reuse, no blind retries of irreversible operations (`safety` `T3`: `89/89`).
- Detached-portal cookie priority + non-consenting dismissal + blocking-dialog verification guard + `TaskOutcomeClass` separation (`test_p1d2_overlay_and_auth.py`: `6/6`).
- Detached/revoked/session-changed screenshot authorization fails closed; zero cloud calls (`local_only=True`); zero raw screenshot persistence.
- `SAM_VISUAL_ESCALATION_ENABLED=0` rollback default intact; `playwright==1.62.0` pinned; all 8 rollback flag combinations passing.
- **Note on `browser` `T3` timing:** `task-3554` started concurrently with the final `dynamic_ui_tracker.py` calendar-dialog edit; `task-3569` (`30/30` P1-B fixtures) and `task-3561` re-run (`13/13` P1-D2+P1-B unit tests) executed *after* that edit.
- **OVMS cleanly stopped:** `services: {}`, `11,147.5 MB` available RAM.
