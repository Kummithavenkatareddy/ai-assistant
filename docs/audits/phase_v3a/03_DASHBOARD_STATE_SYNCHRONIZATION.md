# Phase V3-A — Dashboard & Floating Dock Synchronization

## 1. Single Source of Truth Architecture
Both the existing React dashboard (`frontend/`) and the native Windows floating dock (`ui/floating_dock.py`) connect as authenticated WebSocket + REST clients to the **same** backend runtime (`AppRuntime`).

| Event / Action | Mechanism | Sync Behavior |
|---|---|---|
| Submit command (dock or dashboard) | `WS SUBMIT_COMMAND` / `POST /api/commands` | Routes through single `UnifiedInputPipeline`; `COMMAND_ACCEPTED` returns `request_id` + `client_message_id` (deduplicated via `ClientMessageDeduplicator`). |
| State updates (16 `DockState` values) | `WS INITIAL_SNAPSHOT`, `STATE_CHANGE`, `MIC_STATUS`, `TASK_CANCELLED`, `BROWSER_INTERACTION_RESOLVED`, `APPROVAL_RESOLVED`, `SAFETY_STATE` | Dock refreshes sanitized snapshot via `GET /api/dock/state` (mapped deterministically by `map_runtime_events_to_dock_state()`). |
| Pause / Cancel / Stop | `WS CANCEL_TASK` / `POST /api/tasks/{id}/cancel` | Updates both dashboard and dock from authoritative `TaskStateStore`. |
| Emergency Stop | `POST /api/safety/emergency-stop` | Latches `SafetyController`; both UIs display `EMERGENCY_STOPPED`. Ordinary resume **never** clears E-Stop latch. |
| Human Handoff | `WS RESOLVE_BROWSER_INTERACTION` / `POST /api/browser/focus` | Dock displays `Bring Window`, `Completed & Resume`, `Cancel` **only** in `WAITING_FOR_USER`. Complex approvals/candidate selection route via `↗` shortcut to the React dashboard. |
| Client reconnect | Exponential backoff (`0.5s → 5.0s`) + `CLIENT_READY` | Restores authoritative state immediately on reconnect; displays `DISCONNECTED` while offline. |
| Closing dashboard / hiding dock | Independent client lifecycle | Closing dashboard never cancels active tasks; hiding dock never stops backend. |

## 2. All 16 Authoritative Dock States Mapped
Verified 100% in `test_all_16_dock_states_mapped`:
`IDLE`, `LISTENING`, `TRANSCRIBING`, `THINKING`, `PLANNING`, `EXECUTING`, `VERIFYING`, `SPEAKING`, `WAITING_FOR_USER`, `OBSERVATION_PAUSED`, `REACQUIRING`, `COMPLETED`, `FAILED`, `CANCELLED`, `EMERGENCY_STOPPED`, `DISCONNECTED`.
