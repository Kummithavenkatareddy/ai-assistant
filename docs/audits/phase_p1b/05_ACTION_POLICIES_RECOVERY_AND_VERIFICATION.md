# 05 — Dynamic Action Policies, Failure Taxonomy, Verification & Recovery Report

**Phase:** `P1-B`  
**Modules:** [browser.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/browser.py), [dynamic_ui_tracker.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/dynamic_ui_tracker.py), [task_manager.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/task_manager.py), [verification.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/verification.py), [recovery.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/recovery.py)

---

## 1. Action Retry-Safety Classification & `OUTCOME_UNKNOWN` Enforcement (§11)

`classify_action_safety()` and `build_action_execution_policy()` assign every browser action an explicit `ActionSafetyClass`:

| Class | Examples | Retry Policy | Post-Action Uncertainty Behavior |
| :--- | :--- | :--- | :--- |
| **`IDEMPOTENT`** | `wait`, `wait_for`, `scroll`, `extract`, `focus`, `complete`, `request_user` | Bounded retry permitted | Re-observe on transient error |
| **`REVERSIBLE`** | Typing in search/filter input, clicking triggers/options/calendar month, cookie dismiss, `check`/`uncheck`, `select` | `max_retries=2` across re-observation | Classified onto `BrowserFailureCode` & recovered cleanly |
| **`DUPLICATE_RISK`** | `submit`, `"Apply Coupon"`, `"Apply"`, `"Send"`, `"Post"`, `"Save"`, `"Create"` | **`allow_blind_retry=False` (`max_retries=0`)** | If postcondition unverified -> halts immediately as **`OUTCOME_UNKNOWN`** (`WAITING_FOR_USER` + durable checkpoint) |
| **`IRREVERSIBLE`** | `"Pay Now"`, `"Buy Now"`, `"Book Now"`, `"Confirm Booking"`, `"Checkout"`, `"Delete"`, `"Transfer"` | **`allow_blind_retry=False` (`max_retries=0`)** + approval/prohibition gates | Unverified dispatch -> halts immediately as **`OUTCOME_UNKNOWN`** (`WAITING_FOR_USER`) |

**Closed Bug in `BrowserTaskManager` Step 8 (`Verify`):** Previously, `execute_task_loop` appended an `OUTCOME_UNKNOWN` record when an irreversible click had unverified postconditions, *but still fell through into `RECOVERY`*, allowing retry attempts on uncertain side-effecting clicks. `execute_task_loop` now checkpoints `OUTCOME_UNKNOWN` (`WAITING_FOR_USER`) and returns immediately without blind retry (`D22`: `calls=1, uncertain=1`).

---

## 2. Normalized Failure Taxonomy (§12)

`normalize_failure_code()` maps raw validation, driver, and verification errors onto concrete `BrowserFailureCode` values stored in `context.recovery_state["last_failure_code"]`:
- `TARGET_NOT_FOUND`, `TARGET_NOT_EDITABLE`, `STALE_SNAPSHOT`, `FRAME_CHANGED`, `TAB_CHANGED`, `AUTOCOMPLETE_PENDING`, `SELECTION_NOT_COMMITTED`, `DATE_UNAVAILABLE`, `MODAL_BLOCKING`, `LOADING_TIMEOUT`, `NAVIGATION_TIMEOUT`, `SESSION_EXPIRED`, `AUTHENTICATION_REQUIRED`, `CAPTCHA_REQUIRED`, `AMBIGUOUS_TARGET`, `POSTCONDITION_NOT_MET`, `OUTCOME_UNKNOWN`.

---

## 3. Four-Tier Independent Verification (§13)

1. **Action Dispatch Level:** Playwright actionability + `ToolCallingLayer` capability/approval/safety-generation enforcement.
2. **Widget Transition Level:** `BrowserVerifier.verify_action_outcome()` compares pre/post snapshots for field value commit, popup closure, calendar header shift, or DOM mutation (`dom_changed`).
3. **Milestone Level:** `BrowserVerifier.verify_milestone()` prevents false `SEARCH` milestone completion whenever active form fields remain `UNSATISFIED`/`PENDING_SUGGESTIONS` on a search page (`D30`).
4. **Task-Goal Level:** `_evaluate_goal_completion_criteria()` checks requested domain constraints, URL route/query params, date formatting, disambiguation rejection, and `collected_facts` provenance prior to `COMPLETE`.
