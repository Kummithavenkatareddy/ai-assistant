# Phase V4.2 — WhatsApp Authorization Root Cause

**Status:** Fixed and verified in automated regression (`100 passed in 65.63s`). Live owner retest pending.  
**Incident Traced:** `req_b1fa8a98` / `task_613467e02cce5cdd9f13189dcd8f3beb` (`2026-12-27 21:38:13–21:39:01`, `logs/sam.log`).  
**Privacy:** Private contact display names and message text are redacted as `<UNRESOLVED_LABEL>`, `<RESOLVED_CONTACT>`, and `<OUTGOING_DRAFT>`.

---

## 1. Observed Timeline (Sanitized)

| Timestamp | Component | Event |
| --- | --- | --- |
| `21:38:15.967` | `PermissionManager` / `ToolCallingLayer` | Returned `CONFIRMATION_REQUIRED` for unresolved label `<UNRESOLVED_LABEL>`; created durable approval `appr-b69fc5b926594c43aeae353d74d5408e` bound to unresolved label and raw typo draft. |
| `21:38:34.132` | `ConfirmationManager` | User approved `<UNRESOLVED_LABEL>` with raw draft (`_recipient_validated` absent). |
| `21:38:34.379` | `WhatsAppSendMessageTool` | Ran `resolve_recipient(<UNRESOLVED_LABEL>)` **after** approval; mutated `params["contact_name"]` to `<RESOLVED_CONTACT>`. |
| `21:38:40.459` | `ConfirmationManager.is_action_confirmed()` | Returned **`False`** and logged: `Recipient mismatch for 'whatsapp.send_message': approved='<UNRESOLVED_LABEL>', current='<RESOLVED_CONTACT>'. Fresh confirmation required.` |
| `21:38:40.459` | `WhatsAppAutomation.send_message()` | **CRITICAL DEFECT:** Immediately executed `send_message` anyway for `<RESOLVED_CONTACT>` with zero fresh approval! |
| `21:38:55.662` | `WhatsAppAutomation` | Logged `phone_identity_verified=true` despite `phone_verified=False` and zero verified phone digits (`WHATSAPP_SEARCH` header match only). |
| `21:39:01.247` | `WhatsAppAutomation` | Sent `<OUTGOING_DRAFT>` (typo uncorrected) and transitioned task to `COMPLETED`. |

---

## 2. Exact Root Causes

1. **Ignored Mismatch Result (`capabilities/whatsapp/tools.py`):**
   - `WhatsAppSendMessageTool._do_execute()` computed `is_cm_confirmed = cm.is_action_confirmed(...)` (`False` on mismatch), then **never gated direct non-group dispatch on `is_cm_confirmed`**.
   - Additionally, `has_verified_capability` (from the old approval for `<UNRESOLVED_LABEL>`) and `context.is_confirmed` were OR'd with `is_cm_confirmed`, allowing stale approvals to override a failed mismatch check.
2. **Pre-Resolution Ordering Defect (`execution/tools/calling_layer.py`):**
   - `ToolCallingLayer` ran `PermissionManager._evaluate_risk()` **before** read-only recipient resolution, so approval was requested for an unresolved label instead of the resolved contact identity and final composed message.
3. **Incomplete Binding Validation (`interaction/pending/confirmation_manager.py`):**
   - `is_action_confirmed()` only rejected `curr != appr` when *both* strings were non-empty and did not check `group_jid`, `reply_context_hash`, or `approval_binding_hash`.
   - Callers had no way to distinguish *"no confirmation existed"* from *"a confirmation record existed and failed validation"*.
4. **Dishonest Phone Provenance (`capabilities/whatsapp/driver.py`):**
   - Line 1866 set `phone_identity_verified = True` solely when `header_verified` was true and `eff_phone_source` was `WHATSAPP_SEARCH`/`WHATSAPP_UI`, even when no phone digits were ever observed.

---

## 3. Fixes Applied

- [confirmation_manager.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/pending/confirmation_manager.py):
  - Added `has_recorded_confirmation()` and `get_approved_parameters()`.
  - Hardened `is_action_confirmed()` to fail closed on missing/mismatched recipient, `group_jid`, message text, `reply_context_hash`, and `approval_binding_hash`.
- [base.py](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/base.py) & [calling_layer.py](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/calling_layer.py):
  - Added domain-neutral `BaseTool.prepare_for_authorization()` hook invoked at Step 4.5 (strictly before `PermissionManager` evaluation and `ApprovalManager` creation), keeping `execution/` free of concrete `capabilities/` imports.
- [tools.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/whatsapp/tools.py):
  - Implemented `WhatsAppSendMessageTool.prepare_for_authorization()` to perform read-only recipient discovery (`AMBIGUOUS_CONTACT` / `UNKNOWN_CONTACT` return immediately without creating send approvals) and pre-approval message composition (only when `original_goal` is set and no approval record/binding exists).
  - Enforced **fail-closed authorization guard** inside `_do_execute()`: if `had_cm_record and not is_cm_confirmed`, strictly return `RECIPIENT_MISMATCH` (`sent=False`) even if a stale `capability` or `context.is_confirmed=True` is attached.
  - Cross-checked `ApprovalManager.get_approval(capability.approval_id)["approved_arguments"]` against resolved `contact_name`, `message`, and `reply_context_hash` before reaching `self._automation.send_message()`.
- [driver.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/whatsapp/driver.py):
  - Separated `chat_identity_verified` (display name / active chat header match) from `phone_identity_verified` (true **only** when actual phone digits/number are verified via `WHATSAPP_VERIFIED` or `USER_PROVIDED`).
  - Added global UIA row deduplication in `WhatsAppSearchResultExtractor.extract_from_live()` (`[WHATSAPP][SEARCH][DEDUP] raw_nodes_seen=... deduped_rows=...`).
  - Reused `existing_windows` in `ensure_whatsapp_launched_and_focused()` and added a 15 s `_last_search_cache` tied to `hwnd` + normalized display name to eliminate duplicate search while preserving fresh active-chat-header verification before send.

---

## 4. Verification Evidence

- `test_unresolved_label_approval_blocks_send_when_resolved_to_different_contact` — **PASSED** (exact `req_b1fa8a98` reproduction; `send_message` call count = 0).
- `test_edited_draft_and_changed_context_fail_closed` — **PASSED** (`send_message` call count = 0).
- `test_capability_approved_args_mismatch_blocks_send` — **PASSED** (mismatched target blocked; matching target allowed).
- `test_pre_auth_resolution_and_direct_vs_contextual_policy` — **PASSED**.
- `test_draft_only_never_sends` — **PASSED**.
- `test_uncertain_send_outcome_blocks_blind_retry` — **PASSED** (`call_count == 1`).
- `test_whatsapp_driver_honest_identity_provenance_no_fake_phone_verified` — **PASSED** (`phone_identity_verified=false`, `chat_identity_verified=true`).
- Existing `test_whatsapp_confirmation_integrity.py` & `test_whatsapp_confirmation_resumption.py` — **PASSED** inside combined `100 passed in 65.63s` run.
