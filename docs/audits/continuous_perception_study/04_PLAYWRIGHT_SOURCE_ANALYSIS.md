# 04 — Playwright Source-Level Analysis

**Investigation Date:** 2026-12-16  
**Reference Repository:** `c:\Users\kvred\projects\playwright` (`https://github.com/microsoft/playwright`)  
**Git Metadata:** Downloaded without `.git` directory (branch and commit hash unavailable locally)  
**Reference Version:** `1.67.0-next` ([package.json](file:///c:/Users/kvred/projects/playwright/package.json#L4))  
**SAM Installed Version:** `playwright==1.60.0` (verified in `agent/Scripts/python.exe`)  
**License:** `Apache License, Version 2.0` ([LICENSE](file:///c:/Users/kvred/projects/playwright/LICENSE))  

---

## 1. Execution Architecture & SAM Comparison (Phase D1)

Playwright uses a decoupled **Client -> RPC Channel -> Server (`playwright-core`) -> Browser Protocol (CDP / Firefox Juggler / WebKit Inspector) + `InjectedScript` (isolated utility world)** architecture:

1. **Lifecycle & Context Isolation:** `Browser` -> `BrowserContext` (isolated cookies, storage, permissions, downloads) -> `Page` (tab) -> `Frame` tree -> `Locator` (lazy, retryable query descriptor—NOT a cached DOM pointer like `ElementHandle`).
2. **Cross-Frame & Shadow DOM Traversal:** `InjectedScript` (`packages/injected/src/injectedScript.ts`) pierces open Shadow DOM automatically in CSS/role/text engines and enters nested `<iframe>` elements via `internal:control=enter-frame` (`packages/playwright-core/src/server/page.ts:1173`).
3. **Built-In AI Accessibility Snapshot & `aria-ref=` Engine (`packages/injected/src/ariaSnapshot.ts`, `injectedScript.ts:245,324-331,767-773`):**
   - `ariaSnapshot(node, { mode: 'ai', boxes, depth })` traverses DOM, open Shadow Roots, `<slot>` assigned nodes, `aria-owns` references, and nested iframes (`ariaSnapshotJSONForFrame` in `server/page.ts:1135-1199`), generating YAML trees with `[ref=e1]` / `[ref=f1e2]` tags and optional `[box=x,y,width,height]` CSS-pixel bounding rects.
   - `this._engines.set('aria-ref', this._createAriaRefEngine())` stores the element map in `this._lastAriaSnapshotForQuery?.info` and resolves `page.locator("aria-ref=e12")` directly to the live DOM `Element`, verifying `result.element.isConnected`!
   - **Critical Verification in SAM's Environment:** Direct inspection of SAM's installed `playwright==1.60.0` confirmed `Page.aria_snapshot(mode='ai', boxes=True, depth=...)` **and** `aria-ref` (`agent/Lib/site-packages/playwright/driver/package/lib/coreBundle.js:15901,16854,16863`) are **already present in SAM today**! Meanwhile, SAM's `dom_analyzer.py:354` **strips `[ref=...]`** out of `aria_snapshot()` and re-scrapes the DOM via custom JS to invent `obs_N_eK` IDs.
   - **Version Delta (`1.60.0` vs `1.67.0-next`):** `1.67.0-next` adds `ariaSnapshotDistiller.ts` (pruning redundant wrapper generics, decorative images, and repeated accessible names while keeping `refs` intact), `page.getByRef()` convenience sugar, `Tab.captureSnapshot` + `diffAriaSnapshots`, and `webMCP.ts` (`listWebMCPTools`). Note `page.locator("aria-ref=...")` works in `1.60.0` without upgrading.
4. **Chromium vs Cross-Browser:** Core locators, `aria_snapshot`, `aria-ref`, actionability, `dialog`, `filechooser`, and `scale='css'` screenshots work across Chromium, Firefox, and WebKit. CDP-only features (such as `Overlay.highlightRect` used by SAM in `dom_overlay.py`, or attaching to an existing Chrome `--remote-debugging-port` via `connect_over_cdp`) are Chromium-specific.

---

## 2. Dynamic Website Handling (Phase D2)

### 2.1 What Playwright Handles Internally
Inspection of `packages/playwright-core/src/server/dom.ts` and `packages/playwright-core/src/tools/backend/` proves Playwright already implements:
- **Progressive Actionability Retries (`dom.ts:340-533`, `_retryAction` & `_performPointerAction`):** Retries at `[0, 20, 100, 100, 500] ms` until deadline, verifying `visible`, `enabled`, `stable` (no layout shift across animation frames), and `non-inert` (`checkElementStates`).
- **Sticky-Header Scroll Cycling (`dom.ts:401-407`):** Cycles `scrollIntoView` alignments (`undefined -> end -> center -> start`) when sticky navbars/footers occlude a target.
- **Multi-Frame Hit-Testing & Interception Guard (`dom.ts:477-528, 970-1011`):** `_checkFrameIsHitTarget` translates viewport points through every ancestor `<iframe>` border/box, checks `expectHitTarget`, and installs `setupHitTargetInterceptor` in the utility world during dispatch to catch mid-click overlays.
- **Post-Action Network/Navigation Settle (`tools/backend/utils.ts:20-57`, `waitForCompletion`):** Listens for `page.on('request')` during the action + `500 ms` settle; if a navigation request fired, awaits `mainFrame().waitForLoadState('load', { timeout: 10000 })`; otherwise awaits `document`, `stylesheet`, `script`, `xhr`, and `fetch` responses up to `5000 ms`.
- **Modal Interruption (`tools/backend/tab.ts:631-647`, `raceAgainstModalStates`):** Races every snapshot/action against live `dialog` and `filechooser` events so native JS `alert`/`confirm`/`prompt` or upload pickers interrupt immediately instead of stalling to timeout.

### 2.2 What SAM's Orchestration & Browser Layer Must Still Own
Playwright intentionally does **not** solve higher-level semantic/workflow logic:
- **Autocomplete / Readonly Trigger Semantics:** Distinguishing `<input readonly>` custom triggers (`MakeMyTrip`), delayed React portals (`redBus`), and when a typed value is merely a filter vs. a committed selection (`FieldLifecycleState`).
- **Calendar / Datepicker Multi-Step Navigation:** Advancing month headers until target month/day appears.
- **SPAs, Infinite Scroll & Pagination:** Deciding when scrolling reveals target content vs. end-of-list, and detecting SPA route transitions where `isNavigationRequest()` is False.
- **Session Expiration, Auth Walls & Network Failures:** Detecting login redirects/401/403/offline banners and pausing safely via `WAITING_FOR_USER` (never bypassing auth/CAPTCHAs).
- **Duplicate-Submission Prevention & Risk Gating:** Playwright will happily click `"Pay"` twice if asked; SAM's `ToolCallingLayer` + `ApprovalManager` + idempotency/effect verification must gate side effects.

### 2.3 Incorrect Assumptions / Patterns Observed in SAM
1. **Stripping `aria-ref` & Dual Scraping (`dom_analyzer.py:354`):** Throwing away Playwright's connected `Element` references forces fragile CSS/role selector reconstruction in `generic_engine.py`.
2. **Short Custom Timeouts Masking Actionability (`generic_engine.py:723`):** SAM wraps `loc.click(timeout=3500)` with a custom `elementFromPoint` JS pre-check (`revalidate_element`) and wrapper attribute injection (`data-sam-wrap-click`), duplicating Playwright's native hit-target checks while omitting Playwright's `waitForCompletion` XHR/fetch tracking.
3. **`aria_snapshot` Cache Overwrite Hazard:** Because Playwright's `InjectedScript._lastAriaSnapshotForQuery` is replaced whenever `aria_snapshot()` runs again in that frame, calling `aria_snapshot()` inside a post-action probe before resolving a previous `aria-ref` invalidates the old ref—a deliberate fail-safe if paired with `snapshot_revision`, but hazardous if SAM mixes pre- and post-observation refs.

---

## 3. Semantic Browser Perception & Identifier Safety (Phase D3)

Playwright's `ariaSnapshot.ts` + `ariaSnapshotDistiller.ts` + `snapshotDiff.ts` + `tab.ts` provide a blueprint for representing unfamiliar pages cleanly within SAM's `<= 8,000`-char local `Qwen3-4B` prompt budget:

- **Unified Semantic Representation:** Combine Playwright's `aria_snapshot(mode="ai", boxes=True)` (gives role, accessible name, state flags like `[disabled]`/`[checked]`/`[expanded]`/`[active]`, frame nesting, and CSS `box=x,y,w,h`) with minimal DOM metadata where ARIA omits it (e.g., `readonly`, `input_type`, `aria-controls`/`aria-owns`, ARIA-less `.suggest-item` containers).
- **Distillation (Adapt Pattern for `1.60.0`):** `ariaSnapshotDistiller.ts` collapses single-child `generic` wrappers, drops decorative `img` nodes lacking click handlers/names, merges text nodes, and removes redundant child text repeating parent accessible names—cutting prompt bloat dramatically without losing actionable refs.
- **Incremental Structural Diffing (`snapshotDiff.ts:27-129`):** Aligns `before` and `after` trees by persistent `ref` identity via prefix/suffix trim + bounded LCS (`kMaxAlignmentSize = 1_000_000`), outputting compact `+`/`-` diffs and suppressing revision bumps when unchanged.
- **Disambiguation & Overlay Separation:**
  - Visible vs. hidden: `isElementHiddenForAria` + `isElementVisible` (`visibility: 'ariaOrVisible'`).
  - Interactive vs. decorative: `refs: 'interactable'` + `renderCursorPointer: true` (`ariaSnapshot.ts:60-70`).
  - Similar controls: ancestor context (`row`, `listitem`, `dialog`, `form`) + frame-scoped `f{N}e{M}` refs.
  - Temporary overlays: `dialog` / `alertdialog` landmarks + `modalStates` event interception + `elementFromPoint` occlusion checking.

---

## 4. Reliable Action Execution & Visual Fallback Integration (Phase D4 & D5)

### 4.1 Semantic Action Execution Matrix

| Semantic Action | Required Preconditions | Playwright Mechanism | Observable Verification | Retry Safety |
| :--- | :--- | :--- | :--- | :--- |
| **Click / Trigger** | Live `snapshot_rev`, `visible`, `enabled`, `stable`, unoccluded | `locator("aria-ref=...").click()` + `waitForCompletion` + `raceAgainstModalStates` | URL change, `dom_changed`, new `aria-controls` listbox/dialog, or `VerificationDebt` if no delta | Safe for navigation/toggles if `effect` re-observed; **unsafe** for `submit`/`pay`/`send` without idempotency + approval |
| **Type / Filter** | Editable (`!readonly`, `!disabled`), non-password or redacted secret | `locator.fill()` or `press_sequentially()` (for typeahead JS listeners) | Input `value` matches + `aria-expanded` / suggestion options rendered | Safe to retry after checking current `value` (avoid appending duplicate text) |
| **Select Option** | Native `<select>` vs. custom `combobox`/`listbox` classified | Native: `select_option()`; Custom: click trigger -> type filter -> wait option -> click option | Selected value / `aria-selected` / `FieldLifecycleState.VERIFIED_COMMITTED` | Retry only after re-observing open listbox |
| **Press Key (Page)** | Explicit `snapshot_rev`, allowed key (`Escape`, `Tab`, arrows; block blind `Enter` submit) | `page.keyboard.press(key)` | Overlay/modal closed or focus shifted (`[active]`) | Safe for `Escape`/navigation; gate `Enter` |
| **Upload / Dialog** | Explicit user intent / `PendingInteractionManager` | `file_chooser.set_files()` / `dialog.accept()` or `dismiss()` | File name reflected / modal cleared | Never auto-accept unknown `confirm`/`prompt` or upload unapproved files |

### 4.2 Visual Fallback Integration (Phase D5)
- **Coordinate Space Harmony:** Playwright `page.screenshot(scale="css")` (`screenshot.ts:33`) outputs an image in **CSS pixels** matching `getBoundingClientRect()`, `aria_snapshot(..., boxes=True)`, and `page.mouse.click(x, y)`. This eliminates Windows OS DPI (`125%`/`150%`) and device-pixel-ratio errors inside the browser viewport.
- **Iframe & Scroll Offsets:** For nested iframes, either translate CSS box coordinates by walking `frame_element().bounding_box()` up to `main_frame` (as SAM already does in `dom_analyzer.py:1983`, `get_live_element_bounds`), or ask Playwright for a viewport `scale="css"` screenshot + target `elementFromPoint` check at `(x, y)` before `page.mouse.click(x, y)`.
- **Browser Zoom vs. OS DPI:** `window.devicePixelRatio` reflects `OS_DPI * browser_zoom`. Using `scale="css"` keeps screenshot coordinates in CSS viewport space; converting to OS physical screen coordinates (for the Win32 virtual cursor overlay) requires multiplying by `device_scale_factor` and adding chrome/window bounds (`contracts/visualization.py:VisualizationTargetBounds`).
- **When Visual Grounding Is Justified vs. Counterproductive:**
  - **Use Visual Grounding ONLY when:** `<canvas>` / WebGL / custom SVG icons lack ARIA roles/names, `is_dom_grounding_insufficient` is True, or repeated DOM occlusion/mismatches occur.
  - **Avoid Visual Grounding when:** Accessible DOM/ARIA controls exist (`aria-ref=` is orders of magnitude faster, cheaper, DPI-immune, deterministic, and immune to visual spoofing).
