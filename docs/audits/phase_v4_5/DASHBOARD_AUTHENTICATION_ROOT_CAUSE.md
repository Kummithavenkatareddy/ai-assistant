# Phase V4.5 — Dashboard Authentication Storm Root Cause

**Date:** 2026-12-28

## 1. Evidence from Owner Log (`23:57–00:03`)

- Total invalid-token warnings: **`1,111`** (`auth.py:69` & `auth.py:86`).
- Critical collateral defect at `2026-12-28 00:00:12,461–12,462`:
  - An unauthorized WebSocket probe failed `verify_ws_token()`, returning `False` from `ws_manager.connect()`.
  - `server/app.py:111` unconditionally ran `ws_manager.disconnect(websocket)` inside `finally:` even though `connected` was `False`.
  - That triggered `existing_cs.on_transport_disconnected(effective_sess)`, **cancelling the authenticated dock's active `StreamingSTT` turn!**

## 2. Root Causes & Surgical Fixes

| Boundary | Root Cause | Fix Applied |
|----------|------------|-------------|
| `server/app.py:86–113` | `finally: ws_manager.disconnect(websocket)` ran for rejected/unauthenticated sockets | Tracked `connected = False`; call `disconnect()` **only** when `connected` is `True`. |
| `server/ws.py:303–347` | `disconnect()` tore down audio session/TTS even for unregistered or `dashboard` clients | Guarded with `if not was_active: return` and `if client_role == "dashboard": return` (audio untouched). |
| `server/auth.py:69,86` | Logs lacked route/failure category | Added sanitized `route={request.url.path} reason={missing_token|token_mismatch}` (never logs token). |
| `frontend/src/services/api.ts` | Browser `401` left stale `sessionStorage` token in place and allowed repeated polling | Added `authInvalidated` + `clearInvalidSession()` on non-Tauri `401`; fails closed without network storm until fresh `#bootstrap=<code>`. |
| `frontend/src/services/websocketService.ts` | Attempted WS connect with `token=null` and retained stale token on `4001` | Refuses to open `/ws` when token is missing; clears `sessionStorage` on `4001`. |
| `frontend/src/hooks/useTaskActivity.ts` | Polled every `1500 ms` even when disconnected | Added `&& connected` guard and relaxed interval to `2500 ms`. |
| `frontend/dist` | Old bundle lacked auth-storm guard | Rebuilt cleanly via `cd frontend; npm run build` (`4.38s`). |

## 3. Live Verification (`task-2584` Test H)

- Unauthorized `GET /api/tasks` with stale token → **`HTTP 401`** (with sanitized `route=/api/tasks reason=token_mismatch`).
- Unauthorized `WS /ws?token=bad_tok&client_role=dashboard` → **rejected cleanly (`True`)**.
- Authenticated dock WebSocket stayed connected throughout: **`dock_connected_before=True`, `dock_connected_after=True`**.
- **Zero** `StreamingSTT` cancellations or audio disruptions.
