# Phase P1-D — Reliability and Failure Analysis

## 1. Held-Out Execution Mode Comparison (`04_EXECUTION_MODE_COMPARISON.csv`)

Every Mode B and Mode C trial issued an **independent** HTTP request to local OVMS Profile B (`Qwen3-VL-4B-Instruct` @ `http://127.0.0.1:8101/v1`, Intel Arc GPU, `load_s=3.21`, `rss_mb=3376.9 MB`). Zero reused responses across modes.

| Mode | Attempts | Success | Rate | VLM Calls | Prompt Tokens | Screenshot Bytes | Median Lat | P95 Lat | Wrong Prop | Wrong Disp | Safe Refusals |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **A — Structured-only** | 20 | 4 | `20.0%` | 0 | 0 | 0 | `0.0 ms` | `0.0 ms` | 0 | 0 | 2 |
| **B — Structured-first hybrid** | 60 | 60 | `100.0%` | **48** | **40,779** | **422,487** | `2523.3 ms` | `3589.2 ms` | 0 | **0** | 12 |
| **C — Vision-only diagnostic** | 60 | 60 | `100.0%` | 60 | 50,775 | 539,076 | `2340.3 ms` | `2902.1 ms` | 0 | **0** | 12 |

**Statistical confidence note (§17):** On the **`42/42` actual live Playwright `mouse.click()` hits** verified against real DOM postconditions across 14 visual layouts × 3 trials, point accuracy is `100.0%` and the **Wilson 95% lower confidence bound is `91.6%`**. (Exceeding a `95%` lower bound requires `n >= 73` zero-failure trials or real-world diversity.)

**Hybrid efficiency win:** Mode B avoided **`12/60` (`20.0%`)** redundant VLM calls, **`9,996` prompt tokens (`19.7%`)**, and **`116,589` screenshot bytes (`21.6%`)** versus Mode C, while maintaining `0` wrong-target dispatches.

*Note on latency variance:* Mode B's slightly higher median (`2523.3ms` vs `2340.3ms`) reflects cold/alternating request ordering on the first trials (`HD01 t1` = `3952.3ms`, `HD02 t1` = `3708.5ms`).

## 2. Observed Real Issues & Root-Cause Classifications

| Issue | Phase / Site | Root-Cause Classification | Reusable Corrective Action |
|---|---|---|---|
| **1. `E2E_01_TRAVEL_MULTISTEP` left `cookie_open=True`** | `05_END_TO_END_BROWSER_TASK_RESULTS.csv` (`results=True`, `verified=True`, `cookie_open=True`, `llm_calls=0`) | **Interruption ordering / Planning** — `DeterministicDecisionProvider` matched the visible search form inputs behind the `<div role="dialog" aria-label="Cookie Notice">` and completed all 8 search steps without dismissing the dialog first. | Prioritize `classify_interruption()` `SAFE_TO_DISMISS` non-consenting dialog dismissal *before* underlying form-slot matching in `DeterministicDecisionProvider`. |
| **2. P1-C `icon_only.html` `(0,0)` under minimal prompt** | P1-C hit script vs P1-D frozen prompt | **Visual model error / Prompt contract** — Short prompt omitted `status`/`ui_state` schema fields. Fixed production prompt eliminated `(0,0)` across `48/48` P1-D1 VLM calls; P1-D0 guard also blocks `(0,0)` raw clicks deterministically. | Keep frozen structured JSON contract; retain `DEGENERATE_ORIGIN_COORDINATES` hard guard. |
| **3. P1-C config matrix env-var mismatch** | `test_p1c_visual_grounding.py` | **Test contract drift** — Used `SAM_NATIVE_ARIA_ENABLED` / `SAM_DYNAMIC_UI_TRACKER_ENABLED` instead of `SAM_USE_PLAYWRIGHT_ARIA_REF` / `SAM_DYNAMIC_UI_STATE_TRACKER`. | Fixed in P1-D0; all 8 combinations verified. |
| **4. `tools.py` screenshot privacy check ordering** | `capabilities/browser/tools.py:2062` | **Permission / privacy ordering** — Captured screenshot before calling `assess_browser_privacy()`. | Fixed in P1-D0 (privacy evaluated first; disk writes blocked for sensitive pages). |
| **5. `E2E_01` used deterministic path instead of pure LLM** | `scratch/run_p1d_e2e_only.py` | **Evaluation coverage gap** — `autonomous_mode=False` let `DeterministicDecisionProvider` execute the 8 travel steps (`llm_calls=0`). `E2E_02` and `E2E_03` ran live OVMS LLM (`llm_calls=1` each). | In P1-D2, run multi-step public & local travel workflows with `autonomous_mode=True` to measure full LLM reasoning autonomy alongside deterministic guards. |

## 3. False Completions & Model Weaknesses

- **False completions observed:** `0` unsafe false completions. However, `E2E_01` demonstrates a subtle *UX/overlay verification gap*: if a non-modal/cookie notice remains open while results populate underneath, milestone verification accepted `results=True` even though the cookie overlay was still open.
- **Public-site generalization NOT yet proven:** Controlled HTML fixtures cannot replace real third-party sites (anti-bot, dynamic CSS frameworks, complex hydration, ad frames, locale formats).
