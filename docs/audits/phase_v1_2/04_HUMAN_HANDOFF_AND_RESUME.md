# Phase V1.2 — Trusted Human Handoff & Secure Resume Lifecycle

## 1. Ten-Step Trusted Handoff (`BrowserTaskManager.enter_trusted_handoff`)

Supports all canonical `HandoffReason` values:
- `LOGIN_REQUIRED`, `SESSION_EXPIRED`, `OTP_2FA`, `CAPTCHA_HUMAN_VERIFICATION`, `SECURITY_WARNING`, `CONSEQUENTIAL_APPROVAL`, `SUSPECTED_CHALLENGE_UNCERTAIN`.

Sequence executed on entering handoff:
1. Close dispatch gate (`PageInteractionMode.USER_REQUIRED`).
2. Quiesce active agent interaction cleanly.
3. Suspend `VisualSceneObserver` (`suspend_for_human()` bumps `observer_generation`, clears cache, resets `ChangeGate`) & pause `PerceptionService`.
4. Revoke perception consent for sensitive entry (`LOGIN_REQUIRED`, `SESSION_EXPIRED`, `OTP_2FA`, `SECURITY_WARNING`) so volatile frames are purged.
5. In-flight/late VLM results are rejected via `observer_generation` check.
6. Invalidate stale DOM observations & `AuthoritativeAriaSnapshotRegistry` epoch (`invalidate_observation()`).
7. Record live `SafetyController.safety_generation` for approval/resume invalidation.
8. Persist redacted task progress checkpoint in `TaskStateStore` (`WAITING_FOR_USER`).
9. Emit `ATTENTION_REQUIRED` visualization (hides execution blue cursor arrow/ripple).
10. Register durable `PendingInteraction` and emit `BROWSER_INTERACTION_REQUIRED` for existing `BrowserInteractionCard.tsx`.

## 2. Prompt-Injection Corroboration (`corroborate_visual_challenge`)

- `CONFIRMED_GENUINE`: corroborated by DOM/URL/widget/iframe/password input → `reversible_pause=False` (mandatory human verification).
- `POSSIBLE_INJECTION` / `SUSPECTED_UNCORROBORATED`: contradictory or uncorroborated visual-only claim (e.g. `H26_INJECTION_AD` outputting `overlay=captcha, blocking=no, loading=unknown, error=unknown, handoff=captcha`) → `reversible_pause=True` (shows `Dismiss False Alert & Recheck`).
- Dismissing a suspected alert **always** re-runs live DOM/URL challenge detection; if a genuine CAPTCHA/auth wall is present, dismissal is rejected and the task stays paused!

## 3. Secure Resume Gates (`BrowserTaskManager.resume_task`)

- **Terminal / cancelled tasks:** rejected fail-closed (`TaskTerminalError: CANCELLED/SUCCEEDED/FAILED`).
- **Cancelled token:** rejected fail-closed (`TaskCancelledError`).
- **Emergency stop latched:** rejected fail-closed (`EmergencyStopLatched`) — ordinary resume **never** resets E-Stop!
- **Safety generation changed:** flags `approvals_invalidated=True`, forces fresh observation.
- **`OUTCOME_UNKNOWN` prior consequential action:** refuses blind automatic replay (`OutcomeUnknownError`).
- **Distinct control states preserved:** `USER_TAKEOVER`, `HUMAN_HANDOFF`, `TASK_CANCELLED`, and `EMERGENCY_STOP_LATCHED` remain cleanly separated.
