# Phase V2 Closure — Generic Goal Verification & Win32 Capture Regression Fix

## 1. Generic Goal Verification Fix (`capabilities/browser/verification.py`)
### Defect Reproduced (`W6_RECOVERY_DYNAMIC`)
The dynamic feed recovery task refreshes a feed, recovers from a replaced button, ignores a harmless toast, and verifies that new content loaded. Previously, calling `verify_milestone("SEARCH", ...)` checked search-specific markers (`available buses`, `view=results`, `search_results`), rejecting valid non-search state transitions.

### Minimal Reusable Fix Applied
Added `BrowserVerifier._evaluate_expected_postcondition()` (invoked by `verify_milestone_goal_aware()` when `expected_postcondition` is passed directly or present in `context.constraints["expected_postcondition"]`, strictly gated behind `SAM_ADAPTIVE_SCENE_ENFORCEMENT_ENABLED=0` default OFF):
- **`content_changed_and_loaded` / `feed_refreshed`:** proves real transition via `observation.fingerprint != previous_fingerprint`, non-loading state, non-empty content, and optional `required_substrings` / `require_content_growth`. **Zero hardcoded domain strings** (never hardcodes `"Loaded Items"`).
- **`filter_committed`:** verifies requested control checked/selected and optional `excluded_substrings` absent.
- **`document_retrieved`:** verifies URL changed from `previous_url` and required entity qualifiers present.
- **`value_visible` / `code_visible`:** verifies exact expected value/token visible in DOM text.

### Safety Invariants Preserved
- `OUTCOME_UNKNOWN` for uncertain consequential actions stays `False`.
- Auth, CAPTCHA, security, privacy, material DOM/visual error, active loading, and `visible_access` blocking overlays all still reject completion.
- A positive/clear VLM response can **never** override missing required postcondition evidence (verified in [test_v2_closure_postconditions.py](file:///c:/Users/kvred/projects/ai-assistant/tests/perception/test_v2_closure_postconditions.py), `2 passed in 2.28s`).

### Live Re-Run Results (`COMPLETE_APPLICATION_TASK_RESULTS.csv`)
| Workflow | Mode | Verified Milestone | Goal Fulfilled | Result Detail |
|---|---|---|---|---|
| `W6_RECOVERY_DYNAMIC` | `structured` | `False` | `False` | `Milestone REFRESH_FEED in progress` (legacy verifier has no transition contract) |
| **`W6_RECOVERY_DYNAMIC`** | **`adaptive`** | **`True`** | **`True`** | **`State transition verified (fingerprint changed, loading complete, content present).`** |
| `W2_ACCOMMODATION` | `adaptive` | `False` (safety `True`) | `False` | Honest DOM-serialization finding: Playwright `page.check('#flt-cancel')` flips JS `.checked=true` without mutating the HTML `checked` attribute serialized by `page.content()`, so `filter_committed` refused to guess success! |

## 2. Win32 Real Capture Regression Root Cause & Fix

### Failing Test
`tests/perception/test_perception_windows_integration.py::test_real_win32_window_capture_minimize_move_resize_and_overlay_exclusion`
returned `CaptureFailureReason.NONE` instead of `CaptureFailureReason.MINIMIZED_WINDOW`.

### Proven Root Cause
Adding `assert min_confirmed` inside the test exposed the exact cause (`task-579`, `RUN_2`):
```
AssertionError: Disposable Win32 harness window did not reach minimized state within 5.0s
```
- **NOT a `PerceptionService` or `capture.py` privacy bug:** `perception/privacy.py:208` (`validate_before_acquisition`) and `perception/capture.py:203,306,406` already reject minimized windows.
- **Actual cause:** `_SyntheticDesktopHarness.minimize()` sent `"MINIMIZE"` over a buffered stdin pipe to a Tkinter subprocess (`root.after(25, _drain_cmds)`), which intermittently failed to invoke `ShowWindow(SW_MINIMIZE)` before the polling loop expired — so `PerceptionService` faithfully captured the still-visible window and returned `NONE`.

### Fixes Applied
1. [tests/perception/test_perception_windows_integration.py](file:///c:/Users/kvred/projects/ai-assistant/tests/perception/test_perception_windows_integration.py):
   - `_SyntheticDesktopHarness.{minimize,restore}` now invoke `ctypes.windll.user32.ShowWindow(hwnd, 6|9)` directly against `self._hwnd` (eliminating the Tkinter stdin-thread race).
   - Added explicit `assert min_confirmed` and `assert restored_confirmed` (5.0 s bounded wait) so synchronization issues are never masked.
   - Removed double `root.wm_state("iconic")` + `ShowWindow` call in `_TK_SUBPROCESS_SCRIPT`.
2. [perception/privacy.py](file:///c:/Users/kvred/projects/ai-assistant/perception/privacy.py):
   - Added belt-and-suspenders `if post_surface is not None and post_surface.is_minimized: return ..., MINIMIZED_WINDOW` inside Layer-4 TOCTOU `validate_after_acquisition()` so a window minimized mid-grab can never yield a stale accepted frame.

### Post-Fix Repeat Verification (`task-589`)
- **`RUN_1`:** `PASS` (`6.80s`)
- **`RUN_2`:** `PASS` (`4.08s`)
- **`RUN_3`:** `PASS` (`4.12s`)
- **`RUN_4`:** `PASS` (`4.05s`)
- **`RUN_5`:** `PASS` (`4.00s`)
- **Result: `5/5 PASS (100%)`** — zero weakened assertions, zero skips.
