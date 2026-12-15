# SAM Browser Automation — Prioritized Integration Plan (Architecture-Preserving)

**Date:** 2026-12-13  
**Status:** Proposed Plan — Stopped for Owner Review Before Any Code Implementation (`WP3`, `WP4`, `WP5`)  
**Target Scope:** Python Backend (`capabilities/browser/`, `contracts/browser.py`, `bootstrap/`) + React Web Frontend (`frontend/src/`). Native Tauri packaging and full `T5` regression remain deferred.

---

## 1. Architectural Preservation & Non-Negotiable Invariants (`WP4` & `WP5`)

This plan adopts high-leverage mechanisms from the five inspected repositories strictly inside SAM's existing canonical pipeline:

```text
UnifiedInputPipeline
  -> MainAgent
  -> Orchestrator
  -> PlannerAgent / PlanValidator (rolling-horizon browser.perform_web_task)
  -> TaskStateStore -> DeterministicScheduler -> ExecutionAgent -> AgentHarness
  -> ToolCallingLayer -> BaseTool._do_execute -> BrowserTaskManager / BrowserVerifier
  -> VerifierAgent -> OutcomeEvaluator
```

Explicit guardrails retained without exception:
1. **No Competing Agent, Router, or Scheduler:** Zero Playwright-MCP server sub-agents, zero Browser Use REPL loops (`python` tool), and zero dual Planner/Navigator LLM loops (`nanobrowser v0.1.13` style). All browser actions execute inside `BrowserTaskManager` dispatched step-by-step through `ToolCallingLayer` and `PermissionManager`/`ApprovalManager`.
2. **No Anti-Bot / CAPTCHA Circumvention:** No stealth fingerprint spoofing, Cloudflare/CAPTCHA solver integrations, or access-control bypasses. Human verification pauses cleanly via `WAITING_FOR_USER` + `PendingInteractionManager` + React `BrowserInteractionCard`.
3. **Strict License & Provenance Discipline (`WP5`):**
   - **`Skyvern` (`AGPL-3.0`)**: Strictly **design-reference-only**. Zero code copied or adapted. Any SAM improvement inspired by Skyvern concepts (such as distinguishing custom JS typeahead comboboxes from static `<select>` listboxes or transient `observation_digest` provenance) will be written cleanly from scratch as an independent SAM implementation.
   - **`Browser Use` (`MIT`, Copyright 2024 Gregor Zunic) & `Stagehand` (`MIT`, Copyright 2024 Browserbase Inc.)**: If any utility logic (such as PaintOrder bounding-box filtering or schema URL-to-ID transformation) is adapted rather than cleanly re-implemented, preserve the verbatim MIT copyright & permission header in the target module and register provenance in `docs/THIRD_PARTY_PROVENANCE.md` (for future academic publication tracking).
   - **`Playwright MCP` / `Playwright` (`Apache-2.0`, Microsoft) & `Nanobrowser` (`Apache-2.0`)**: Direct runtime use of SAM's already-installed `playwright==1.60.0` (`aria_snapshot`) requires no code adaptation; if any tree-diff or actionability helper is adapted from Apache-2.0 sources, preserve Apache-2.0 copyright/modification notices per Section 4 of Apache-2.0 and record exact commit provenance.
   - **No New Dependencies or Models:** All proposed work uses `playwright==1.60.0`, `pydantic==2.13.4`, `beautifulsoup4==4.15.0`, `pillow==12.3.0`, Qwen3-4B GPU, and existing gateway providers already in SAM.

---

## 2. Prioritized Staged Implementation Roadmap

Prioritization targets **confirmed Phase 15–16R-D production failures** first (`P0`), followed by model efficiency / grounding accuracy (`P1`), durability / scale improvements (`P2`), and safe legacy removal (`P3`).

### Tier P0 — Fix Confirmed Production Failures & Silent Correctness Bugs (Highest ROI)

1. **`P0-1`: Custom JS Combobox & Typeahead Support (Fixes Dec 13 `WP7_S3` live `redbus.in` failure — `GAP-02`)**
   - **SAM Targets:** `capabilities/browser/context_builder.py` (`build`, `BrowserDecisionPromptBuilder.build_prompt`), `capabilities/browser/drivers/dom_analyzer.py` (`observe_live_page`), `capabilities/browser/generic_engine.py` (`_select_impl`), `capabilities/browser/tools.py` (`BrowserSelectTool`), `capabilities/browser/validator.py`.
   - **Change:**
     - Include `tag`, `input_type`, `aria_haspopup`, `aria_expanded`, and `aria_controls` inside `BrowserContextBuilder.build()` candidate dicts (fixing the silent bug where lines `467` and `472` read missing `tag`/`input_type` keys).
     - Classify controls as `native_select` (`<select>`), `date_input`, or `typeahead_combobox` (`role="combobox"`, `aria-haspopup`, or `input` paired with dynamic `listbox`). Prompt Qwen3-4B accurately: only `<select>` requires `select`, whereas typeahead widgets accept `type`/`fill` (or `click` -> type -> observe open listbox/suggestion -> `click` option, inspired by Browser Use `ax.py` and Skyvern `dom_inspection.py` design).
     - Upgrade `GenericBrowserEngine._select_impl()` so custom comboboxes optionally click trigger, type filter query sequentially (`press_sequentially` / `fill`), wait cleanly (bounded selector wait rather than bare `0.15s` sleep) for dynamically rendered `[role="option"]` / `li` items inside the active frame, and click the matched option; fail clearly with `OPTIONS_NOT_RENDERED` when no dropdown appears so Qwen re-observes instead of burning 180s.
   - **Acceptance Gate:** Deterministic React/JS typeahead autocomplete + calendar fixture AND live `redbus.in` Bangalore -> Nellore `2027-01-01` (`WP7_S3`) real-browser T4 probe.

2. **`P0-2`: Verification Integrity, Actionability Hit-Test & Strict Disambiguation (`GAP-04`, `GAP-05`, `GAP-06`, `GAP-11`)**
   - **SAM Targets:** `capabilities/browser/generic_engine.py` (`click`, `type`, `select`, add `revalidate_element`), `capabilities/browser/drivers/dom_analyzer.py` (`revalidate_element_on_live_page`), `capabilities/browser/verification.py` (`verify_action_outcome`), `capabilities/browser/task_manager.py` (`execute_task_loop`, `recovery_manager` handling).
   - **Change:**
     - Implement `GenericBrowserEngine.revalidate_element()` so `tools.py:1122` actively validates live document identity (`expected_doc_id` passed from `click`/`type`/`select`), element existence, and **occlusion via frame-chain `elementFromPoint`** (`Nanobrowser actionability.ts` design).
     - Remove bare `except Exception: loc.first.click()` fallback on multi-element locator collisions; carry same-frame `(role, name)` ordinal `nth` and enclosing `row`/`listitem`/`article` context (`SemanticElement.parent_context`, currently unused in `contracts/browser.py:101`) to target deterministically or return `AMBIGUOUS_TARGET` for re-observation.
     - Tighten `BrowserVerifier.verify_action_outcome()` so: missing post-action input fails verification; `select`/`check` verifies selected/checked value; `click`/`submit` distinguishes confirmed DOM/URL/network transition vs no-effect (`ActionResult` effect signals) and introduces explicit **Verification Debt** blocking `COMPLETE` until observed (`Nanobrowser completion.ts` design).
     - Execute `RecoveryDecision.action` from `BrowserRecoveryManager` (`DISMISS_DIALOG`, `NAVIGATE_TO_CHECKPOINT`) through `BrowserActionValidator` + `ToolCallingLayer` instead of dropping it in `task_manager.py:2712-2724`, and make `no_progress_count` cumulative per unresolved milestone/repeated state signature.
   - **Acceptance Gate:** `test_phase16rd_browser_context_and_recovery.py`, new targeted occlusion/overlay + duplicate-button + zero-effect-click debt tests (`T2`).

3. **`P0-3`: Native Modal/Dialog Interruption & Legacy Initialization Decoupling (`GAP-12`, `GAP-13`)**
   - **SAM Targets:** `capabilities/browser/tools.py` (`lines 101, 339, 758`), `capabilities/browser/navigation_lifecycle.py:106`, `capabilities/browser/drivers/deduplication.py`, `capabilities/browser/drivers/controller.py`.
   - **Change:**
     - Remove eager `BrowserAutomationController.get()` instantiation in `BrowserOpenTool`, `BrowserSearchTool`, and `BrowserBusSearchTool.__init__`; fix `navigation_lifecycle.py:106` so it never registers `engine` as a page handle; update `deduplication.py` to query active `BrowserLifecycleManager` managed ports instead of polling hardcoded `localhost:9222` every 3s.
     - Attach Playwright `page.on("dialog")` / `page.on("filechooser")` modal-race detection inside `BrowserController` (`Playwright Tab.raceAgainstModalStates` design) so native alerts/confirms/file choosers interrupt waits immediately without blind acceptance of prompt dialogs.
   - **Acceptance Gate:** `T2` tests verifying zero `localhost:9222` timeout spam on ephemeral managed ports and instant native dialog / filechooser interruption into `WAITING_FOR_USER`.

---

### Tier P1 — Token Efficiency, Multi-Frame Grounding & Structured Extraction

4. **`P1-1`: Hierarchical Playwright `aria_snapshot` + Incremental Tree Diffing (`GAP-01`, `GAP-03`)**
   - **SAM Targets:** `capabilities/browser/drivers/dom_analyzer.py`, `capabilities/browser/context_builder.py`, `capabilities/browser/generic_engine.py`, `capabilities/browser/drivers/navigation_lifecycle.py`, `capabilities/browser/task_manager.py`.
   - **Change:**
     - Leverage SAM's installed `playwright==1.60.0` `Page.aria_snapshot()` (optionally enriched with bounding boxes & CDP AX `backendNodeId` / frame-scoped `f{N}e{M}` IDs where needed) to capture **full-page hierarchical AX outlines** rather than flat `max_elements=60` document-order truncation, keeping interactive controls prioritized via `_cand_rank` across all frames and shadow roots (translating child-frame `bbox` into top-viewport coordinates).
     - Replace randomized Python `hash()` fingerprints (`task_manager.py:491`, `navigation_lifecycle.py:166`) with deterministic SHA-256 over canonical node triples; compute **incremental AX diffs** (`+` / `*` new elements, `-` removed elements, attribute deltas per `Playwright snapshotDiff.ts` & `Browser Use ax.py`), shrinking repeated per-step prompts to Qwen3-4B.
     - Implement worker/OOPIF-aware `wait_for_network_idle()` (`Browser Use network_idle.py` design) for post-action settle without full `page.content()` IPC calls on every step.
   - **Acceptance Gate:** Held-out >80-element SPA page, nested-iframe form, and SPA route-change benchmark measuring prompt token/char reduction and Qwen3-4B latency.

5. **`P1-2`: Schema-Driven Structured Extraction with URL-ID Indirection (`GAP-07`)**
   - **SAM Targets:** `capabilities/browser/task_manager.py` (`_extract_grounded_page_evidence`), `capabilities/browser/tools.py` (`BrowserExtractResultsTool`), `contracts/browser.py`.
   - **Change:** Adopt `Stagehand ExtractHandler` (`transformUrlStringsToNumericIds` + `injectUrls`, `MIT`) pattern for structured extraction (e.g., bus rows, product comparisons, article citations): map observed DOM links to short numeric IDs `[1], [2]` before Qwen3-4B extraction and hydrate canonical URLs deterministically post-inference so models never mangle or fabricate citations, moving beyond the hardcoded 3,600-char lead+regex limit.
   - **Acceptance Gate:** `T2` multi-page research + tabular extraction tests confirming exact citation URL preservation.

6. **`P1-3`: Out-of-DOM `Overlay.highlightRect` & Boxed SoM Visual Grounding (`GAP-08`)**
   - **SAM Targets:** `capabilities/browser/visual_fallback.py`, `capabilities/browser/drivers/dom_overlay.py`, `capabilities/browser/automation_session.py`, `capabilities/browser/generic_engine.py`.
   - **Change:**
     - Replace synchronous/async mixed DOM-injected `<div id="__sam_agent_overlay_host__">` where possible with CDP `Overlay.highlightRect` (`Browser Use repl/highlight.py`, auto-hidden prior to screenshots) to stop page DOM mutation and overlay leakage.
     - Upgrade `VisualFallbackResolver` (`S18` canvas/unlabeled widget gap) to render lightweight boxed element indices (`boxes=true`) on the pre-VLM screenshot (strictly post-`assess_browser_privacy` gate!) and normalize DPI/iframe coordinates cleanly.
   - **Acceptance Gate:** Held-out unlabeled icon/canvas VLM probe (`T2`/`T4`) verifying privacy block on credential URLs and accurate coordinate mapping.

---

### Tier P2 — Long-Horizon Scalability, Context Elision & Safe Caching

7. **`P2-1`: Two-Stage Context Elision, Ledger Compaction & Penultimate Partial Delivery (`GAP-10`)**
   - **SAM Targets:** `capabilities/browser/context_builder.py`, `capabilities/browser/task_manager.py`, `persistence/task_state_store.py`.
   - **Change:** Port `Nanobrowser` two-stage context management: (1) elide stale `UNTRUSTED_WEBPAGE_DATA` DOM/extract blocks older than the newest turn per tab into compact `[tab rev: elided]` stubs while keeping verified action receipts verbatim; (2) cap/compact old decision/checkpoint history while always preserving mandatory constraints, approval conditions, uncertain operations, and collected facts. On penultimate action/elapsed budget exhaustion, execute a single read-only `DELIVER_NOW` synthesis turn (`Browser Use loop.py`) so partial verified findings reach the user cleanly.
   - **Acceptance Gate:** `T2` long multi-step workflow + budget-exhaustion tests confirming constraint retention and SQLite size bounds.

8. **`P2-2`: Verification-Gated Action Selector Cache (`GAP-09`)**
   - **SAM Targets:** `capabilities/browser/` (new SQLite-backed `ActionSelectorCache` scoped safely under `persistence/`), `capabilities/browser/task_manager.py`.
   - **Change:** Adapt `Stagehand ActCache` (`MIT`) strictly under SAM security rules: key by `(normalized_url, normalized_intent_key, sorted_variable_keys)`; replay ONLY read-only/navigational/safe-write steps and **always dispatch through `ToolCallingLayer` + live `revalidate_element()`** (never cache `CONFIRMATION_REQUIRED` mutations or `OUTCOME_UNKNOWN`); on stale miss, invalidate, self-heal via live observation + Qwen3-4B, and refresh cache entry.
   - **Acceptance Gate:** `T2` replay-hit, DOM-drift self-heal, and approval-bypass-impossible negative test.

---

### Tier P3 — Legacy Module Retirement (`GAP-12` Cleanup)

9. **`P3-1`: Safe Retirement of Dormant Phase 2 / P1.0 Browser Modules**
   - **Candidates verified with zero active orchestration/bootstrap callers:**
     - `capabilities/browser/search/` (`website_adapter.py`, `website_search_controller.py`, 7 hardcoded `search/adapters/*_adapter.py`)
     - `capabilities/browser/adapters/` (`base.py`, `registry.py`, `youtube.py`)
     - `capabilities/browser/generic/` (`generic_navigation.py`, `generic_search.py`), `workflow.py`, `task_planner.py`, `intent.py`, `registry.py`, `website_resolver.py`
     - `capabilities/browser/drivers/{automation_controller,automation_manager,chrome_profile,chrome_session,navigation_manager,interaction_manager,result_extractor}.py` and redundant legacy shims under `capabilities/browser/drivers/chrome/` (after migrating remaining `interaction/conversation/manager.py` and `drivers/controller.py` fallback imports + any legacy unit tests cleanly).
   - **Guardrail:** Keep `chrome_window_manager.py` (used cleanly in Phase 16R-D `WP5` for HWND foreground restoration) and stage deletions only after migrating/retiring dependent tests in `tests/architecture/test_architecture_rules.py` style.

---

## 3. Proposed Third-Party Provenance Tracking (`WP5`)

Before any MIT or Apache-2.0 source snippet is adapted during future implementation phases, create `docs/THIRD_PARTY_PROVENANCE.md` and retain inline header notices containing:
- Source repository URL, pinned commit SHA / tag (`browser-use @ b9e14693 / 0.12.6`, `playwright-mcp @ 0b105c56` -> `playwright @ dcbcc870`, `nanobrowser @ 09ffdf47`, `stagehand @ 51350c75 / v3.7.7`).
- Exact file path and license (`MIT` or `Apache-2.0`) plus modification summary.
- Explicit record confirming **`Skyvern-AI/skyvern @ 8527dea8` (`AGPL-3.0`) contains zero copied/adapted code** (architectural design reference only).
