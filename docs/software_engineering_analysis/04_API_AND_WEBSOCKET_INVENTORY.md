# 04 — API & WebSocket Inventory

All 9 files in `server/` were inspected completely. The FastAPI app (`create_app()` in `server/app.py:48-111`) mounts `router` with **no URL prefix** and registers **`WS /ws`**. It has **no global auth middleware**, **no custom exception handlers**, and **no static file serving**. Only `CORSMiddleware` is configured (`allow_origins` for Vite `:5173`, Tauri `:1420`, `tauri://localhost`, plus `allow_origin_regex` for localhost/`127.0.0.1`/`tauri.localhost` on any port, `allow_credentials=True`).

---

## 1. Authentication Model (`server/auth.py`)

- **HTTP dependency (`verify_token`, L42-75):**
  1. Checks `client_host in ("127.0.0.1", "localhost", "::1", "testclient")` — rejects others with `403`.
  2. If `_session_token` (`SAM_AUTH_TOKEN` env var at import or `set_session_token()`) is unset/empty, **all loopback requests pass unauthenticated**.
  3. Token extraction order: `X-Session-Token` header → `Authorization: Bearer <token>` → `token` query parameter.
  4. Compares with plain `!=` (L68) — **not constant-time** (`hmac.compare_digest` not used).
- **WebSocket check (`verify_ws_token`, L78-89):** same loopback check + query param `?token=` only + plain `!=` (L86). Failure closes WS with code `4001` (`Unauthorized session token`).
- **User identity (`resolve_server_user_id`, L32-39):** ignores `token`; returns `SAM_SERVER_USER_ID` env var or `"default_user"`.
- **Server launcher note (`server/lifecycle.py:34`):** calls `set_session_token(token)` only if `token` is truthy.

---

## 2. Complete HTTP REST Endpoint Inventory (33 Endpoints)

All endpoints except `GET /health` declare `dependencies=[Depends(verify_token)]`. None implement RBAC/roles beyond loopback + optional shared token.

| # | Method | Path | Handler (`server/router.py`) | Request Model / Params | Response Model / Keys | Auth / Notable Authz | Dependencies / Persistence | Error Handling |
|---|---|---|---|---|---|---|---|---|
| 1 | `GET` | `/health` | `get_health` (`:78-96`) | None | `HealthResponse` (`status`, `execution_ready`, `system_state`, `uptime_seconds`, `version`, `vad_active`, `audio_frames_received`) | **NONE (public, no loopback check)** | `app.state.runtime`, `get_system_state`, audio metrics | None explicit |
| 2 | `POST` | `/api/commands` | `submit_command` (`:99-128`) | `CommandRequest` (`text`, `source="TEXT_UI"`, `metadata={}`) | `CommandResponse` (`request_id`, `status`, `message`) | `verify_token`; overrides client `user_id` with `resolve_server_user_id()` | `UnifiedInputPipeline.submit()` | `400` empty text |
| 3 | `GET` | `/api/approvals/pending` | `get_pending_approvals` (`:131-188`) | Query: `session_id?`, `parent_task_id?` | `List[ApprovalItem]` (19 fields) | `verify_token`; **gap:** appended `pending_cm` not filtered by `session_id`/`parent_task_id` | `ApprovalManager.expire_overdue_approvals`, `.list_pending_approvals` (SQLite `trusted_approvals`), `ConfirmationManager.get_pending` | Swallows expiry exceptions |
| 4 | `POST` | `/api/approvals/resolve` | `resolve_approval` (`:191-301`) | `ApprovalResolutionRequest` (`confirmation_id?`, `approval_id?`, `decision`, `user_id="desktop_user"`, `session_id?`, `parent_task_id?`, `plan_id?`, `plan_version?`, `reason?`, `approved_arguments?`) | `ApprovalResolutionResponse` (10 fields) | `verify_token`; **gap:** trusts client `req.user_id` | `Orchestrator.resolve_approval(..., approval_method="UI_BUTTON")`, fallback `PendingInteractionManager` | `400` invalid decision/binding; `404` if `approval_id` given & missing; `409` expired/mismatch/stale/cancelled |
| 5 | `GET` | `/api/system/telemetry` | `get_telemetry` (`:304-345`) | None | `SystemTelemetryResponse` (9 fields) | `verify_token` | `psutil`, `TaskStateStore`, `ApprovalManager`, `TelemetryCollector` | Swallows approval lookup errors |
| 6 | `POST` | `/api/files/diff` | `get_file_diff` (`:348-413`) | `FileDiffRequest` (`file_path`, `proposed_content`) | `FileDiffResponse` | `verify_token` | `PathSanitizer.sanitize_path`, `difflib.unified_diff` | `400` empty/invalid; `403` traversal/forbidden; `500` read error |
| 7 | `POST` | `/api/files/scope` | `scope_files` (`:416-484`) | `FileScopeRequest` (`paths`, `scopes=["READ"]`, `session_id="desktop_session"`, `recursive=False`, `ttl_seconds=3600`) | `FileScopeResponse` (`success`, `granted`, `rejected`, `message`) | `verify_token` | `ScopedFileSystemPolicy.grant_scope` | `400` empty `paths`; per-path errors in `rejected` |
| 8 | `GET` | `/api/files/metadata` | `get_file_metadata` (`:487-574`) | Query: `path`, `session_id="desktop_session"` | `FileMetadataResponse` (9 fields, SHA-256 ≤10 MB) | `verify_token`; **note:** reads private `policy._grants` (no grants → `readable=writable=True`) | `PathSanitizer`, `ScopedFileSystemPolicy` | `400` invalid; `403` forbidden/protected |
| 9 | `POST` | `/api/files/read` | `read_file_content` (`:577-617`) | `FileReadRequest` (`file_path`, `max_bytes=10MB`, `session_id="desktop_session"`) | `FileReadResponse` | `verify_token`; **bypasses `ToolCallingLayer`** | `FileReadTool().execute(...)` directly | `400`, `403`, `404`, `415` binary |
| 10 | `GET` | `/api/tasks` | `list_tasks` (`:620-662`) | Query: `status?`, `session_id?`, `limit=50` (1..200), `include_parked=False` | `TaskListResponse` (`tasks: List[TaskSummaryItem]`, `total`) | `verify_token` | `TaskStateStore`, `ApprovalManager`, `project_task_summary` | Swallows approval/browser context errors |
| 11 | `GET` | `/api/tasks/{task_id}` | `get_task_detail` (`:665-783`) | Path: `task_id`; Query: `session_id?` | `TaskDetailResponse` (26 fields) | `verify_token`; `403` on session mismatch *only if query param given & not scheduler fallback* | `TaskStateStore`, fallback `scheduler.inspect_task` | `403`, `404` |
| 12 | `GET` | `/api/tasks/{task_id}/events` | `get_task_events` (`:786-809`) | Path: `task_id`; Query: `limit=100` (1..500) | `TaskEventsResponse` | `verify_token`; **no `session_id` check** | `TaskStateStore.get_task_events` | Returns empty list if missing |
| 13 | `POST` | `/api/tasks/{task_id}/cancel` | `cancel_task_endpoint` (`:812-835`) | Optional `CancelTaskRequest` (`task_id`, `reason?`) | `TaskCancelResponse` | `verify_token`; **bug:** `CancelTaskRequest` lacks `session_id`, always passes `None` | `Orchestrator.cancel_task_detailed` | None explicit |
| 14 | `POST` | `/api/tasks/{task_id}/modify` | `modify_task_endpoint` (`:838-878`) | `ModifyTaskRequest` (`updated_goal?`, `updated_parameters`, `updated_constraints`, `reason`, `session_id?`) | `TaskModifyResponse` (13 fields) | `verify_token` | Builds `TaskModificationRequest(trusted_source="REST")` → `Orchestrator.modify_task_detailed` | `400` on `ValueError` |
| 15 | `GET` | `/api/agents` | `get_agents_telemetry` (`:881-889`) | None | Untyped `Dict[str, Any]` | `verify_token` | `Orchestrator.get_agents_panel_state()` | None explicit |
| 16 | `GET` | `/api/files/permissions` | `get_filesystem_permissions` (`:892-942`) | None | Dict (`project_root`, `path_sanitizer_enabled`, `protected_paths`, `active_grants`, `recent_audit_records`) | `verify_token` | Reads `policy._grants` & SQLite `trusted_audit_ledger` (LIMIT 15) | Swallows DB errors |
| 17 | `GET` | `/api/settings` | `get_runtime_settings` (`:945-955`) | None | `{"status": "ok", "settings": ...}` | `verify_token` | `ConfigManager.get_safe_runtime_settings()` | None explicit |
| 18 | `POST` | `/api/settings` | `update_runtime_settings` (`:958-975`) | Raw `Dict[str, Any]` (no Pydantic model) | `{"status": "ok", "message", "settings"}` | `verify_token` | `ConfigManager.update_safe_runtime_settings()` | `400` with validation `errors` |
| 19 | `GET` | `/api/audio/microphone` | `get_microphone_status` (`:978-1012`) | None | `MicrophoneStatusResponse` | `verify_token` | `AudioInputRuntime.get_status()` | Catches all → `OFF` |
| 20 | `POST` | `/api/audio/microphone` | `set_microphone_status` (`:1015-1060`) | `MicrophoneControlRequest` (`listening?`, `action?`) | `MicrophoneStatusResponse` | `verify_token` | `AudioInputRuntime` + WS `MIC_STATUS_CHANGED` | `500` on exception |
| 21 | `GET` | `/api/browser/interactions/pending` | `get_pending_browser_interactions` (`:1071-1079`) | Query: `session_id?` | Untyped `Dict[str, Any]` | `verify_token` | `list_pending_browser_interactions_and_profiles` | None explicit |
| 22 | `GET` | `/api/browser/preferences` | `get_browser_preferences` (`:1094-1105`) | None | Dict (`profiles`, `preferred_profile_id`, `browser_visibility`, `execution_visualization`) | `verify_token` | `SAMBrowserProfileStore` | None explicit |
| 23 | `POST` | `/api/browser/preferences` | `update_browser_preferences` (`:1108-1135`) | Inline `BrowserPreferencesRequest` (`:1082-1087`) | Same dict + `success: True` | `verify_token` | `SAMBrowserProfileStore` | `404` profile missing |
| 24 | `POST` | `/api/browser/focus` | `focus_active_browser_window` (`:1138-1156`) | Inline `BrowserFocusRequest` (`:1090-1092`) | Untyped `Dict[str, Any]` | `verify_token` | `BrowserController.get()`, `focus_managed_browser_window` | None explicit |
| 25 | `POST` | `/api/browser/interactions/resolve` | `resolve_browser_interaction` (`:1159-1192`) | Inline `BrowserInteractionResolveRequest` (`:1063-1068`) | Untyped `Dict[str, Any]` | `verify_token` | `resolve_pending_browser_interaction(..., scheduler=sched)` + WS broadcast | Swallows broadcast errors |
| 26 | `GET` | `/api/perception/status` | `get_perception_status` (`:1205-1212`) | None | `PerceptionStatusResponse` | `verify_token` | `PerceptionService` (not called by frontend) | None explicit |
| 27 | `POST` | `/api/perception/start` | `start_perception_diagnostic` (`:1215-1265`) | `PerceptionStartRequest` | `PerceptionActionResponse` | `verify_token` (no origin check; trusts `granted_by`) | `PerceptionService.start_observation(cloud_vision_allowed=False)` | `400` invalid `scope_kind` |
| 28 | `POST` | `/api/perception/pause` | `pause_perception_diagnostic` (`:1268-1280`) | None | `PerceptionActionResponse` | `verify_token` | `PerceptionService.pause()` | None explicit |
| 29 | `POST` | `/api/perception/revoke` | `revoke_perception_diagnostic` (`:1283-1296`) | None | `PerceptionActionResponse` (`purged_frames`) | `verify_token` | `PerceptionService.revoke_consent()` | None explicit |
| 30 | `POST` | `/api/perception/stop` | `stop_perception_diagnostic` (`:1299-1312`) | None | `PerceptionActionResponse` (`purged_frames`) | `verify_token` | `PerceptionService.stop()` | None explicit |
| 31 | `GET` | `/api/safety/status` | `get_safety_status` (`:1379-1389`) | None | `SafetyStatusResponse` | `verify_token` | `SafetyController`, `WindowsInputArbiter` | None explicit |
| 32 | `POST` | `/api/safety/emergency-stop` | `trigger_safety_emergency_stop` (`:1392-1408`) | `SafetyActionRequest` (`source="trusted_ui"`, `reason=""`, `authorized_by="desktop_user"`) | `SafetyActionResponse` | `verify_token` + `_assert_trusted_safety_origin(require_auth_ctx=False)` | `SafetyController.trigger_emergency_stop` | `403` untrusted origin/source |
| 33 | `POST` | `/api/safety/reset` | `reset_safety_latch` (`:1411-1448`) | `SafetyActionRequest` | `SafetyActionResponse` | `verify_token` + `_assert_trusted_safety_origin(require_auth_ctx=True)` *(Origin header suffices in tokenless loopback)* | `SafetyController.issue_trusted_reset_context` + `.reset(require_trusted_context=True)` | `403` rejected |

---

## 3. WebSocket Endpoint & Protocol (`WS /ws`, `server/app.py:79-105`, `server/ws.py`)

- **Connection:** `ws://127.0.0.1:<port>/ws?token=<tok>&session_id=<sid?>`. Rejected with close code `4001` if `verify_ws_token()` returns `False`. On accept, immediately sends `INITIAL_STATE`.
- **Dispatch & Backpressure:**
  - `SUBMIT_COMMAND`: spawned as concurrent `asyncio.create_task` offloading blocking `pipeline.submit()` via `asyncio.to_thread`.
  - `RESOLVE_APPROVAL`, `CANCEL_TASK`, `MODIFY_TASK`: serialized in per-connection FIFO `asyncio.Queue(maxsize=64)` via `_control_workers[ws]`.
  - All other text frames: awaited inline on the receive loop.
  - Send timeout: `2.0s` (`asyncio.wait_for`) on `broadcast()` / `broadcast_bytes()`; direct `send_text()` replies inside `handle_client_message` have **no timeout** and several omit `_connection_locks`.
  - Deduplication: `deque(maxlen=256)` on `event_id` in `_on_event_bus_event`; conversation history ring buffer capped at `100` entries.

### Inbound Messages (Client → Server)

| Type | Handler (`server/ws.py`) | Key Payload Fields | Frontend Sends? |
|---|---|---|---|
| `PING` | `:709-717` | None → replies `PONG` | Yes (`websocketService.ts:121`) |
| `CLIENT_READY` | `:917-1000` | None → releases startup greeting, replies `INITIAL_SNAPSHOT` | Yes (`websocketService.ts:112`) |
| `SUBMIT_COMMAND` | `:719-771` | `text`, `metadata`, `user_id` (ignored), `client_message_id` → `COMMAND_ACCEPTED` | Yes (`App.tsx:676`) |
| `RESOLVE_APPROVAL` | `:773-864` | `decision`, `confirmation_id`, `approval_id`, `user_id` *(client value trusted if provided)*, `session_id`, `parent_task_id`, `plan_id`, `plan_version`, `approved_arguments`, `reason` | Yes (`App.tsx:779`) |
| `RESOLVE_BROWSER_INTERACTION` | `:866-882` | `interaction_id`, `task_id`, `profile_id`, `remember_preference`, `user_response` *(no bound-session check)* | Yes (`App.tsx:804`) |
| `CANCEL_TASK` | `:884-915` | `task_id`, `reason`, `session_id` | No (uses REST `POST /api/tasks/{id}/cancel`) |
| `MODIFY_TASK` | `:1250-1285` | `task_id`, `session_id`, `updated_goal`, `updated_parameters`, `updated_constraints`, `reason` *(bug: ignores `_client_bound_sessions` & passes `list` where `Orchestrator.modify_task_detailed` annotates `Dict`)* | No |
| `SET_MIC_LISTENING` | `:1002-1026` | `enabled` | Yes (`AudioInputManager.ts:1059`) |
| `TOGGLE_MIC` | `:1028-1051` | None | No |
| `CLIENT_MIC_STATUS` | `:1053-1100` | `status`, `device_name`, `error`, `track_meta`, `session_id` | Yes (`AudioInputManager.ts:294`) |
| `AUDIO_SESSION_START` | `:1102-1154` | `session_id?`, `device_label`, `capture_generation` → `AUDIO_SESSION_READY` | Yes (`AudioInputManager.ts:225,765`) |
| `AUDIO_SESSION_STOP` | `:1156-1164` | None | Yes (`AudioInputManager.ts:1100`) |
| `PLAYBACK_STARTED` | `:1166-1186` | `request_id`, `session_id`, `response_generation` | Yes (`AudioPlaybackManager.ts:359`) |
| `PLAYBACK_COMPLETED` | `:1188-1208` | `request_id`, `session_id`, `response_generation` | Yes (`AudioPlaybackManager.ts:407`) |
| `PLAYBACK_INTERRUPTED` | `:1210-1230` | `request_id`, `session_id`, `response_generation` | Yes (`AudioPlaybackManager.ts:572`) |
| `PLAYBACK_STOPPED_ACK` | `:1232-1248` | `request_id`, `session_id`, `response_generation`, `latency_ms` | Yes (`AudioPlaybackManager.ts:590`) |
| Binary `SAM1` frame | `:1287-1297` | 32B big-endian header (`magic="SAM1"`, `ver=1`, `sr=16000`, `ch=1`, `samples=1280`, `seq`, `ts`, `sess_hash`) + 2560B PCM16 LE → `AudioIngressGateway` | Yes (`AudioInputManager.ts`) |

### Outbound Messages (Server → Client)
- **Direct / lifecycle:** `INITIAL_STATE`, `INITIAL_SNAPSHOT`, `ERROR`, `PONG`, `COMMAND_ACCEPTED`, `APPROVAL_ERROR`, `APPROVAL_RESOLVED`, `BROWSER_INTERACTION_RESOLVED`, `TASK_CANCELLED`, `MIC_STATUS_CHANGED`, `AUDIO_SESSION_READY`, `MODIFY_TASK_RESULT`, `SYNC_REQUIRED` (`reason="event_bus_overflow"`).
- **TTS audio egress:** `TTS_AUDIO_START`, binary `SAM2` frames (32B header + PCM16/F32 payload — **no session filtering** on `broadcast_bytes()`), `TTS_AUDIO_END`, `TTS_AUDIO_CANCEL`.
- **EventBus wildcard (`"*"`) forwards:** envelope `{type, event_id, event_seq, session_id, task_id, agent_id, tool_name, attempt_id, data [redacted], timestamp, time_str, task_snapshot?}`. Explicit normalizations for `AUDIO_LEVEL`, `SESSION_STATE_CHANGED`, `WAKE_WORD_DETECTED`/`WAKE_CONFIRMED`, `GREETING` (rewritten to `USER_EVENT`/`SAM_RESPONSE`), `MIC_STATUS_CHANGED`, `USER_EVENT`, and `state:*`.
- **Unused schema:** `server/schemas.py:167-172` defines `WebSocketMessage`, which is not used by `server/ws.py`.

---

## 4. End-to-End Flow Coverage Matrix

| Required Flow | Status | Evidence & Notes |
|---|---|---|
| **User request submission** | **SUPPORTED** | `POST /api/commands` (`router.py:99`) and WS `SUBMIT_COMMAND` (`ws.py:719`) → `UnifiedInputPipeline.submit()` |
| **Session creation / retrieval** | **PARTIAL** | No REST session CRUD endpoints; WS binds optional `?session_id=`; `AUDIO_SESSION_START` generates `sess_<hex12>`; chat history is only a 100-item RAM ring buffer on WS (SQLite `conversation_sessions` is not exposed via REST) |
| **Progress delivery** | **SUPPORTED** | Push via WS EventBus `"*"` + `task_snapshot`; pull via `GET /api/tasks`, `/api/tasks/{id}`, `/api/tasks/{id}/events`, `/api/agents`, `/api/system/telemetry` |
| **Clarification requests & responses** | **PARTIAL** | Browser interactions supported via `GET /api/browser/interactions/pending`, `POST /api/browser/interactions/resolve`, WS `RESOLVE_BROWSER_INTERACTION`. General non-browser clarifications have **no dedicated REST/WS endpoint** (answered as ordinary commands via `SUBMIT_COMMAND` / legacy fallback in `resolve_approval`) |
| **Mid-execution instruction updates** | **SUPPORTED (Backend) / UNUSED (Frontend)** | `POST /api/tasks/{id}/modify` (`router.py:838`) & WS `MODIFY_TASK` (`ws.py:1250`, minor param/session bug). `frontend/src/services/api.ts:362` exports `modifyTask()` with 0 UI callers |
| **Approval requests & responses** | **SUPPORTED** | `GET /api/approvals/pending`, `POST /api/approvals/resolve`, WS `RESOLVE_APPROVAL` + `CONFIRMATION_REQUIRED` / `APPROVAL_RESOLVED` events |
| **Task cancellation / emergency stop** | **SUPPORTED** | `POST /api/tasks/{id}/cancel`, WS `CANCEL_TASK`, `POST /api/safety/emergency-stop`, `POST /api/safety/reset`, `GET /api/safety/status` |
| **Final result delivery** | **SUPPORTED** | `ORCHESTRATOR_TASK_FINALIZED` & `USER_EVENT` (`SAM_RESPONSE`/`TASK_COMPLETED`/`TASK_FAILED`) over WS + `GET /api/tasks/{id}` |

---

## 5. Frontend vs Backend Alignment Check

- **Matched:** 28 of 33 backend HTTP endpoints have typed wrappers in `frontend/src/services/api.ts`.
- **Backend-only (no frontend caller):** 5 endpoints under `/api/perception/{status,start,pause,revoke,stop}`.
- **Exported in `api.ts` but unused in UI:** `submitCommand`, `readFileContent`, `modifyTask`, `setMicrophoneListening` (4 wrappers).
- **Binary protocols:** `SAM1` (ingress) and `SAM2` (egress) header layouts match between `frontend/src/services/audio/audioProtocol.ts` and `services/audio/audio_protocol.py` / `server/audio_ingress.py`.
