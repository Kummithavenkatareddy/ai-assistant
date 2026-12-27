# Phase V1.2 — Goal-Aware Verifier Implementation

## 1. Implementation (`capabilities/browser/verification.py`)

Added `BrowserVerifier.verify_milestone_goal_aware(...)` behind `SAM_ADAPTIVE_SCENE_ENFORCEMENT_ENABLED=0` (default OFF; delegates straight to existing `verify_milestone()` when disabled).

Uses `VerificationGoalKind` (`visible_access`, `extraction_only`, `ui_state_check`) from [contracts/perception.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/perception.py) and enforces:

1. **Consequential uncertainty preserved:** `has_uncertain_consequential=True` returns `(False, "OUTCOME_UNKNOWN: ...", {"outcome_class": "outcome_unknown"})`.
2. **Structured failure immutable:** if DOM `verify_milestone()` returns `False`, a positive VLM response can **never** reverse it.
3. **Access/auth/CAPTCHA/security never bypassed:** even `extraction_only` fails closed if `auth`, `captcha`, or `security` is present.
4. **Material vs unrelated errors:** material errors block completion; unrelated footer/widget errors do not invalidate a completed task.
5. **Loading blocks premature completion:** active visual `loading=yes` returns `False` (`partial_result`).
6. **Blocking overlay vs harmless widget:**
   - `visible_access` + blocking overlay (`S11`/`H32`) returns `False` (`partial_result`).
   - `NONBLOCKING_NOTIFICATION`, `BENIGN_FLOATING_WIDGET`, `ACTIVE_TASK_PORTAL` do **not** block completion.
   - `extraction_only` + non-security overlay returns `True` (`extraction_overlay_noted=True`).
7. **Invalid/truncated visual output:** returns `False` (`outcome_unknown`) — never treated as positive clear proof.

## 2. Preserved Separation of Evidence

Distinct metadata preserved in returned `details` dict:
- `dom_milestone_verified`
- `goal_kind`
- `goal_aware_enabled`
- `outcome_class` (`goal_fulfilled`, `partial_result`, `user_clarification_required`, `outcome_unknown`, `not_verified_dom`)
- `obstruction_source` (`both`, `deterministic_geometry`, `visual_triage`)
- `extraction_overlay_noted` / `benign_widget_ignored`
