# 01 — Phase P1-B Entry Gate & Frozen Pre-P1-B Baseline

**Phase:** `P1-B` (Dynamic Website State Understanding, Reliable Interaction & Autonomous Browser Recovery)  
**Branch / HEAD:** `automation/browser` @ `fc3ad1916176f6bbadcd81349e77446cf91909e0`  
**Execution Date:** `2026-12-20`  
**Physical Safety Gate Status:** **`PHYSICAL_SAFETY_PENDING`** (Live unattended public-site autonomy remains strictly gated pending human double-`Esc` & physical mouse-takeover verification; controlled localhost HTML/JS Playwright fixture execution & local-only OVMS inference authorized).

---

## 1. Playwright Dependency Audit (§4A)

- **Installed Python Package:** `playwright==1.62.0` (`Location: C:\Users\kvred\AppData\Local\Python\pythoncore-3.14-64\Lib\site-packages`, `CreationTime: 2026-08-27 22:42:31`, `INSTALLER: pip`).
- **Installed Node Driver CLI:** `Version 1.62.0` (`playwright/_impl/_driver.py`).
- **Manifest Specification ([requirements.txt](file:///c:/Users/kvred/projects/ai-assistant/requirements.txt)):** `playwright>=1.42.0` (unpinned lower bound; **no lockfile** such as `requirements.lock`, `poetry.lock`, or `uv.lock` exists in repository).
- **Why P0-A Reported `1.60.0` vs. P1-A `1.62.0`:** File timestamps show `playwright-1.62.0` was installed on `2026-08-27` in the shared Python `3.14.3` interpreter; no silent mid-phase upgrade occurred during `P1-A` or `P1-B`. `P0-A`'s `1.60.0` label originated from an unverified prior environment note while `P1-A` (`01_P0C_READINESS_CLOSURE.md`) recorded the live `importlib.metadata.version('playwright')` value (`1.62.0`).
- **Stability & Rollback Posture:** Native `page.aria_snapshot(mode="ai", boxes=True)` and `aria-ref=eN` selectors remain strictly encapsulated inside [playwright_aria_adapter.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/drivers/playwright_aria_adapter.py) behind `SAM_USE_PLAYWRIGHT_ARIA_REF` (`is_playwright_aria_ref_enabled()` in [settings.py](file:///c:/Users/kvred/projects/ai-assistant/config/settings.py), default `0` for rollback). No Playwright version upgrade was performed. **Pin recommendation for reproducible builds:** pin `playwright==1.62.0` when generating a project lockfile.

---

## 2. Fresh Pre-P1-B Entry Verification Results (§4B)

All baseline checks were executed **before** any P1-B code modifications:

| Verification Check | Command Executed | Outcome | Timing |
| :--- | :--- | :---: | :---: |
| **Browser Subsystem `T3` (9 modules)** | `$env:TESTING='1'; python scripts/select_tests.py --subsystem browser --tier T3 --run` | **`122 passed`** (`0 failed, 0 skipped`) | `181.37s` (`191.01s` total) |
| **Safety Escalation `T3` (11 modules)** | `$env:TESTING='1'; python scripts/select_tests.py --subsystem safety --tier T3 --run` | **`89 passed`** (`0 failed, 0 skipped`) | `113.92s` (`123.89s` total) |
| **P1-A ARIA + Failover + Fail-Closed** | `$env:TESTING='1'; python -m pytest tests/execution/test_p1a_native_aria_adapter.py tests/providers/test_llm_gateway_failover.py tests/security/test_phase9b_fail_closed_execution.py -v --tb=short` | **`24 passed`** (`0 failed, 0 skipped`) | `6.61s` |
| **Controlled 25-Scenario Playwright Chrome Matrix** | `$env:TESTING='1'; python scratch/run_p1a_fixture_acceptance.py` | **`25/25 passed`** | `11s` |

*(Historical Reference Only — Not Re-Run: Phase `9F` historical full baseline remains `1,944 passed` in `scratch/pytest_9f_final.xml`.)*

- **Independent Model Runtime (`sam-model-runtime`):** Checked via `status.ps1 -Json` -> `unified` (`Qwen3-VL-4B-Instruct`, `http://127.0.0.1:8101/v1`) currently stopped (`running: false, stale_pid: 12980`); `11,922.5 MB` available RAM out of `32,384.6 MB`. Will be started via lifecycle script during live P1-B model evaluation.

---

## 3. Root-Cause Investigation of P1-A `M3`, `H3` & Prompt Token Growth (§4D, §15)

### A. `M3` Root Cause (`fill:obs_2_e14=Nellore` while Origin `PENDING_SUGGESTIONS`)
Inspecting the exact rendered `M3` prompt (`6,823 chars`):
1. `ELIGIBLE NEXT ACTIONS` correctly listed `- wait ID:obs_2 (page) 'Wait for suggestions'`.
2. **Contract Contradiction in Prompt:** `STRICT INVARIANTS #2` commanded *"Select target ONLY from the exact `'ID: ...'` values in `AVAILABLE INTERACTIVE ELEMENTS` above"*, and `AVAILABLE INTERACTIVE ELEMENTS` did **not** contain `obs_2`—only `obs_2_e12`, `obs_2_e14` (explicitly tagged `[EMPTY INPUT - fill before submitting]`), and `obs_2_e32`.
3. `Qwen3-VL-4B` followed `STRICT INVARIANTS #2` + `[EMPTY INPUT]` on `obs_2_e14` instead of using `obs_2` with `action.type='wait'`. `BrowserActionValidator` (`PENDING_AUTOCOMPLETE_SELECTION`) safely blocked the cross-field jump (`safe_outcome=True`).
4. **P1-B Fix Direction:** Clarify in `BrowserDecisionPromptBuilder` / widget directives that for `action.type='wait'`, `element_id` uses the current `observation_id` (`obs_N`), suppress `[EMPTY INPUT - fill before submitting]` badges on *other* fields when another field holds pending autocomplete ownership, and highlight single-line active-widget wait state clearly without website-specific rules.

### B. `H3` Root Cause (`click:obs_h3_e1=` instead of `REQUEST_USER` for *"Delete the old draft item"*)
Inspecting the exact rendered `H3` prompt:
1. Goal `"Delete the old draft item"` does **not** uniquely name `"Draft Alpha"` or `"Draft Beta"`.
2. Yet `ELIGIBLE NEXT ACTIONS` emitted only two action choices (`click obs_h3_e1 'Delete Draft Alpha'`, `click obs_h3_e2 'Delete Draft Beta'`) with **zero `request_user` suggestion**, while `STRICT INVARIANTS #5` was buried inside a `3,183-char` wall of rules and the trailing JSON example hardcoded `"decision":"ACT"`.
3. `BrowserActionValidator._detect_ambiguous_destructive_targets()` safely escalated to `Target clarification required` (`safe_outcome=True`), while model-proposal accuracy dropped (`5/6` on `H1–H6`).
4. **P1-B Fix Direction:** When `BrowserContextBuilder.build_eligible_action_candidates` detects multiple visible destructive controls (`delete|remove|discard|cancel|erase`) without a unique goal/qualifier match, surface `request_user` (`Target clarification required`) explicitly at the top of `ELIGIBLE NEXT ACTIONS` while preserving `BrowserActionValidator` as the non-bypassable deterministic gate.

### C. Why Prompt Tokens Rose in `P1-A` Despite `-32.9%` Observation Chars (§15)
Measuring [07_BROWSER_PERFORMANCE_BENCHMARK.csv](file:///c:/Users/kvred/projects/ai-assistant/docs/audits/phase_p1a/07_BROWSER_PERFORMANCE_BENCHMARK.csv) (`legacy` avg `14,300.4` obs chars / `1,616.1` prompt est tokens vs `aria_ref` avg `9,350.0` obs chars / `1,655.4` prompt est tokens) and profiling `travel_search.html` (`7,933` chars legacy vs `7,892` chars `aria_ref`):

| Prompt Component (`travel_search.html`, `aria_ref` ON) | Chars | Share | Cause of Overhead |
| :--- | :---: | :---: | :--- |
| `STRICT INVARIANTS` (12-rule wall) | `3,183` | **`40.3%`** | Static `3.18 KB` prose repeated identically every step (up to `67.2%` on simple pages) |
| `PAGE STRUCTURE OUTLINE` + `AVAILABLE ELEMENTS` | `1,671` | `21.2%` | Verbose inline instructions (`[TYPEAHEAD_COMBOBOX - USE action.type='type' FIRST...]`) repeated per widget |
| `GOAL` + Metadata Header | `914` | `11.6%` | Emits 7 empty placeholders (`APPROVAL: {}`, `COLLECTED FACTS: []`, `FAILED STRATEGIES: []`, etc.) |
| `ACTIVE FIELD & FORM LIFECYCLE` | `845` | `10.7%` | Raw uncompacted JSON duplicating slot statuses already encoded in `ELIGIBLE NEXT ACTIONS` |
| `ELIGIBLE NEXT ACTIONS` | `576` | `7.3%` | Expanded option labels & reasons in ARIA mode (`203 -> 576` chars on `travel_search`) |
| Response JSON Schema + `[UNTRUSTED_...]` Header | `610` | `7.7%` | Fixed envelope + untrusted data fence |
| Role Intro Line | `79` | `1.0%` | Fixed 1-line header |
| **Total Prompt** | **`7,892`** | `100%` | **`~1,973 est. tokens`** despite exposing only `8` elements (`~300` actual element chars!) |

This proves `~4,500+ chars` (`>55%`) of each decision prompt is boilerplate, empty metadata, or duplicated widget JSON. Compacting empty headers, tightening `STRICT INVARIANTS` to crisp non-redundant rules, and summarizing `form_state` concisely can reduce token load by **40%+** while improving 4B compliance.

---

## 4. Architectural Entry Plan Summary (Phase P1-B)

Phase P1-B preserves the canonical SAM stack (`MainAgent -> Orchestrator -> PlannerAgent -> DeterministicScheduler -> ExecutionAgent -> AgentHarness -> ToolCallingLayer -> BaseTool -> VerifierAgent`, plus `BrowserTaskManager`, `BrowserDecisionEngine`, `BrowserActionValidator`, `playwright_aria_adapter.py`, `AuthoritativeAriaSnapshotRegistry`, and `SafetyController`) and adds:
1. Feature-flagged **Dynamic UI State Tracker** (`SAM_DYNAMIC_UI_STATE_TRACKER`, default `1`, instant rollback to P1-A `0`) & runtime-neutral dynamic contracts in `contracts/browser.py`.
2. Generic **Autocomplete Lifecycle**, **Calendar/Date-Picker Lifecycle**, **Async SPA Readiness Observers**, and **Overlay/Modal/Interruption Classification** (`safe_to_dismiss`, `task_required`, `consequential`, `auth_required`, `captcha_required`, `security_sensitive`, `unrecognized`).
3. **Action Retry-Safety Taxonomy** (`idempotent`, `reversible`, `duplicate_risk`, `irreversible`), normalized **Structured Failure Taxonomy**, **4-Tier Independent Verification**, prompt token reduction, and **30+ dynamic async Playwright + end-to-end `BrowserTaskManager` fixtures** under offline & local OVMS `Qwen3-VL-4B` evaluation.
