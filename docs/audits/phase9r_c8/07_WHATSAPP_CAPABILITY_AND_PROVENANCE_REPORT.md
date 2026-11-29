# WhatsApp Capability Consolidation & Recipient Provenance Report (`9R-C8`)

**Phase:** `9R-C8`
**Canonical Package:** `capabilities/whatsapp/` (**12** `.py` files)

---

## 1. Structural Consolidation

All WhatsApp Desktop automation modules, tools, SQLite contact management, contact resolution, confirmation-preserving workflow, and verification were consolidated into `capabilities/whatsapp/`:

- **Tools ([`capabilities/whatsapp/tools.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/whatsapp/tools.py)):**
  - `whatsapp.search_contact` (`WhatsAppSearchContactTool`)
  - `whatsapp.send_message` (`WhatsAppSendMessageTool`)
  - `whatsapp.read_messages` (`WhatsAppReadMessagesTool`)
- **Capability Spec ([`capabilities/whatsapp/capability.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/whatsapp/capability.py)):** `get_whatsapp_capability()` declaring `whatsapp` (`open`, `resolve_contact`, `compose_message`, `request_confirmation`, `send_message`, `verify_delivery`).
- **Driver, Resolution, Storage & Messaging:**
  - [`capabilities/whatsapp/driver.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/whatsapp/driver.py): Windows WhatsApp UI automation driver
  - [`capabilities/whatsapp/contact_resolver.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/whatsapp/contact_resolver.py): Strict contact ambiguity & recipient integrity resolution (`WhatsAppContactResolver`, `check_recipient_integrity`)
  - [`capabilities/whatsapp/contacts_db.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/whatsapp/contacts_db.py): `ContactDB`
  - [`capabilities/whatsapp/contact_index.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/whatsapp/contact_index.py), [`message_formatter.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/whatsapp/message_formatter.py), [`sender.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/whatsapp/sender.py)
- **Isolated Verification & Workflow:**
  - [`capabilities/whatsapp/chat_verification.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/whatsapp/chat_verification.py): Extracted standalone UI chat verification helper breaking the historical `driver <-> verification` import cycle
  - [`capabilities/whatsapp/verification.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/whatsapp/verification.py) (`WhatsAppVerifier`) & [`workflow.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/whatsapp/workflow.py) (`workflows/whatsapp/workflow.py` shim)

---

## 2. Provenance, Trust Boundary & Hermetic DB Fixes

1. **`pre_resolved_identity` Provenance Integrity (`driver.py`):**
   Resolved identity override now unconditionally updates `self._last_resolved_identity` rather than conditionally preserving stale identity metadata.
2. **Hermetic Database Path Resolution (`contacts_db.py`):**
   Removed hardcoded `_DB_PATH = os.path.join(_REPO_ROOT, "database", "contacts.db")`. `ContactDB` resolves its SQLite file via [`persistence/database.py`](file:///c:/Users/kvred/projects/ai-assistant/persistence/database.py) (`resolve_contacts_database_path()`) and initializes schema exclusively through [`persistence/migrations/`](file:///c:/Users/kvred/projects/ai-assistant/persistence/migrations/) (`ensure_contacts_schema()`), failing closed under `TESTING=1` if unconfigured.
3. **Forged Flag Rejection & Group Trust Boundary (`AGENTS.md` Section 3 #6 & #8):**
   - `UnifiedInputPipeline` strips forged confirmation/recipient provenance flags before agent ingress, and `StepExecutionRequest` recursively rejects `{bypass_approval, confirmed, _confirmed, approved, is_confirmed, is_approved, bypass_permission, skip_confirmation, trusted_override, force_safe, tool_verified, tool_reported_verified, assume_verified, force_verified, trust_execution, skip_verification, bypass_verification}`.
   - Group JIDs (`group_jid` / `is_group`) deterministically evaluate to `PermissionLevel.CONFIRMATION_REQUIRED`, and `ToolCallingLayer` halts execution with `ConfirmationRequiredError` (`approval_id` persisted in `ApprovalManager`) without launching WhatsApp Desktop.
4. **Cycle Elimination:**
   Broke both `whatsapp driver <-> verification` (via `chat_verification.py`) and `contact_index <-> contacts_db` SCCs cleanly (`0` WhatsApp SCCs in post-C8 AST analysis).
