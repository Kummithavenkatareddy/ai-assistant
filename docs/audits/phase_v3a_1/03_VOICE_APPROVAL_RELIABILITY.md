# Phase V3-A.1 — Voice Approval Reliability Report

## 1. Audit Finding in `interaction/routing/pending_resolver.py`
Previously, `PendingInteractionResolver.resolve()` checked `ConfirmationManager.get_pending()` independently of `ApprovalManager` and `PendingInteractionManager`. If the user said `"yes"` while **multiple** unresolved requests existed across stores (or with low STT confidence), `PendingInteractionResolver` could blindly confirm the `ConfirmationManager` item.

## 2. Hardening Applied (`interaction/routing/pending_resolver.py`)
Before consuming an affirmative `"yes"` / `"ok"` / `"allow it"` / `"proceed"` response:
1. **Low-confidence STT guard:** if `metadata.get("stt_confidence") < 0.70`, returns `low_confidence_voice_approval_left_pending` and leaves the request pending.
2. **Untrusted source guard:** blocks `TOOL`, `TOOL_OUTPUT`, `WEB`, `WEB_CONTENT`, `DOCUMENT`, `ASSISTANT`, `UNTRUSTED`, and `SYSTEM` (`untrusted_source_cannot_approve`).
3. **Cross-store ambiguity guard:** counts unresolved items across `ConfirmationManager`, `ApprovalManager`, and `PendingInteractionManager`. When **`total_pending > 1`**, refuses to auto-approve (`ambiguous_multiple_pending_requests`) and directs the user to specify the request or resolve it from the floating dock Permission Centre.

## 3. Verified Behavior (`tests/ui/test_permission_centre.py`)
`test_voice_approval_blocks_ambiguous_low_conf_and_untrusted_sources` verifies all 4 cases:
- Low confidence (`0.45`) → left pending.
- `WEB_CONTENT` source → blocked.
- Ambiguous `"yes"` with 2 pending requests → BOTH left pending (`pending_count=2`).
- Single unambiguous eligible request → resolves cleanly (`CONFIRMED`).
