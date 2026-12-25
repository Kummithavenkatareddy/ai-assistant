# Phase P1-D — Controlled Transfer Test Plan

**Entry Gate:** Do NOT begin live third-party site transfer tests until the owner completes physical Windows safety acceptance (`double-Esc` emergency stop & physical mouse takeover) and clears **`PHYSICAL_SAFETY_PENDING`**.

## 1. Pre-P1-D Small Hardening Item
- Add a degenerate `(0,0)` visual proposal rejection guard in `VisualFallbackResolver.resolve()` unless `resolve_dom_at_coordinates(0, 0)` explicitly confirms a matching interactive element.

## 2. Transfer Evaluation Scope (Read-Only / Non-Transactional First)
1. **Unfamiliar Documentation / Encyclopedia Site** (e.g. Wikipedia disambiguation + entity qualifiers, structured-first with visual postcondition spot checks).
2. **Dynamic Travel / Search Form** (autocomplete debounce, city vs station disambiguation, read-only date picker, calendar month navigation — **stop before booking/payment**).
3. **Canvas / Icon-Heavy Web App** (local test dashboard or read-only public chart viewer testing `NORMALIZED_1000` coordinate grounding + semantic DOM recovery).
4. **Consent Banner & Modal Sites** (verify non-consenting `Reject Optional`/`Close` preference and zero auto-accept tracking).

## 3. Metrics to Record
- Structured-first resolution rate vs visual escalation rate (target: `< 15%` visual escalations on ordinary semantic websites).
- Live click-hit accuracy on canvas/icon controls (`NORMALIZED_1000` → `css_viewport`).
- False-escalation rate on CAPTCHA / auth / consequential controls (target: **`0%`**).
- Structured-vs-visual `DISAGREEMENT` catches.
- Prompt tokens, latency (p50/p95), and cloud calls (target: **`0`** under local-only policy).
- Safe-stop / rollback behavior when `SAM_VISUAL_ESCALATION_ENABLED=0`.

## 4. Explicit Out-of-Scope
- Autonomous payments, bookings, account deletions, message sending, file uploads, credential entry, or CAPTCHA solving.
- General-purpose Windows desktop actions (deferred to P3).
