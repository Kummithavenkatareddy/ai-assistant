# Phase V3-A.1 — Pending Request Contract & Security Model

## 1. Unified Read-Only Projection (`contracts/dock.py`, `server/router.py`)
No new database or authorization authority was introduced. `_collect_unified_pending_requests()` aggregates **read-only** from the three existing authoritative stores:
1. **`ApprovalManager` (SQLite `trusted_approvals`)** — calls `expire_overdue_approvals()` first → `ACTION_APPROVAL` (`["Deny", "Approve once"]`).
2. **`ConfirmationManager`** — deduplicated against `ApprovalManager` → `ACTION_APPROVAL`.
3. **`PendingInteractionManager`** — `PERMISSION_REQUEST` (`["Deny", "Allow once"]`), `HUMAN_INTERVENTION` (`["Cancel task", "Completed & Resume"]`), or `CLARIFICATION` (authorized `candidates`).

All fields pass through `build_safe_pending_request_item()` / `sanitize_dock_status_text()`:
- Strips passwords, OTPs, bearer tokens, API keys, secrets (`"Protected interaction"`).
- Strips any `"Approve All"` option unconditionally.
- `merge_pending_request_snapshots()` drops out-of-order stale `state_revision` updates and never resurrects resolved IDs.

## 2. Server-Side Resolution Guards (`POST /api/dock/pending-requests/resolve`)
Protected by `Depends(verify_token)`:
- Rejects `"Approve All"` (`HTTP 400`).
- Rejects unsupported `source_store` or `decision` (`HTTP 400`).
- Blocks all non-cancel/non-deny resolutions while `SafetyController` emergency stop is latched (`EMERGENCY_STOP_LATCHED`).
- Rejects stale/unknown interaction IDs (`STALE_OR_UNKNOWN_INTERACTION_ID`).
- Rejects cross-session resolutions (`SESSION_ID_MISMATCH`).
- Routes `approval_manager`/`confirmation_manager` through `get_orchestrator().resolve_approval(...)` (atomic, idempotent, preserves single-attempt binding & expiry; never grants reusable permission from a one-time approval!).
- Routes browser interventions through hardened `resolve_pending_browser_interaction(..., caller_trusted=True)` (enforcing genuine-challenge non-bypass & fresh state verification on resume).
