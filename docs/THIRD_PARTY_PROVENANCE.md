# SAM — Third-Party Browser Reference Provenance Ledger

**Phase:** `16R-E1` (WP5 Licensing & Provenance Gate)  
**Scope:** Independent implementation and selective licensed adaptation governance for SAM browser automation (`capabilities/browser/`, `contracts/browser.py`, `docs/audits/browser_reference_study/`).

---

## 1. Inspected Upstream Repositories (Pinned References)

All architectural mechanisms evaluated in `docs/audits/browser_reference_study/` trace to the following pinned open-source references:

| Repository | URL | Pinned Tag / Commit | License | Adoption Policy in SAM |
| :--- | :--- | :--- | :--- | :--- |
| **Browser Use** | https://github.com/browser-use/browser-use | `0.12.6` / `b9e14693` | **MIT** | Selective independent implementation & MIT-compliant patterns (hierarchical DOM/AX state, `is_new` markers, bounded retries, actionability focus, dialog/popup awareness). |
| **Playwright MCP / Playwright** | https://github.com/microsoft/playwright-mcp | `0b105c56` (Playwright `dcbcc870`) | **Apache-2.0** | Direct runtime dependency (`playwright==1.60.0` Python) + Apache-2.0 architectural patterns (`aria_snapshot(mode="ai")`, generation-bound refs, frame-aware resolution, modal interception). |
| **Nanobrowser** | https://github.com/nanobrowser/nanobrowser | `v0.1.13` / `09ffdf47` | **Apache-2.0** | Design & Apache-2.0 structural patterns (tab ownership, bounded profile selection, element replacement detection, strict authorization boundaries). |
| **Stagehand** | https://github.com/browserbase/stagehand | `v2.2.0` / `stagehand-server-v3/v3.7.7` / `51350c75` | **MIT** | Design reference in E1 (`observe`/`act` typing hints, explicit target identity); `ActCache` / broad tree-diff caching deferred to Phase 16R-E2. |
| **Skyvern** | https://github.com/Skyvern-AI/skyvern | `8527dea8` | **AGPL-3.0** | **STRICTLY DESIGN-REFERENCE-ONLY.** Zero source code, translated expressions, prompts, or AST logic may be copied from Skyvern. |

---

## 2. Mechanism-Level Provenance & Implementation Status (Phase 16R-E1)

SAM implements the Phase `16R-E1` improvements directly on top of SAM's canonical architecture (`Orchestrator` -> `DeterministicScheduler` -> `AgentHarness` -> `ToolCallingLayer` -> `BaseTool` -> `BrowserTaskManager` / `GenericBrowserEngine` / `DOMAnalyzer`) with **no external agent frameworks installed**:

| SAM Component | Phase 16R-E1 Mechanism | Upstream Design / License Reference | Implementation Origin in SAM |
| :--- | :--- | :--- | :--- |
| `capabilities/browser/drivers/dom_analyzer.py` | Hybrid `page.aria_snapshot(mode="ai")` + live DOM metadata collection, nested iframe walking, open shadow DOM traversal, container context, runtime document/frame epochs, SHA-256 element fingerprints | Playwright `1.60.0` (`Apache-2.0`) `aria_snapshot`; Browser Use (`MIT`) multi-signal DOM serializer | Clean-room Python implementation tailored to SAM `BrowserObservation` & `SemanticElement` contracts (`playwright==1.60.0` public API only). |
| `capabilities/browser/context_builder.py` | Complete form widget typing (`native_select`, `typeahead_combobox`, `custom_listbox`, `date_input`, `custom_calendar`, `textbox`, `checkbox`, `radio`), option enumeration, `is_new` signaling, hierarchical outline, goal-aware candidate ranking | Playwright MCP (`Apache-2.0`) snapshot hierarchy; Browser Use (`MIT`) `is_new` & widget descriptors | Clean-room extension of SAM `BrowserContextBuilder` & `BrowserDecisionPromptBuilder`. |
| `capabilities/browser/generic_engine.py`, `tools.py` | Removal of `.first` silent fallbacks, live `revalidate_element()` with frame-chain `elementFromPoint` hit-testing, strict `AMBIGUOUS_TARGET` / `ELEMENT_OCCLUDED` errors, single-action `BrowserSelectTool` boundary | Playwright (`Apache-2.0`) actionability model; Browser Use (`MIT`) click hit-test verification | Clean-room Python & evaluated DOM hit-test helpers owned by SAM. |
| `contracts/browser.py`, `verification.py`, `task_manager.py` | Persistent `verification_debt` tracking, action-specific postconditions (`fill`, `select`, `check`, `focus`, `navigate`, `submit`), cumulative milestone `no_progress` budgets, recovery dispatch via `ToolCallingLayer`, `dialog`/`filechooser` handlers | Browser Use (`MIT`) bounded recovery & loop detection; Playwright (`Apache-2.0`) dialog/filechooser lifecycle | Clean-room Python implementation integrated with SAM `TaskStateStore` & `ApprovalManager`. |
| `capabilities/browser/drivers/deduplication.py`, `controller.py`, `navigation_lifecycle.py` | Removal of hardcoded `localhost:9222` probing, elimination of eager legacy `BrowserAutomationController.get()` init, fix of `session.register_page()` signature mismatch | SAM internal lifecycle stabilization (`GAP-12`) | Original SAM bug fixes. |

### 2B. Phase 16R-E2 Extensions & Clean-Room Provenance

All Phase `16R-E2` capabilities extend SAM's canonical components (`capabilities/browser/`, `contracts/browser.py`, `agents/main_agent.py`, `orchestration/`, `persistence/task_state_store.py`) without installing upstream frameworks or copying AGPL source:

| SAM Component | Phase 16R-E2 Mechanism | Upstream Design / License Reference | Implementation Origin in SAM |
| :--- | :--- | :--- | :--- |
| `capabilities/browser/context_builder.py` | Per-tab incremental `DIFF` vs `FULL` snapshot modes with automatic `FULL` fallback on navigation/frame/recovery; `[ELIDED_UNCHANGED_SUMMARY]` + two-stage duplicate history collapsing; provider token budget compaction reserving mandatory constraints/receipts/debt | **Playwright MCP** (`Apache-2.0`, `0b105c56`) snapshot diffs; **Nanobrowser** (`Apache-2.0`, `v0.1.13`) two-stage history elision | Clean-room Python implementation in `BrowserContextBuilder` & `BrowserDecisionPromptBuilder` (zero copied TS code). |
| `capabilities/browser/context_builder.py`, `validator.py`, `drivers/dom_analyzer.py` | Semantic form-state model (`SATISFIED`/`UNSATISFIED`/`UNRESOLVED` per slot), clickable React non-input trigger classification (`clickable_trigger`), premature-submit blocker (`PREREQUISITES_UNSATISFIED`), already-open trigger suppression (`TRIGGER_ALREADY_OPEN`), field-purpose mismatch guard (`FIELD_PURPOSE_MISMATCH`), `typeahead_combobox` option prerequisite (`OPTION_SELECTION_REQUIRED`), `results`-page suppression | **Skyvern** (`AGPL-3.0`, `8527dea8`) form-state concepts (**design-reference-only**) | Clean-room Python implementation written independently from first principles (`Skyvern` code never inspected for verbatim reuse or translated). |
| `capabilities/browser/task_manager.py` | Heading-aware structured DOM section & table extraction (`_extract_grounded_page_evidence`), compact `url_id` -> exact observed URL deterministic hydration (`_build_url_id_map`, `_hydrate_url_ids`), cumulative budget/work carry-over across canonical retries (`find_latest_browser_task`), bounded `DELIVER_NOW` partial read-only synthesis (`_deliver_partial_or_terminal`), `dict`-checkpoint off-domain recovery, pre-action revalidation debt exclusion | **Stagehand** (`MIT`, `51350c75`) URL-ID indirection & structured extraction; **Browser Use** (`MIT`, `b9e14693`) cumulative progress/loop checks & bounded partial result delivery | Clean-room Python extensions inside `BrowserTaskManager` persisted via `TaskStateStore`. |
| `capabilities/browser/decision_engine.py` | `_context_signature` duplicate-inference blocklist with one-shot cloud escalation gate (`use_local_first`, privacy-gated), structured unable/mismatch output filtering, two-pass deterministic slot matching | **Browser Use** (`MIT`, `b9e14693`) & SAM original routing hygiene | Original SAM Python implementation inside `LLMDecisionProvider` / `DeterministicDecisionProvider`. |
| `capabilities/browser/visual_fallback.py`, `drivers/dom_overlay.py` | Privacy-gated coordinate validation & numbered candidate bounding-box annotation (`annotate_screenshot_with_boxes`), out-of-DOM CDP `Overlay.highlightRect` / `hideHighlight` grounding | **Browser Use** (`MIT`, `b9e14693`) numbered visual grounding & **Playwright** (`Apache-2.0`) CDP overlay | Clean-room Python helper using Pillow & Playwright CDP session calls. |

### 2C. Phase 16R-E2R Extensions & Clean-Room Provenance

All Phase `16R-E2R` dynamic-widget lifecycle and per-decision context mechanisms were written in clean-room Python/JS inside SAM's existing contracts and canonical browser runtime (`contracts/browser.py`, `capabilities/browser/`), without adding external dependencies or copying AGPL source:

| SAM Component | Phase 16R-E2R Mechanism | Upstream Design / License Reference | Implementation Origin in SAM |
| :--- | :--- | :--- | :--- |
| `contracts/browser.py`, `context_builder.py` | `FieldLifecycleState` state machine (`DISCOVERED` -> `ACTIVATED` -> `TEXT_ENTERED_UNCOMMITTED` -> `PENDING_SUGGESTIONS` / `OPTIONS_AVAILABLE` -> `SELECTED_AWAITING_VERIFICATION` -> `VERIFIED_COMMITTED` / `INVALIDATED`), persisted `field_states` & `active_field_slot` in `BrowserTaskContext` | **Skyvern** (`AGPL-3.0`, `8527dea8`) form lifecycle concepts (**design-reference-only**); **Browser Use** (`MIT`, `b9e14693`) action-state tracking | Clean-room Python enum, serialization, and state-transition engine authored from first principles. |
| `capabilities/browser/drivers/dom_analyzer.py` | `aria-controls` / `aria-owns` / `list` / expanded-trigger portal option ownership association (`_associate_portal_option_owners`, word-boundary disambiguation, `[role="listbox"]` descendant option discovery) | **Playwright MCP** (`Apache-2.0`, `0b105c56`) ARIA hierarchy & listbox focus patterns | Original SAM Python/BS4 & Playwright `evaluate` metadata extractor. |
| `capabilities/browser/context_builder.py`, `validator.py`, `decision_engine.py`, `verification.py`, `task_manager.py` | `PENDING_AUTOCOMPLETE_SELECTION` guard, `[PREMATURE_SUBMIT_OMITTED]` + `PRIORITY DIRECTIVE` prompt shaping, self-contained stateless `Base context:` anchor on `DIFF` / `periodic_full_refresh` (`diff_streak >= 3`), `OBSERVE_REUSED` fresh post-action observation reuse, bounded `_wait_after_action()` suggestion polling & `WAIT` vs no-progress separation, `update_constraints()` upstream-change invalidation (`origin` -> `destination`/`date`), ambiguous option tie `REQUEST_USER` clarification | **Playwright MCP** (`Apache-2.0`, `0b105c56`) post-action snapshot reuse; **Nanobrowser** (`Apache-2.0`, `v0.1.13`) bounded summary anchoring; **Browser Use** (`MIT`, `b9e14693`) option selection waiting | Clean-room Python integration inside `BrowserTaskManager`, `BrowserActionValidator`, `BrowserDecisionPromptBuilder`, `DeterministicDecisionProvider`, and `BrowserVerifier`. |

### 2D. Phase 16R-E2R2 Extensions & Clean-Room Provenance

All Phase `16R-E2R2` semantic action eligibility, pending-field ownership, entity grounding, and context-integrity mechanisms were implemented in clean-room Python/JS inside SAM's canonical browser layer (`capabilities/browser/`, `providers/stt/openvino_whisper.py`) without adding external dependencies or copying AGPL source:

| SAM Component | Phase 16R-E2R2 Mechanism | Upstream Design / License Reference | Implementation Origin in SAM |
| :--- | :--- | :--- | :--- |
| `capabilities/browser/context_builder.py`, `validator.py` | `build_eligible_action_candidates()` goal-aware action candidate ranking; `values_semantically_equivalent()` city alias mapping (`Bengaluru` <-> `Bangalore`); `is_non_form_prose_or_faq()` + `is_chrome_utility_control()` exclusion; expanded `_PENDING_OWNED` lock (`Rule 9e` + `Rule 9f` ordering, `OPTION_OWNERSHIP_MISMATCH`, `OPTION_VALUE_MISMATCH`, `CRITERIA_MISMATCH` on alternate/keyboard submits); obs-revision binding (`DOM_CHANGED_STALE_ELEMENT`) on `EXTRACT`/`SCROLL`/`PRESS`; compact JSON & `_sanitize_target_ref` context compaction | **Playwright MCP** (`Apache-2.0`, `0b105c56`) observation-bound ref hygiene & candidate framing; **Browser Use** (`MIT`, `b9e14693`) element pruning & pending-state gating; **Skyvern** (`AGPL-3.0`, `8527dea8`) semantic field-slot concepts (**design-reference-only**) | Original SAM Python helpers inside `BrowserContextBuilder`, `BrowserDecisionPromptBuilder`, and `BrowserActionValidator`. |
| `capabilities/browser/url_normalizer.py`, `discovery.py`, `verification.py`, `decision_engine.py`, `recovery.py` | `entity_qualifiers` preservation across Wikipedia/SERP discovery; disambiguation & partner-registration completion rejection (`verify_milestone("INTERACT")`, `_evaluate_goal_completion_criteria`); `#spch`/overlay `PRESS_KEY(Escape)` recovery without misclassifying non-modal occlusion as `DISMISS_DIALOG`; direct target-article `EXTRACT` deterministic continuation | **Stagehand** (`MIT`, `51350c75`) grounded extraction contracts; **Browser Use** (`MIT`, `b9e14693`) obstacle overlay dismissal & URL discovery fallbacks | Clean-room Python implementation tailored to SAM `BrowserVerifier`, `PlatformDiscoveryService`, `BrowserRecoveryManager`, and `DeterministicDecisionProvider`. |
| `capabilities/browser/drivers/dom_analyzer.py`, `task_manager.py`, `tools.py`, `providers/stt/openvino_whisper.py` | ARIA-less suggestion container (`suggest`/`autocomplete`/`dropdown`) parent-closest option discovery, bounded suggestion polling, `[BROWSER_DECISION_DIAG]` structured logging, page-level `PRESS_KEY` handling when `target == obs_id`, and Windows read-only NPU cache cleanup (`stat.S_IWRITE` + `shutil.rmtree` `onerror`) | **Playwright** (`Apache-2.0`, `playwright==1.60.0`) public DOM/keyboard APIs & original SAM bug fixes | Clean-room Python/JS inside `DOMAnalyzer`, `BrowserTaskManager`, `BrowserTypeTool`, and `OpenVINOWhisperSTT`. |

*Note:* If any standalone MIT or Apache-2.0 helper code were verbatim-adapted in future commits, its full upstream copyright notice, license identifier, exact commit SHA, and modification note must be added here and preserved in file headers before committing code. In `16R-E1`–`16R-E2R2`, all code paths are original SAM Python/JS implementations using only the installed `playwright==1.60.0` public API.

---

## 3. Explicitly Excluded Upstream Mechanisms

To preserve SAM's safety invariants (`AGENTS.md` §3) and Phase `16R-E1` security boundaries:

1. **No AGPL-3.0 (`Skyvern`) Code Copy or Translation:** Form-intelligence distinctions and result verification concepts are implemented solely from first principles in Python.
2. **No Unrestricted Script/REPL Execution:** Excluded arbitrary model-generated JavaScript evaluation and Python REPL interpreters (`Browser Use` / `Stagehand` dev modes).
3. **No Competing Agent Loops or Schedulers:** Excluded standalone Browser Use / Nanobrowser / Stagehand agent loops; every browser mutation remains bound to `ToolCallingLayer`, `ApprovalManager`, `DeterministicScheduler`, and `BrowserTaskContext`.
4. **No Actionability Bypass (`force=True`) or Dialog Auto-Accept Bypass:** Excluded forced clicks on occluded elements and excluded blind `dialog.accept()` on unknown `confirm`/`prompt` or unauthorized `filechooser` uploads.
5. **No Anti-Bot / CAPTCHA Circumvention:** Excluded any stealth/CAPTCHA-bypass patterns; human verification challenges transition cleanly to `WAITING_FOR_USER` via `PendingInteractionManager`.
6. **No Personal Chrome Data Copying:** Excluded cookie/SQLite profile cloning from personal Chrome directories.
