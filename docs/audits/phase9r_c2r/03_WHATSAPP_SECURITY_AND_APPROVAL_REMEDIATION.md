# SAM Phase 9R-C2R — WhatsApp Security & Approval Remediation Report

**Scope:** Work Package `WP3`  
**Security Boundary Invariant:** Fail-closed authorization; zero UI driver/subprocess imports in `security/`; cryptographic capability binding preserved.

---

## 1. Defects Identified in `9R-C2`

1. `ResolvedWhatsAppRecipient` ([contact_resolver.py](file:///c:/Users/kvred/projects/ai-assistant/execution/drivers/whatsapp/contact_resolver.py)) omitted `group_jid` and `participant_count` fields needed for group chat target disambiguation and UI confirmation previews.
2. `ToolCallingLayer` ([calling_layer.py](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/calling_layer.py)) omitted group identity metadata on `WAITING_FOR_CONFIRMATION` `ActionResult.data` and `.metadata`, and did not prioritize `group_jid` in `_derive_canonical_resource_id`.
3. `WhatsAppSendMessageTool` ([whatsapp.py](file:///c:/Users/kvred/projects/ai-assistant/execution/adapters/whatsapp.py)) rejected legitimate verified capabilities supplied via `BaseTool.execute` -> `_do_execute(capability=...)` in Stage 2 unless legacy `ConfirmationManager` flags were also set, and lacked explicit `input_schema` declarations for group/identity parameters.
4. Reading attributes off mock or loosely typed resolver objects could leak non-JSON-serializable values (such as `MagicMock`) into `group_jid` or `participant_count` inside `TaskStateStore.persist_lifecycle_event`.
5. `SpotifySearchTool.verify` ([spotify.py](file:///c:/Users/kvred/projects/ai-assistant/execution/adapters/spotify.py)) contained an unsafe bypass setting `result.verified = True` when `hwnd` was absent if candidates existed.

---

## 2. Remediations Implemented

| Component | Change & Security Guarantee |
|---|---|
| [contact_resolver.py](file:///c:/Users/kvred/projects/ai-assistant/execution/drivers/whatsapp/contact_resolver.py) | Added `group_jid: Optional[str] = None` and `participant_count: Optional[int] = None` to `ResolvedWhatsAppRecipient`. |
| [calling_layer.py](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/calling_layer.py) | Updated `_derive_canonical_resource_id` to prioritize `clean.get("group_jid")` so pending approvals bind strictly to canonical group JIDs; added `_extract_preserved_identity_metadata` with strict primitive type checks (`str` for names/`group_jid`/`recipient_type`, non-bool `int` for `participant_count`, `bool` for `is_group`) propagating identity metadata onto both `WAITING_FOR_CONFIRMATION` `ActionResult.data` and `.metadata`. |
| [whatsapp.py](file:///c:/Users/kvred/projects/ai-assistant/execution/adapters/whatsapp.py) | Declared optional `is_group`, `contact`, `display_name`, `group_jid`, `participant_count`, `is_bulk`, `sensitive` (`default=None`) in `input_schema`; added `capability: Optional[Any] = None` parameter to `_do_execute`; honored `has_verified_capability` (verified cryptographically inside `BaseTool.execute` before entering `_do_execute`); applied primitive type validation on `display_name`, `group_jid`, `participant_count`, `is_group`, `recipient_type` to prevent non-JSON mock leakage. |
| [spotify.py](file:///c:/Users/kvred/projects/ai-assistant/execution/adapters/spotify.py) | Removed the `if not hwnd` verification bypass in `SpotifySearchTool.verify` so missing window handles fail verification closed (`verified=False`, `FAILED`). |

---

## 3. Verification Summary

- Verified in [test_phase9r_c2r_hardening.py](file:///c:/Users/kvred/projects/ai-assistant/tests/hardening/test_phase9r_c2r_hardening.py) (`test_whatsapp_group_identity_stage2_stage3_and_tamper_replay_defenses`):
  - Stage 2 returns `WAITING_FOR_CONFIRMATION` with `0` driver sends and full group metadata (`is_group=True`, `recipient_type="GROUP"`, `group_jid`, `participant_count`).
  - Caller-forged `approved=True` / `confirmed=True` / `bypass_approval=True` flags fail without invoking driver.
  - Argument tampering (`message` modified against an approved `approval_id`) fails approval binding with `0` driver sends.
  - Stage 3 single delivery succeeds (`call_count == 1`); capability replay fails without invoking driver (`call_count` remains `1`).
- Verified [test_whatsapp_confirmation_resumption.py](file:///c:/Users/kvred/projects/ai-assistant/tests/hardening/test_whatsapp_confirmation_resumption.py), [test_whatsapp_workflow.py](file:///c:/Users/kvred/projects/ai-assistant/tests/workflows/test_whatsapp_workflow.py), and [test_whatsapp_confirmation_integrity.py](file:///c:/Users/kvred/projects/ai-assistant/tests/workflows/test_whatsapp_confirmation_integrity.py) against canonical paths.
