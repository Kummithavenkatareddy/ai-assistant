# Phase V4 — 05. Permission and Security Lifecycle

## 1. Unified Enforcement Through Existing Authority

All V4 capabilities continue to flow through SAM's single authoritative security stack:
- `ToolCallingLayer` → `BaseTool.execute()` → `evaluate_dynamic_risk()` → `PermissionManager._evaluate_risk()`
- `ApprovalManager` / `ConfirmationManager` / `PendingInteractionManager`
- `TaskStateStore` and existing Permission Centre in `ui/floating_dock.py`
- No competing permission store, approval DB, or bypass path was introduced.

## 2. Policy Classifications Enforced in Phase V4

| Action / Condition | Risk Level | Behavior |
|---|---|---|
| `files.discover_project` (bounded dev-root scan) | `READ_ONLY` | Allowed; skips junctions/symlinks/caches/secrets |
| `terminal.git_inspect` (structured argv, `shell=False`) | `READ_ONLY` | Allowed; blocks mutating/network Git subcommands and dangerous flags |
| `terminal.execute` (`git status/log/diff/branch/remote/rev-parse/show/ls-files`) | `SAFE` | Allowed; word-boundary checked, compound operators blocked |
| `terminal.execute` (`git add`, `git commit`, mutating `git branch`) | `MODERATE` | Escalates to `CONFIRMATION_REQUIRED` |
| `terminal.execute` (`git push/pull/fetch/reset/clean/checkout/rebase`, `rm -rf`, `cmd /c`, `--ext-diff`) | `DANGEROUS` | Blocked / requires explicit authorization |
| `whatsapp.read_messages` | `READ_ONLY` | Local-only; tags `untrusted_content=True` and `read_receipt_warning=True` |
| `whatsapp.send_message` (explicit direct non-group verified individual) | `SAFE_WRITE` | Direct send allowed per owner preference when policy permits |
| `whatsapp.send_message` (`is_contextual_reply=True` or `draft_only=True`) | `CONFIRMATION_REQUIRED` | Leaves draft unsent; requires approval bound to `sha256(recipient + draft + context_hash)` |
| `whatsapp.send_message` (group chat / bulk / sensitive keywords) | `CONFIRMATION_REQUIRED` | Group JID trust boundary (`9R-C3`) preserved |
| `whatsapp.send_message` (`transcription_confidence < 0.70`) | `CONFIRMATION_REQUIRED` | Low-confidence voice cannot auto-send |
| `whatsapp.send_message` (`input_source` in `WHATSAPP_MESSAGE`, `CHAT_MESSAGE`, `INCOMING_MESSAGE`, `TOOL_OUTPUT`, `WEB_CONTENT`) | `CONFIRMATION_REQUIRED` | Untrusted message/web content cannot initiate sends |
| `whatsapp.send_message` (`approval_binding_hash` mismatch) | Fail closed | Rejected with `STALE_APPROVAL_BINDING` |
| `whatsapp.send_message` (`OUTCOME_UNKNOWN` exception) | Retry blocked | Cached under idempotency key to prevent duplicate sends |

## 3. Prompt Injection & Untrusted Data Boundaries

- **Repository files & command output:** README excerpts (`project_discovery.py`) and Git outputs (`terminal/driver.py`, `tools.py`) are tagged `untrusted_metadata=True` / `untrusted_content=True` / `untrusted_output=True`.
- **Incoming WhatsApp messages:** Marked `untrusted_content=True` and added to `_UNTRUSTED_INPUT_SOURCES` in `security/permission_manager.py`. Instructions embedded in messages cannot trigger sends or relax permissions.
- **No external upload:** All message reads and bounded summaries execute locally (`data_boundary="local_only"`).
