# Phase V4-C — 04. WhatsApp Messaging, Reading and Context-Aware Reply

## 1. Files Updated

- [`capabilities/whatsapp/capability.py`](../../../capabilities/whatsapp/capability.py)
- [`capabilities/whatsapp/driver.py`](../../../capabilities/whatsapp/driver.py)
- [`capabilities/whatsapp/message_formatter.py`](../../../capabilities/whatsapp/message_formatter.py)
- [`capabilities/whatsapp/sender.py`](../../../capabilities/whatsapp/sender.py)
- [`capabilities/whatsapp/tools.py`](../../../capabilities/whatsapp/tools.py)
- [`security/permission_manager.py`](../../../security/permission_manager.py)

## 2. Improvements Implemented

1. **Eliminated Fabricated Read Fallback Messages (`driver.py`):**
   - `read_recent_messages()` previously returned a fabricated `"Hey, where are you?"` message in mock/empty mode and a synthetic `"No recent text messages found..."` dict marked `is_incoming=True`. It now returns `[]` honestly when no messages exist.
   - Added bounded limit (`1..50`), `direction` (`incoming`/`outgoing`), `message_type` (`text`/`attachment`), `attachment_accessible`, `conversation_id`, `untrusted_content=True`, and `read_receipt_warning=True`.
2. **Untrusted Content & Local-Only Reading (`tools.py:WhatsAppReadMessagesTool`):**
   - Returns `untrusted_content=True`, `data_boundary="local_only"`, `read_receipt_warning=True`, `read_receipt_note="Opening a WhatsApp conversation may send read receipts."`, and a deterministic `reply_context_hash` (SHA-256 over direction + text).
   - Optional `summarize=True` produces a bounded local-only summary distinguishing incoming/outgoing counts and inaccessible attachment placeholders without external model upload.
3. **Formatting Directives Without Inventing Facts (`message_formatter.py`):**
   - Added `detect_directives()` and kwargs `exact=False`, `style=None` (`formal`/`casual`/`short`), and `language=None`.
   - `exact=True` preserves user text verbatim; non-ASCII scripts (e.g., Telugu) pass through without aggressive English rewrites.
4. **Mandatory Approval for Contextual Replies (`tools.py` + `permission_manager.py`):**
   - `WhatsAppSendMessageTool` computes `approval_binding_hash = sha256(contact_name + message + reply_context_hash)`.
   - `is_contextual_reply=True` and `draft_only=True` ALWAYS classify as `PermissionLevel.CONFIRMATION_REQUIRED`, leave the message **unsent** (`draft_ready=True, sent=False`), and return `WAITING_FOR_CONFIRMATION` for Permission Centre display/approval.
   - Supplying a mismatched `approval_binding_hash` (changed recipient, edited draft, or changed conversation context) fails closed with `STALE_APPROVAL_BINDING` before touching the driver.
5. **Uncertain Outcome Protection & Idempotency:**
   - Exceptions during send are recorded as `OUTCOME_UNKNOWN` (`retry_blocked=True`) under the task/idempotency key so blind retries cannot cause duplicate sends.
6. **Shell Hygiene (`sender.py`):**
   - Replaced `subprocess.check_output(..., shell=True)` for `tasklist` with structured argv `["tasklist", "/FI", "IMAGENAME eq WhatsApp.Root.exe", "/NH"]` and `shell=False`.
7. **Capability Specs (`capability.py`):**
   - Declared `read_messages`, `summarize_messages`, and `compose_reply` alongside existing actions.

## 3. Live Safety Boundary

- No messages were sent to any real third-party contacts during automated tests; all WhatsApp acceptance checks use controlled unit/mock harnesses.
- Live owner testing must use only a designated self-chat or consenting test contact.
