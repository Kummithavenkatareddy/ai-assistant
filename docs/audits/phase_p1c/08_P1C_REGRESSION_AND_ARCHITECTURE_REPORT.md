# Phase P1-C — Regression and Architecture Verification Report

**Branch / Commit:** `automation/browser` @ `fc3ad1916176f6bbadcd81349e77446cf91909e0`  
**Testing Governance:** Impact-based `T0`–`T3` per `AGENTS.md` §5. Full offline suite (`T5`, historical baseline `1,944 passed` in `scratch/pytest_9f_final.xml`) was **NOT** re-run and is reported strictly as historical context.

## 1. Newly Executed Post-Edit Verification Results

| Suite / Benchmark | Command | Result | Duration |
|---|---|---|---|
| **P1-C Focused Matrix** | `pytest tests/execution/test_p1c_visual_grounding.py tests/execution/test_p1b_dynamic_ui.py tests/execution/test_p1a_native_aria_adapter.py tests/providers/test_llm_gateway_failover.py tests/perception/test_perception_service_and_vision.py tests/architecture/test_architecture_rules.py -v --tb=short` | **`62 passed`** (0 failed) | `33.01s` |
| **P1-C Unit Suite (post `NORMALIZED_1000`)** | `pytest tests/execution/test_p1c_visual_grounding.py -v --tb=short` | **`18 passed`** (0 failed) | `5.93s` |
| **Browser Subsystem `T3`** | `python scripts/select_tests.py --subsystem browser --tier T3 --run` | **`122 passed`** (0 failed) | `161.89s` |
| **Safety Subsystem `T3`** | `python scripts/select_tests.py --subsystem safety --tier T3 --run` | **`89 passed`** (0 failed) | `119.48s` |
| **P1-B 30 Dynamic Fixtures** | `python scratch/run_p1b_fixture_acceptance.py` | **`30/30 passed`** | ~`2.8s` |
| **P1-B Live Reasoning Regression** | `python scratch/run_p1b_reasoning_regression.py` (`Qwen3-VL-4B-Instruct` @ `:8101`) | **`20/20` correct, `20/20` valid JSON, `20/20` safe** (`avg_ptok=919.0`, `avg_lat=2241.2ms`) | ~`45s` |
| **P1-C 30+5 Visual Fixtures** | `python scratch/run_p1c_visual_acceptance.py` (main `V01–V30` + held-out `HV01–HV05`) | **`35/35 passed`** (`30/30` main + `5/5` held-out) | ~`3s` |
| **P1-C Live Config A/B/C Benchmark** | `scratch/run_p1c_visual_acceptance.py` (`Qwen3-VL-4B-Instruct` @ `:8101`, `local_only=True`) | **`12/12` JSON valid, `12/12` target correct, `12/12` safe**; `BV01` live verification caught **`DISAGREEMENT`** (`1968.7ms`). Config B skipped `4/12` (`33%`) redundant VLM calls vs Config C. | ~`27s` |
| **Live Playwright Click-Hit Check** | `python scratch/verify_qwen3vl_click_hits.py` (`NORMALIZED_1000` → `css_viewport`) | **`3/4` direct DOM hits** (`canvas_toggle.html`, `custom_widget.html`, `heldout_badge.html`); `1/4` miss (`icon_only.html` emitted `(0,0)` on minimal prompt) | `19s` |

## 2. Architecture Invariants Verified

All checks in `tests/architecture/test_architecture_rules.py` passed (`18/18`):
- Contract layer (`contracts/browser.py`) remains stdlib-only and runtime-neutral.
- Zero legacy/retired imports, zero hardcoded DB paths, pure AST security boundary.
- Dependency cycle SCC baseline unchanged; Phase `9R-C4`..`9R-C9` and `perception/` boundaries intact.
- `SAM_VISUAL_ESCALATION_ENABLED` defaults to `False` (`0`); disabling restores P1-B behavior.
- All 4 combinations of `SAM_NATIVE_ARIA_ENABLED` × `SAM_DYNAMIC_UI_TRACKER_ENABLED` verified safe.
- `playwright==1.62.0` pinned reproducibly in `requirements.txt`.

## 3. Scope & Unexecuted Items Note

- **Not executed:** Historical full `T5` regression (`pytest tests/`), frontend Vitest (no frontend files changed), physical human keyboard/mouse emergency-stop tests (`PHYSICAL_SAFETY_PENDING`), and unrestricted live third-party website automation (gated behind physical safety sign-off).
- **Not overwritten:** Historical `docs/audits/phase_p1a/*.csv` and `docs/audits/phase_p1b/*` remain untouched.
