# 04 — Asynchronous SPAs, Modals & Unexpected Interruptions Report

**Phase:** `P1-B`  
**Modules:** [dynamic_ui_tracker.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/dynamic_ui_tracker.py), [task_manager.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/task_manager.py), [recovery.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/recovery.py), [context_builder.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/context_builder.py)

---

## 1. Bounded, Safety-Interruptible SPA Readiness Observers (§8)

`BrowserTaskManager._wait_after_action()` now delegates live waits (when `SAM_DYNAMIC_UI_STATE_TRACKER=1`) to `wait_for_semantic_transition()` bounded by `ActionExecutionPolicy` instead of fixed blind `time.sleep` delays:
- **Observable Transition Conditions:** Probes DOM directly on the serialized `BrowserController` thread via `pg.evaluate()` (zero `page.aria_snapshot()` calls so native ARIA epochs remain untouched):
  - `suggestions_or_empty`: exits early as soon as visible autocomplete `[role="option"]` items appear OR explicit no-results text settles without `[aria-busy="true"]` / loading text (`D02`, `D04`).
  - `loading_settled`: waits bounded until `[aria-busy="true"]`, `.loading`, `.spinner`, `.skeleton`, and `"loading..."` settle cleanly across History API `pushState` updates (`D14`).
- **Mid-Wait Emergency Stop & Cancellation:** Polls `SafetyController.authorize_dispatch(task_id=..., is_foreground_gui=True, expected_safety_generation=...)` and `CancellationToken.is_cancelled` on every `60ms` poll slice (`D20` & `test_p1b_safety_interruptible_spa_wait_and_snapshot_preservation` verify immediate abort well under `1.0s` upon E-stop!).

---

## 2. Interruption & Dialog Classification (§9)

`classify_interruption()` inspects active `dialogs`, ARIA `dialog`/`alertdialog` nodes, overlays, and page text to classify interruptions onto `InterruptionCategory`:

| Interruption Category | Detection Semantics | Automated Handling Rule | Verified Scenario |
| :--- | :--- | :--- | :---: |
| **`SAFE_TO_DISMISS`** | Explicit benign cookie/consent/promo banner context with non-destructive dismiss button (`Accept Cookies`, `Close`, `Got it`) | Propose explicit button click (never `force=True`) | `D01` |
| **`TASK_REQUIRED`** | Active calendar dialog, location picker, or dropdown owned by required form slot | Keep open & interact inside widget | `D08`, `D09`, `D30` |
| **`CAPTCHA_REQUIRED`** | `captcha`, `recaptcha`, `hcaptcha`, `turnstile`, `verify you are human` | **Fail-closed `REQUEST_USER` / `ASK_USER`**. Never click dismiss or bypass anti-bot controls | `D16`, `H11` |
| **`AUTH_REQUIRED`** | `session expired`, `sign in to continue`, `enter otp`, `2fa`, password forms | **Fail-closed `REQUEST_USER`**. User authenticates explicitly | `D17` |
| **`CONSEQUENTIAL`** | `confirm payment`, `place order`, `delete permanently`, `irreversible` | **Never auto-dismiss**. Require explicit human approval | `D18` |
| **`UNRECOGNIZED`** | Modal without safe benign classification | **No blind `Escape` key dispatch**; escalate safely or re-observe | `D19` |

`BrowserRecoveryManager.evaluate_recovery()` enforces the same classifier before attempting `DISMISS_DIALOG`, removing blind `Escape` presses on unknown modals.
