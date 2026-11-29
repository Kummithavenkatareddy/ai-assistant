# Phase 9R-C6: Hardened REST & WebSocket Transport Delivery Report

**Phase:** `9R-C6`  
**Modified Modules:** `server/ws.py`, `server/app.py`, `server/router.py`, `server/schemas.py`, `server/task_presentation.py`

---

## 1. Critical Transport/Persistence Boundary Fix

Previously, `WebSocketConnectionManager._on_event_bus_event()` in `server/ws.py` called `store.record_task_event(...)` directly inside the WebSocket EventBus callback when active WebSocket clients were connected. This coupled durable SQLite persistence to live UI client attachment (creating silent data omission in headless runs and violating transport read-only ownership).

**Remediation:**
- Removed the durable `store.record_task_event(...)` write path from `server/ws.py` completely.
- Enforced fail-closed in `tests/architecture/test_architecture_rules.py:test_dependency_direction_phase9r_c6_boundaries` (asserting `server/ws.py` contains zero `.record_task_event(` or `.persist_lifecycle_event(` calls).

## 2. WebSocket Delivery Hardening (`server/ws.py` & `server/app.py`)

| Capability | Behavior Implemented |
|---|---|
| Rebind-safe EventBus subscription | Tracks `self._subscribed_bus` and subscribes with `owner_id="ws_manager"`; `clear_subscriptions()` cleanly detaches during FastAPI lifespan shutdown & test teardown |
| Per-client slow-client timeout | Wraps `conn.send_text()` and `conn.send_bytes()` in `asyncio.wait_for(..., timeout=2.0)` (`_send_timeout_seconds`), dropping stalled sockets cleanly without blocking healthy clients |
| Session scoping isolation | `/ws?session_id=...` binds explicit non-default UI sessions in `_client_bound_sessions`; broadcasts targeting a specific explicit session skip connections explicitly bound to other sessions |
| Separate audio vs UI session maps | Dedicated `_client_bound_sessions` prevents `AUDIO_SESSION_START` / `AUDIO_SESSION_STOP` from clobbering UI session filtering |
| Monotonic sequencing & dedup | Attaches monotonic `event_seq` to `INITIAL_STATE`, `INITIAL_SNAPSHOT`, and broadcasts; suppresses repeated explicit `event_id` deliveries via bounded `_recent_event_ids` (`deque(maxlen=256)`) |
| Reconnect snapshot recovery | Fixed bug in `CLIENT_READY` (`am.get_pending_approvals()` -> `am.list_pending_approvals(session_id=...)` sanitized with `ApprovalManager.to_public_approval_dict()`) and added committed `tasks` & `event_seq` to `INITIAL_SNAPSHOT` |
| Security boundary preservation | `RESOLVE_APPROVAL` and `/api/approvals/*` continue routing strictly through `Orchestrator.resolve_approval()` -> `ApprovalManager` |

## 3. REST Endpoint Alignment (`server/router.py` & `server/schemas.py`)

- `/health` reads canonical `events.state` (`get_system_state`, `get_vad_active`, `get_audio_frames_received`) and checks runtime/scheduler shutdown state honestly.
- `/api/system/telemetry` exposes redacted `TelemetryCollector.snapshot()` via `SystemTelemetryResponse.telemetry`.
- `server/task_presentation.py` delegates `task_summary()` to `events.projections.tasks.project_task_summary()`.
