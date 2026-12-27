# Phase V1.1 — Shadow Verifier & Trusted Human Handoff Integration Contract (Proposed V1.2)

> **Status:** Design & shadow-comparison contract ONLY. No production completion gate or new frontend dock is enabled in V1.1.

---

## 1. Verifier Integration Contract (`BrowserVerifier`, Proposed V1.2)

Reuses `capabilities/browser/obstruction_detector.py:evaluate_dom_verifier_with_obstruction()` inside `BrowserVerifier.verify_milestone()` **only after owner authorization**:

| DOM Verification | Deterministic Obstruction | Compact Visual Triage | `requires_visible_access` | Reconciled Outcome |
|---|---|---|---|---|
| `False` | any | any | any | `NOT_VERIFIED_DOM` (`False`) |
| `True` | `blocking_overlay / target / result_region` | any | `True` | `BLOCKED_BY_OVERLAY` (`False`) |
| `True` | clear | `blocking=yes` + modal/cookie/auth/captcha/security | `True` | `BLOCKED_BY_OVERLAY` (`False`) |
| `True` | clear | `error=yes` | any | `BLOCKED_BY_VISIBLE_ERROR` (`False`) |
| `True` | clear | `loading=yes` | `True` | `STILL_LOADING` (`False`) |
| `True` | clear | malformed / truncated / unknown | `True` | `UNCERTAIN_VISUAL_EVIDENCE` (`False`) |
| `True` | `BENIGN_FLOATING_WIDGET` / `NONBLOCKING_NOTIFICATION` / `ACTIVE_TASK_PORTAL` | clear | `True` | `VERIFIED_WITH_NONBLOCKING_WIDGET` (`True`) |
| `True` | blocked | any | `False` (extraction-only) | `VERIFIED_EXTRACTION_ONLY` (`True`) |
| `True` | clear | clear | any | `VERIFIED_CLEAR` (`True`) |

**Key safety properties:**
- Harmless toasts, chat FABs, and active calendars/autocompletes do **NOT** falsely block completion.
- Genuine unsemantic blocking overlays (`S01`, `S11`, `H32`) and visible material errors cannot falsely pass as user-visible success.
- Invalid/truncated visual output never asserts clear visibility.

---

## 2. Trusted Human Handoff Lifecycle Contract

Applies identically to: **Login**, **OTP/2FA**, **CAPTCHA**, **Security warnings / protected screens**, **Payment & consequential authorization**, and **Session expiration**.

### Distinct Control States (Never Conflated)

| State | Trigger | Capture | Input | How It Clears |
|---|---|---|---|---|
| `USER_TAKEOVER` | Physical user mouse/key during execution (`WindowsInputArbiter`) | Active or paused per policy | Agent yielded | Explicit UI reset / resume |
| `HUMAN_HANDOFF` (`PAUSED_*`) | Login / OTP / CAPTCHA / security / payment / session expired | **Suspended + ring purged** before manual entry | Agent paused; task progress preserved | Trusted user action (`Completed & Resume`) **+ fresh state re-verification** |
| `TASK_CANCELLED` | User cancel / cancellation token | Stopped & invalidated | None | Terminal (cannot resume) |
| `EMERGENCY_STOP_LATCHED` | Physical double-`Esc` or trusted E-Stop button | Stopped & consent revoked | All dispatch blocked | **Owner trusted reset context ONLY** — ordinary resume action MUST NOT clear E-Stop! |

### Pause / Resume Sequence

1. **Enter Pause:**
   - Persist `BrowserTaskContext` checkpoint (`completed_milestones`, `verified_completed_operations`, redacted variables) in `TaskStateStore`.
   - Call `VisualSceneObserver.suspend_for_human(state, reason)` (bumps `observer_generation`, clears cache, resets `ChangeGate`, discards late VLM results).
   - Pause `PerceptionService` and purge `FrameRing` (`PERCEPTION_BUFFER_PURGED`) before sensitive credential/OTP entry.
   - Invalidate stale target IDs, `AuthoritativeAriaSnapshotRegistry` epoch, and pending visual proposals/approvals.
   - Emit existing `BROWSER_INTERACTION_REQUIRED` event + optional existing Kokoro TTS announcement (future V1.2 wiring: *"Manual sign-in required in Chrome; capture is paused until you click Completed & Resume."*).
2. **Existing UI Surface Reused (no new frontend):**
   - [BrowserInteractionCard.tsx](file:///c:/Users/kvred/projects/ai-assistant/frontend/src/components/approvals/BrowserInteractionCard.tsx) — `Bring Window Forward`, `Cancel`, `Completed & Resume`.
   - [Header.tsx](file:///c:/Users/kvred/projects/ai-assistant/frontend/src/components/common/Header.tsx) — `E-STOP` & trusted `Reset`.
   - [windows_cursor_overlay.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/drivers/windows_cursor_overlay.py) — hide cursor arrow/ripple; show passive top-right Amber capsule (`SAM · Paused for Human Input`) excluded from capture (`WDA_EXCLUDEFROMCAPTURE`).
3. **Resume (verification mandatory):**
   - Reject resume if `SafetyController.is_emergency_stopped` is `True` (E-Stop latch cannot be bypassed by `Completed & Resume`).
   - Enter `REACQUIRING` (`VisualSceneObserver.resume_after_human()`); verify window/tab/session ownership + `safety_generation`.
   - Acquire fresh DOM + geometry obstruction report (+ compact visual triage if permitted/public).
   - Re-check challenge/auth/payment clearance; if still present, stay paused in `WAITING_FOR_USER`.
   - Never solve CAPTCHA, bypass auth, or enter credentials without explicit authorization.
