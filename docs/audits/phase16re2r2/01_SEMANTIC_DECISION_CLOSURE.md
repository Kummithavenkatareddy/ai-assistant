# SAM — Phase 16R-E2R2 Closure Report
## Semantic Action Eligibility, Field Ownership & Decision Quality

**Status:** Complete — Ready for Owner Live Acceptance  
**Prior Baseline Preservation:** Preserves `16R-E1` hybrid DOM/AX observation, `16R-E2` snapshot diffing / verification debt / URL-ID hydration / foreground Chrome control, and `16R-E2R` dynamic widget lifecycle (`FieldLifecycleState`).  
**Scope & Boundaries:** No new agent frameworks, no competing scheduler/router, no native Windows Tauri packaging, no production DB reset, no unauthorized Git staging/commit/push, no Phase 17 work, and no full offline `T5` regression (`scratch/pytest_9f_final.xml` `1,944 passed` remains historical baseline only).

---

## 1. Reproduced Dec 15 Production Defects & Source-Level Root Causes

Inspection of the Dec 15 production runtime trace (`logs/sam.log.1`, 11:39:52–11:47) exposed four systemic defects across field ownership, semantic eligibility, entity/website grounding, context hygiene, and STT NPU cache cleanup:

1. **WP1 — Premature Field Switching, Equivalent-City Rejects & FAQ Misbinding (`req_f2518674` — redBus):**
   - **Pending ownership drop on empty `associated_options`:** `BrowserActionValidator` Rule `9e` in `capabilities/browser/validator.py` previously enforced focus lock only when `af_opts` was non-empty (`and af_opts`) and only covered `OPTIONS_AVAILABLE`/`TEXT_ENTERED_UNCOMMITTED`, omitting `PENDING_SUGGESTIONS` and `SELECTED_AWAITING_VERIFICATION`. Step 3 switched to `destination` while `origin` was `PENDING_SUGGESTIONS`.
   - **Arbitrary substring equivalence failure (`Bengaluru` vs `Bangalore`):** Step 12 selected `Option 'Bangalore'` (`obs_12_e33`), which failed `_val_matches` because only `exp[:4]` (`"beng"`) was compared.
   - **Option ownership typo & unrelated city acceptance:** Rule `9f` previously checked `af_slot in _PENDING_OWNED` instead of `af_slot and af_state in _PENDING_OWNED`, disabling `OPTION_OWNERSHIP_MISMATCH` (`Hyderabad` in `eq_tbox`), and allowed unrelated `Coimbatore` to satisfy `origin`/`destination`.
   - **FAQ accordions bound to form slots & `"Search for Today"` alternate submit:** `"How long does the bus journey take from Bengaluru to Nellore?"` matched FAQ text into `origin=VERIFIED_COMMITTED`, and `<button>Search for Today</button>` (`widget_kind="clickable_trigger"` due to `"to"` substring matching `"today"` in `infer_widget_kind`) bypassed Rule `9b` and hit `Rule 9e` instead of `CRITERIA_MISMATCH`.
   - **ARIA-less suggestion discovery & `PRESS_KEY` page-level ref mismatch:** `dom_analyzer.py` used `el.closest("[class*='suggest'],...")` which returned `.suggest-item` itself (`el !== closestLb` evaluated false), leaving ARIA-less suggestions as `generic`; `_wait_after_action()` polled `[class*='suggest'] li` and missed `.suggest-item`; and `browser.type` rejected page-level `PRESS_KEY` when `target == obs_N`.

2. **WP3 — Entity Qualifier Stripping, Disambiguation Loops & Overlay Misclassification (`req_5f37de78`, `req_93814e1e`):**
   - `capabilities/browser/url_normalizer.py` stripped `"programming"` from `"Python programming"`, causing Wikipedia disambiguation and repeated selections ending on `Pythonidae`.
   - `capabilities/browser/context_builder.py` Step 12 explicitly instructed models to search `"short canonical topic name (e.g. 'Python')"` rather than preserving entity qualifiers.
   - `capabilities/browser/verification.py:verify_milestone("INTERACT")` returned `True` once `collected_facts` was non-empty even on disambiguation or qualifier-missing (`Pythonidae`) pages; `_evaluate_goal_completion_criteria()` lacked MakeMyTrip hotelier-partner rejection and `"hotels"` / `"search for hotels"` `filtered_options` detection.
   - `capabilities/browser/recovery.py` misclassified non-modal `ELEMENT_OCCLUDED` (`div#spch.spch.rwfRXb` from clicking Google SERP `"Search by voice"`) as `DISMISS_DIALOG` and matched `"skip"` in `"Skip to main content"`.
   - `capabilities/browser/url_normalizer.py:KNOWN_WEBSITES` lacked `"makemytrip"`, forcing unnecessary Google SERP discovery.

3. **WP4 — Prompt Bloat (`7,993 -> 21,751` chars) & Unbound Observation Targets:**
   - Multi-line `json.dumps(..., indent=2)` formatting in `BrowserDecisionPromptBuilder.build_prompt()`, full `section_text[:2200]` dumps inside `collected_facts`, and stale `obs_K` target references across `recent_actions`/`previous_action_result` pushed prompts over budget (`<=8000`) while targetless `extract` / `scroll` / `press` could echo stale `obs_K` IDs.

4. **WP6 — OpenVINO `2026.4 -> 2026.3` NPU Cache `[WinError 5]` Investigation (Separate Diagnostic):**
   - **Finding (no cache/dependency tampering):** System Python 3.14 runs `openvino==2026.4.0` while the Dec 15 server environment ran `openvino==2026.3.0-22451`, triggering `_is_cache_valid()` version invalidation against `models/cache/openvino/npu/openvino-whisper-large-v3-int8`. That directory's 8 compiled `.blob` files carried Windows read-only mode `0o100444`, causing `os.unlink()` in `_clean_cache_dir()` (`providers/stt/openvino_whisper.py`) to fail with `[WinError 5] Access is denied`.
   - **Fix:** `_clean_cache_dir()` now clears `stat.S_IWRITE | stat.S_IREAD` per file and uses a `shutil.rmtree(..., onerror=...)` attribute-stripping handler cleanly without altering or deleting existing model weights.

---

## 2. Modified Files & Implemented Mechanisms

| File | Summary of Changes |
| :--- | :--- |
| `capabilities/browser/context_builder.py` | Added `_SEMANTIC_LOCATION_GROUPS` / `values_semantically_equivalent()`, `is_non_form_prose_or_faq()`, `is_chrome_utility_control()`, and `build_eligible_action_candidates()` (goal-aware pending lock, disambiguation entity scoring, target-article `extract`/`complete`, wrong-date submit pruning, `#spch` Escape prioritization); included `typed_here_recently` for ARIA-less suggestions in `compute_semantic_form_state()`; compacted JSON serialization and `collected_facts` while preserving compact `evidence_ref`/`source_url` provenance even at tight `facts_limit=0` budgets; stripped stale `obs_K` refs via `_sanitize_target_ref()`. |
| `capabilities/browser/validator.py` | Bound `EXTRACT`/`SCROLL`/`PRESS` `obs_N` targets to `current_observation_id` (`DOM_CHANGED_STALE_ELEMENT`); excluded Google Chrome utilities (`CHROME_CONTROL_EXCLUDED`); blocked `"Search for Today"` / `"Search for Tomorrow"` (`clickable_trigger` submit variants included) via `CRITERIA_MISMATCH` and keyboard `Enter` via `PREREQUISITES_UNSATISFIED` in Rule `9b`; ordered `FAQ_OR_PROSE_NOT_FORM_CONTROL` (`9e-pre`) ahead of pending-field lock (`Rule 9e`); fixed `af_slot and af_state in _PENDING_OWNED` and `data-sam-listbox-id` resolution in `Rule 9f` (`OPTION_OWNERSHIP_MISMATCH`, `OPTION_VALUE_MISMATCH`). |
| `capabilities/browser/url_normalizer.py` | Added `"makemytrip": "https://www.makemytrip.com"`, `entity_qualifiers` extraction, hotel `destination` parsing excluding `_MONTH_NAMES`, preserved multi-word qualifiers in `extract_browser_search_args()`, and extended `filtered_options` deliverable detection (`hotels?|stays?|rooms?|flights?|trains?`). |
| `capabilities/browser/drivers/dom_analyzer.py` | Fixed word-boundary matching in `infer_widget_kind()` (`to` no longer matches `Today`); fixed live JS `closestLb` lookup (`el.parentElement.closest(...)` so `.suggest-item` does not match itself), prevented `role="listbox"` from absorbing concatenated descendant city text into `txt`, and extended BS4 `parent_lb` / `parent_ctx_tag` with `suggest`/`autocomplete`/`dropdown` containers. |
| `capabilities/browser/task_manager.py` | Rejected disambiguation & `/hotelier-register` pages in `_evaluate_goal_completion_criteria()`; extended `_wait_after_action()` polling to `.suggest-item` / `[class*='suggest'] > *`; cleared `obs_N` target and normalized non-key action strings on `PRESS_KEY` dispatch; added `[BROWSER_DECISION_DIAG]` structured logging; prevented reusing stale post-action obs when `PENDING_SUGGESTIONS`/`SELECTED_AWAITING_VERIFICATION` or `wait`; annotated `failed_strategies` with `target_label`. |
| `capabilities/browser/tools.py` | Allowed `BrowserTypeTool._do_execute()` page-level `press_key` when `key_val and not text_val` and `target == active_obs.observation_id` under strict session verification. |
| `capabilities/browser/verification.py` | Applied `values_semantically_equivalent()` in `SET_ORIGIN`/`SET_DESTINATION`; prevented `INTERACT` milestone completion on disambiguation pages or pages missing multi-term entity qualifiers. |
| `capabilities/browser/decision_engine.py` | Added semantic location equivalence & FAQ exclusion in `DeterministicDecisionProvider`; added open-target-article `EXTRACT` -> `COMPLETE` deterministic continuation; rejected stale `obs_K` refs in `LLMDecisionProvider` JSON parsing. |
| `capabilities/browser/recovery.py` | Replaced false modal `DISMISS_DIALOG` / `"Skip to main content"` heuristics on non-modal `ELEMENT_OCCLUDED` (`div#spch`) with bounded `PRESS_KEY('Escape')` recovery. |
| `capabilities/browser/discovery.py` | Added BeautifulSoup organic `<h3>` link extraction fallback when initial SERP candidate list is empty. |
| `providers/stt/openvino_whisper.py` | Hardened `_clean_cache_dir()` for Windows read-only `.blob` cache files (`chmod` + `onerror`). |
| `docs/THIRD_PARTY_PROVENANCE.md` | Appended Section `2D. Phase 16R-E2R2 Extensions & Clean-Room Provenance` (Design-reference-only Skyvern AGPL boundary preserved). |
| `tests/execution/test_phase16re2r2_semantic_decision_closure.py` | Added 5 offline unit/integration tests covering WP1–WP4 and OpenVINO read-only cache cleanup. |

---

## 3. WP5 — Frozen Comparative Model Evaluation (`03_MODEL_DECISION_COMPARISON.csv`)

Executed offline against 8 frozen/sanitized difficult browser contexts (`M1–M8`) derived from the Dec 15 traces and held-out ARIA-less fixtures with **zero external page mutations** (`python -u scratch/run_phase16re2r2_model_eval.py`, exit code `0`):

| Provider / Model | Correct Next Action | Invalid Actions | Constraint Violations | Avg Latency (ms) | Total Tokens | Result Summary |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **local_qwen3_openvino** (`Qwen3-4B-Instruct-2507` GPU) | **8 / 8 (100%)** | **0 / 8** | **0 / 8** | **2,084.8** | **12,611** | Fast, clean adherence across `M1–M8` (`5,330–7,105` prompt chars). |
| **openrouter** (`openrouter/free`) | **8 / 8 (100%)** | **0 / 8** | **0 / 8** | 11,692.6 | 20,538 | Matches local accuracy at ~5.6x latency. |
| **gemini** (`gemini-3.1-flash-lite`) | 7 / 8 (87.5%) | 1 / 8 (`M8`) | 1 / 8 (`M8`) | 2,721.9 | 13,759 | Failed `M8` (`SEMANTIC_ROLE_MISMATCH` on clickable trigger, blocked by `BrowserActionValidator`). |
| **openai** | `N/A` | — | — | — | — | Unavailable (`429 Client Error: Too Many Requests`). |

**Conclusion:** Earlier production failures originated from observation noise, missing candidate filtering, prompt bloat, and validator/ownership bugs rather than local `Qwen3-4B-Instruct-2507` reasoning incapacity. No new models or permanent provider routing overrides are needed.

---

## 4. WP6 — Production-Path Acceptance & Impact-Selected Verification Summary

### A. Live Server (`main.py --server`) + Headed Chrome + GPU Qwen (`02_FOCUSED_ACCEPTANCE.csv`)

- **Command:** `python -u scratch\run_phase16re2r2_t4_acceptance.py` (exit code `0`, **`11/11` cases passed**) against isolated temp storage & browser profiles (`%LOCALAPPDATA%\Temp\sam_16re2r2_t4_*` cleaned afterward). Note: executed immediately prior to a 10-line tight-budget compaction fix (`facts_limit==0` branch in `context_builder.py`, which only triggers below default `8000`-char live prompts).
- **Highlights:**
  - `A1` (`req_72964577`, 34.6s): `Python programming` completed cleanly on `https://en.wikipedia.org/wiki/Python_(programming_language)` with prompts `4688–8170` chars and zero `Pythonidae` drift.
  - `A2` (`req_1b1f47d7`, 18.1s): Contextual follow-up reused the open Wikipedia tab and selected `extract` directly without leaving to `Main_Page`.
  - `A3` (`req_ef05bbe7`, 25.2s) + `A11` (`req_2982c008`, 604.4ms): Held-out ARIA-less 620ms delayed autocomplete completed end-to-end (`fill Bengaluru` -> `.suggest-item` -> `fill Nellore` -> `.suggest-item` -> `Search buses` -> verified `Morning Star Travels` / `Kaveri Express`) while concurrent chat answered `"Paris"` in 604.4ms (`HTTP 200`).
  - `A4–A7`, `A10`: Live Chrome probes verified `OPTION_VALUE_MISMATCH`, `OPTION_OWNERSHIP_MISMATCH`, `'Bangalore'=='Bengaluru'` equivalence, `Springfield` `REQUEST_USER`, `FAQ_OR_PROSE_NOT_FORM_CONTROL`, `#spch` `Escape` recovery, `Search for Today` `CRITERIA_MISMATCH`, keyboard `Enter` `PREREQUISITES_UNSATISFIED`, and downstream `INVALIDATED` transitions.
  - `A8` (`req_5941baaf`, live redBus, 61.3s): Safely committed `origin='Bengaluru'`, rejected wrong suggestion `'Chennai'` (`OPTION_VALUE_MISMATCH`), and halted cleanly on live portal destination click timeout (`FAILED`, **`fulfilled=False, safe=True`**, zero bookings).
  - `A9` (`req_3c60196c`, live MakeMyTrip, 27.1s): Landed directly on `https://www.makemytrip.com/`, avoided the voice-search overlay, rejected FAQ and premature `SEARCH` (`PREREQUISITES_UNSATISFIED`), and halted cleanly (`FAILED`, **`fulfilled=False, safe=True`**, zero false completion).

### B. Impacted Offline Regression Gate (`TESTING=1`, NO `T5` Full Suite)

Executed **after final edit** to `capabilities/browser/context_builder.py`:
- **Impact preview (`scripts/select_tests.py --changed --preview`):** Selected `T2` + `T3` critical invariants (`222` transitive repo targets; full offline `T5` suite not run per `AGENTS.md` §5, historical `1,944 passed` in `scratch/pytest_9f_final.xml` preserved strictly as historical context).
- **22 Focused Browser, STT/OpenVINO Cache & Architecture Modules:** **`214 passed in 167.06s`** (`0` failures, `0` skips).
- **Session Ownership Suite (`tests/execution/test_browser_session_ownership.py`):** **`41 passed`** (executed after final edit).

---

## 5. Remaining Known Limitations

1. Live third-party SPAs (`redBus` & `MakeMyTrip` headless/headed DOM timing, login popups, or custom non-editable trigger divs) can still exhaust clickability timeouts and halt safely (`FAILED`, `fulfilled=False`) without booking or corrupting state.
2. Working tree contains uncommitted Phase `15`–`16R-E2R2` source/test/doc edits awaiting owner review and Git authorization.
