# Phase P1-D2 — Overlay Ordering and E2E Correctness Fix

## 1. Root Cause of `E2E_01` (`cookie_open=True`)

Three linked defects allowed `E2E_01_TRAVEL_MULTISTEP` to complete 8 steps while leaving a blocking `<div role="dialog" aria-label="Cookie Notice">` open:

1. **`DeterministicDecisionProvider.decide()`** (`capabilities/browser/decision_engine.py:123`) checked `interruption_category` only for `("captcha_required", "auth_required", "consequential")`, ignoring `"safe_to_dismiss"` and `"unrecognized"`.
2. **`classify_interruption()`** (`capabilities/browser/dynamic_ui_tracker.py:366`) returned `TASK_REQUIRED` whenever `form_state["active_field"]["associated_options"]` was populated or any task widget existed — masking a detached-portal cookie dialog, AND later misclassified a calendar dialog containing a `"Next month"` button as `UNRECOGNIZED` when caught by P1-B `D09`/`D30`.
3. **`BrowserVerifier.verify_milestone("SEARCH")`** (`capabilities/browser/verification.py:527`) returned `True` whenever search results appeared in the DOM, without checking whether a blocking non-task consent/error dialog remained open.

## 2. Fixes Implemented

- **`capabilities/browser/dynamic_ui_tracker.py`:** Separates task-required widget dialogs (calendar/date/origin/destination/picker controls & titles, plus `Next month`/`Prev month`/`gridcell`/`option`) from non-task cookie/consent/promo banners rendered in detached portals.
- **`capabilities/browser/decision_engine.py`:** Prioritizes `safe_to_dismiss` **non-consenting** close/reject clicks ahead of obscured underlying form inputs; routes `unrecognized` blocking dialogs to `REQUEST_USER` (never blind `Escape` and never auto-clicking `"Accept All"`).
- **`capabilities/browser/verification.py`:** `verify_milestone("SEARCH")` fails closed while any `SAFE_TO_DISMISS`, `CONSEQUENTIAL`, `AUTH_REQUIRED`, `CAPTCHA_REQUIRED`, or `UNRECOGNIZED` dialog remains open.

## 3. Verified Fix Evidence

- **`T1_TRAVEL_DETERMINISTIC_BASELINE` (re-run post-fix, `task-3579`):** Step 1 clicks `Reject Optional` (`obs_1_e2`), dismisses dialog, completes origin → autocomplete → destination → calendar month nav → day `20` → search results in **`9` steps** (up from `8`), **`cookie_open=False`**, **`results=True`**, **`date=2027-02-20`**, **`outcome_class=goal_fulfilled`**, **`629.5 ms`**.
- **P1-B 30 dynamic fixtures:** **`30/30 passed`** (`D30` now takes `9` steps, dismissing `Reject Optional` first).
- **New regression tests (`tests/execution/test_p1d2_overlay_and_auth.py`):** **`6/6 passed`**.
