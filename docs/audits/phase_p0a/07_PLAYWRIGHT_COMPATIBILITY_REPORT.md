# 07 — Playwright `1.60.0` Compatibility & Phase P1 Contract

**Phase:** `P0-A` (Controlled Fixture Verification Only — No Production Migration Applied)  
**Installed Package:** `playwright==1.60.0` (executed against local Windows Chrome via `channel="chrome", headless=True`, viewport `640x480`, `device_scale_factor=1.5`)

---

## 1. Empirical 10-Point Verification Results

All 10 items from Phase P0-A §10 were tested end-to-end against a controlled local HTML fixture containing standard buttons, dynamically added/removed nodes, open Shadow DOM, a same-origin `<iframe>`, readonly form triggers, an occluding `role="dialog"` overlay, and `1.5x` HiDPI scaling:

| # | Capability Tested | Observed Behaviour (`playwright==1.60.0`) | Status |
|---|---|---|---|
| 1 | **Accessible button identification** | `page.aria_snapshot(mode="ai", boxes=True)` returns YAML-structured AX nodes with `[ref=eN]` and `[box=x,y,w,h]` CSS-pixel rects (e.g. `- button "Primary Action" [ref=e2] [box=40,30,160,44]`). | **PASS** |
| 2 | **Native reference resolution** | `page.locator(f"aria-ref={ref_primary}").click()` resolves and clicks `"Primary Action"` (`status == "primary-clicked"`). | **PASS** |
| 3 | **Fresh reference resolution after DOM changes** | After removing `#btn-primary` and inserting `"Dynamic Save"`, a new `page.aria_snapshot(mode="ai", boxes=True)` assigns fresh `[ref=e13]`; `aria-ref=e13` clicks cleanly. | **PASS** |
| 4 | **Old reference rejection / invalidation** | After `#btn-primary` removal, `page.locator("aria-ref=e2").click(timeout=400)` raises `TimeoutError` cleanly (`does not click wrong element`). | **PASS** |
| 5 | **Snapshot cache replacement (CRITICAL FINDING)** | Any subsequent `page.aria_snapshot()` (even *without* `mode="ai"`) replaces Playwright's internal snapshot ref map! Calling `page.aria_snapshot()` after `page.aria_snapshot(mode="ai")` invalidated `aria-ref=e2` (`TimeoutError`), proving P1 must treat each snapshot as a single atomic epoch and never interleave unkeyed `aria_snapshot()` calls while refs are live. | **PASS** |
| 6 | **Nested iframe references** | Root `page.aria_snapshot(mode="ai")` automatically descends into iframes and emits frame-prefixed refs (e.g. `[ref=f1e2]` for `"Frame Button"`). Calling `page.locator("aria-ref=f1e2").click()` directly on root `Page` jumps into the child frame via `_jumpToAriaRefFrameIfNeeded` (`coreBundle.js:20426`) and clicks `"Frame Button"` (`frame_locator` redundant when using root `f1eN`). | **PASS** |
| 7 | **Shadow DOM** | Open `ShadowRoot` button `"Shadow Button"` (`[ref=e7]`) appears in root `page.aria_snapshot(mode="ai")` and clicks via `page.locator("aria-ref=e7")`. | **PASS** |
| 8 | **Read-only form triggers (`CRITICAL P1 CONSTRAINT`)** | Both `<div id="ro-trigger" role="button" aria-expanded="false">` (`[ref=e4]`) and `<input readonly value="2027-01-10">` (`[ref=e5]`) appear in `aria_snapshot(mode="ai")`, and clicking `e4` reveals `"Type City"` (`e15`). **Important:** `aria_snapshot(mode="ai")` does *not* emit `readonly` / `clickable_trigger` HTML attributes in its YAML output — P1 MUST preserve lightweight DOM attribute enrichment for widget-kind classification (`clickable_trigger`, `date_input`, `aria-autocomplete`). | **PASS** |
| 9 | **Overlay & occlusion handling** | Playwright `click()` automatically detects `#overlay` (`role="dialog"`) blocking `"Hidden Action"` (`TimeoutError`), while clicking `"Close Overlay"` (`e12` / `ref_close`) dismisses it and unblocks clicking `"Hidden Action"`. | **PASS** |
| 10 | **CSS screenshot coordinate alignment** | With `viewport=640x480` and `device_scale_factor=1.5`: `page.screenshot(scale="css")` produced `[640, 480]` vs `scale="device"` `[960, 720]`. `Dynamic Save` `[box=0,39,102,21]` matches `locator.bounding_box()` (`{x:0, y:39, width:101.9375, height:21}`) in CSS coordinates 1:1. | **PASS** |

---

## 2. Public vs. Internal / Version-Sensitive API Classification

| API / Parameter | Classification (`playwright==1.60.0`) | Integration Rule for Phase P1 |
|---|---|---|
| `page.screenshot(scale="css")`, `locator.bounding_box()`, `page.locator(...)` | **Publicly supported** | Use `scale="css"` unconditionally for visual fallback & bounding-box overlays so HiDPI (`125%`/`150%`) coordinates stay aligned with `mouse.click(x, y)`. |
| `page.aria_snapshot()` (default `mode="default"`) | **Publicly supported** | Safe only if not interleaved with `aria-ref=` clicks (overwrites snapshot cache). |
| `mode="ai"`, `boxes=True` kwargs on `Page.aria_snapshot` / `Locator.aria_snapshot` | **Public signature, internal/experimental semantics** (typed on `_generated.py` `Page.aria_snapshot`, backed by Playwright's internal AI mode) | Pin behind an adapter wrapper in `dom_analyzer.py` + `generic_engine.py` with unit fixture tests and rollback toggle `SAM_USE_PLAYWRIGHT_ARIA_REF`. |
| `aria-ref=...` selector engine (`f{seq}e{N}` / `e{N}`) | **Internal selector engine** (`coreBundle.js:51076`, `_jumpToAriaRefFrameIfNeeded` at `L20426`) | Treat refs strictly as ephemeral **single-observation epoch tokens**; never persist across observations; always resolve inside bounded try/except falling back to role/name locators if Playwright version behavior changes. |
