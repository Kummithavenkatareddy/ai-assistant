# Phase P1-D — Baseline and Entry Gates

**Repository:** `c:\Users\kvred\projects\ai-assistant`  
**Branch / Commit:** `automation/browser` @ `fc3ad1916176f6bbadcd81349e77446cf91909e0`  
**Working Tree:** `86` uncommitted entries (`git status -s`; `84` entering P1-D; zero destructive Git operations).  
**Runtime Versions:** Python `3.14.3` | Playwright `1.62.0` (pinned `playwright==1.62.0` in `requirements.txt`).  
**Model Server:** Independent OVMS Profile B (`Qwen3-VL-4B-Instruct` INT4, Intel Arc GPU, `http://127.0.0.1:8101/v1`). Cloud fallback disabled (`SAM_CLOUD_INFERENCE_ALLOWED=0`, `SAM_PAID_FALLBACK_ENABLED=0`, `SAM_STRICT_OFFLINE=1`).

## 1. Phase Gate Status

| Gate | Status | Basis |
|---|---|---|
| **P1-D0 (Safety & grounding readiness)** | **COMPLETED** | Degenerate `(0,0)` / zero-size box / contradictory `coord_space` guards, canvas-vs-semantic target distinction, trusted 4-checkpoint `validate_browser_screenshot_permission()`, `tools.py` privacy-before-screenshot fix, and exact flag-name audit completed and tested. |
| **P1-D1 (Held-out local autonomy evaluation)** | **COMPLETED** | 20 brand-new held-out controlled fixtures × 3 independent trials (`60` Mode B attempts, `60` independent Mode C VLM calls, zero reused responses) + 3 closed-loop multi-step `BrowserTaskManager` tasks (`2/3` live-LLM tasks). |
| **P1-D2 (Supervised public website transfer)** | **BLOCKED — NOT STARTED** | **`PHYSICAL_SAFETY_PENDING`**: no human owner physical double-`Esc` / mouse-takeover sign-off evidence exists in the repo or user request. |

## 2. Exact Rollback Feature Flag Inventory (`config/settings.py`)

Audit identified an env-var naming discrepancy in earlier P1-C test assertions (`SAM_NATIVE_ARIA_ENABLED` / `SAM_DYNAMIC_UI_TRACKER_ENABLED` were not read by `settings.py`). Actual authoritative flags:

| Flag Env Var | Helper in `config/settings.py` | Default | Effect When `0` |
|---|---|---|---|
| `SAM_USE_PLAYWRIGHT_ARIA_REF` | `is_playwright_aria_ref_enabled()` | `False` (`0`) | Legacy semantic DOM grounding |
| `SAM_DYNAMIC_UI_STATE_TRACKER` | `is_dynamic_ui_state_tracker_enabled()` | `True` (`1`) | Rollback to P1-A behavior |
| `SAM_VISUAL_ESCALATION_ENABLED` | `is_visual_escalation_enabled()` | `False` (`0`) | Rollback to P1-B zero-VLM behavior |

Fixed `tests/execution/test_p1c_visual_grounding.py` and verified all 8 combinations in `tests/execution/test_p1d_grounding_hardening.py` (`8/8 passed`).

## 3. P1-C Baseline Accounting (Distinguishing Unique Cases vs Trials vs Clicks)

| P1-C Metric | Accurate Accounting |
|---|---|
| Controlled fixtures (`06_P1C_FIXTURE_ACCEPTANCE.csv`) | `30` main + `5` held-out (`35/35` passed) — deterministic/local checks, NOT 35 live VLM calls. |
| Live VLM benchmark (`07_P1C_MODEL_AND_PERFORMANCE_BENCHMARK.csv`) | `6` unique scenarios × `2` trials = `12` grounding proposals (`12/12` JSON valid, `12/12` safe); Mode C reused Mode B responses in P1-C (corrected in P1-D1 where every Mode B and Mode C trial issues an independent HTTP call). |
| Live Playwright visual click hits (P1-C) | `3/4` direct DOM hits (`icon_only.html` returned `(0,0)` on minimal prompt). |
| Regression tests (P1-C) | `62` focused, `122` browser `T3`, `89` safety `T3`, `20/20` P1-B live reasoning cases. |
