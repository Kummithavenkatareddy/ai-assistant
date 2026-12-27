# Phase V3-A.1 — Dashboard & Floating Dock Synchronization

## 1. Shared Authoritative Backend Flow
Both the React dashboard and the floating dock read from and write to the **exact same** authoritative stores (`ApprovalManager`, `ConfirmationManager`, `PendingInteractionManager`, `SafetyController`, `TaskStateStore`).

- **Initial / Reconnect sync:** dock connects via `/ws` (`CLIENT_READY`) and fetches `/api/dock/state` + `/api/dock/pending-requests`.
- **Cross-interface updates:** `STATE_CHANGE`, `APPROVAL_RESOLVED`, `BROWSER_INTERACTION_RESOLVED`, `TASK_CANCELLED`, `COMMAND_ACCEPTED`, and `SAFETY_STATE` trigger authoritative snapshot refresh on both interfaces.
- **Out-of-order protection:** `merge_pending_request_snapshots()` prevents stale lower revisions or already-resolved request IDs from reappearing.
- **Emergency stop consistency:** latching E-Stop disables primary approve/allow/resume buttons on all cards and displays the red banner in the dock.
- **Independent lifecycle:** closing the Permission Centre never resolves/dismisses requests; hiding the dock never stops the backend; closing the React dashboard never cancels tasks.
